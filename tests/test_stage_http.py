"""HTTP/UI integration of daily GetStages without a real 1C server."""
from datetime import datetime, timezone
from uuid import uuid4
import pytest

from app import create_app
from arm_settings import defaults, validate_one_c, SettingsError
from arm_journal import JournalStore
from test_stage_sync import Remote, FakeStation, A, PRODUCT_A, product
from test_journal import Clock, Runtime, lookup, request


def app_ready(tmp_path):
    app=create_app(instance_path=str(tmp_path))
    app.config["TESTING"]=True
    stages=app.extensions["arm_stages"]
    remote=Remote()
    stages.client_factory=remote
    stages.workstation_factory=FakeStation
    return app,remote


def test_get_journal_triggers_first_stages_download_and_manual_refresh(tmp_path):
    app,remote=app_ready(tmp_path)
    remote.items[0]["Products"]=[product(FullName="Полное имя продукции",GTIN="00012345678901")]
    with app.test_client() as client:
        settings=client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["one_c"]["base_url"]="https://one-c.invalid/base/hs/arm"
        assert client.put("/api/settings",json=settings,headers={"X-ARM-Settings":"1"}).status_code==200
        one=client.get("/api/weighings")
        assert one.status_code==200
        # TESTING disables the real monitor; GET never blocks on 1C HTTP.
        assert one.json["stage_sync"]["state"]=="fallback"
        assert not remote.calls
        manual=client.post("/api/settings/refresh-stages",json={},
                           headers={"X-ARM-Settings":"1"})
        assert manual.status_code==200 and manual.json["ok"] is True
        assert len(remote.calls)==2
        updated=client.get("/api/weighings")
        assert updated.status_code==200
        assert updated.json["stage_sync"]["state"]=="current"
        assert [x["id"] for x in updated.json["catalog"]["stages"]]==[A]
        assert updated.json["catalog"]["products"][A]==[{
            "id":PRODUCT_A,"name":"Лопатка б/к","priority":1,
            "fullName":"Полное имя продукции","gtin":"00012345678901"}]
        assert len(remote.calls)==2


def test_manual_refresh_is_local_only_and_strict_json(tmp_path):
    app,_=app_ready(tmp_path)
    with app.test_client() as client:
        assert client.post("/api/settings/refresh-stages",json={}).status_code==403
        assert client.post("/api/settings/refresh-stages",json={},
            headers={"X-ARM-Settings":"1"},
            environ_overrides={"REMOTE_ADDR":"192.0.2.1"}).status_code==403
        assert client.post("/api/settings/refresh-stages",json={"url":"https://wrong"},
            headers={"X-ARM-Settings":"1"}).status_code==400
        result=client.post("/api/settings/refresh-stages",json={},
                           headers={"X-ARM-Settings":"1"})
        assert result.status_code==200
        assert result.json["code"]=="not_configured"


def test_existing_settings_without_start_are_accepted():
    conf=defaults()["one_c"]
    del conf["production_day_start"]
    validated=validate_one_c(conf)
    assert validated["production_day_start"]=="00:00:00"
    for bad in ("25:00:00","0:0:0","06:99:00","06:00","06:00:00Z",None):
        conf["production_day_start"]=bad
        with pytest.raises(SettingsError):
            validate_one_c(conf)


def test_journal_and_stages_share_production_boundary(tmp_path):
    clock=Clock()
    clock.now=datetime(2026,12,9,5,59,59,tzinfo=timezone.utc)
    store=JournalStore(tmp_path/"test.db",clock=clock,
        production_day_start="06:00:00",production_timezone="Etc/UTC")
    assert store.list_today()["day"]=="2026-12-08"
    r=request(day="2026-12-08")
    assert store.create(r,lookup(),Runtime())["record"]["production_day"]=="2026-12-08"
    clock.now=datetime(2026,12,9,6,0,0,tzinfo=timezone.utc)
    assert store.list_today(cleanup_enabled=False)["day"]=="2026-12-09"
    assert not store.list_today(cleanup_enabled=False)["records"]
