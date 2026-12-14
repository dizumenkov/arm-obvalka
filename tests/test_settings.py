import json
from pathlib import Path

import pytest

from app import create_app
from arm_settings import SettingsError, SettingsStore, defaults, validate_settings


def test_settings_persist_and_hide_password(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    headers = {"X-ARM-Settings": "1"}
    with app.test_client() as client:
        d = client.get("/api/settings").json
        assert not d["one_c"]["password_set"]
        assert "password" not in d["one_c"]
        d["one_c"].pop("password_set")
        d["one_c"].update(base_url="https://example.test/base/hs/arm", username="operator", password="test-secret")
        d["scales"][0]["color"] = "#123456"
        r = client.put("/api/settings", json=d, headers=headers)
        assert r.status_code == 200
        assert r.json["one_c"]["password_set"]
        assert "test-secret" not in r.get_data(as_text=True)
        assert client.get("/api/workstation/scales").json["scales"][0]["color"] == "#123456"
        assert "one_c" not in client.get("/api/workstation/scales").json
        d["one_c"].pop("password")
        d["one_c"]["timeout"] = 8
        assert client.put("/api/settings", json=d, headers=headers).status_code == 200
        assert SettingsStore(tmp_path).load()["one_c"]["password"] == "test-secret"
        d["one_c"]["base_url"] = "https://other.test"
        assert client.put("/api/settings", json=d, headers=headers).status_code == 400
        d["one_c"]["clear_password"] = True
        assert client.put("/api/settings", json=d, headers=headers).status_code == 200
        assert SettingsStore(tmp_path).load()["one_c"]["password"] == ""
    assert create_app(instance_path=str(tmp_path)).test_client().get("/api/settings").json["one_c"]["timeout"] == 8


def test_settings_guard(tmp_path):
    with create_app(instance_path=str(tmp_path)).test_client() as client:
        assert client.get("/api/settings", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
        assert client.get("/api/settings", base_url="http://untrusted.test").status_code == 403
        assert client.put("/api/settings", json=defaults()).status_code == 403
        assert client.put("/api/settings", json=defaults(), headers={
            "X-ARM-Settings": "1", "Origin": "http://untrusted.test"
        }).status_code == 403


def test_invalid_scale_combinations_and_defaults():
    d = defaults()
    d["scales"][0].update(source="controller5", manufacturer="massa_k", controller5={})
    with pytest.raises(SettingsError, match="только для Тензо-М"):
        validate_settings(d)
    d = defaults()
    d["scales"][1]["color"] = d["scales"][0]["color"]
    with pytest.raises(SettingsError):
        validate_settings(d)
    d = defaults()
    d["default_scales"]["out"] = "missing"
    with pytest.raises(SettingsError):
        validate_settings(d)


def test_sqlite_probe(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    with app.test_client() as client:
        config = defaults()["cache"]
        r = client.post("/api/settings/test/cache", json=config, headers={"X-ARM-Settings": "1"})
        assert r.status_code == 200
        assert r.json["ok"]
        assert (tmp_path / config["filename"]).is_file()
        config["filename"] = "../not-allowed.sqlite3"
        assert client.post("/api/settings/test/cache", json=config, headers={"X-ARM-Settings": "1"}).status_code == 400


def test_demo_scale_probe(tmp_path):
    with create_app(instance_path=str(tmp_path)).test_client() as client:
        response = client.post("/api/settings/test/scale", json=defaults()["scales"][0],
                               headers={"X-ARM-Settings": "1"})
        assert response.json["ok"]
        assert "weight_kg" not in response.json

def test_live_route_known_scale_and_manual(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    with app.test_client() as client:
        r = client.get("/api/workstation/scales/s1/reading")
        assert r.status_code == 200
        assert r.json["error_code"] == "manual"
        assert r.json["weight_kg"] is None
        assert r.headers["Cache-Control"] == "no-store"
        assert client.get("/api/workstation/scales/missing/reading").status_code == 404
        assert client.get("/api/workstation/scales/s1/reading", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403


def test_tenso_settings_migration(tmp_path):
    d = defaults()
    d["scales"][0].update(source="serial", manufacturer="tenso_m",
                          serial={"port":"COM6","baudrate":9600,"bytesize":8,"parity":"N","stopbits":1,"read_timeout":0.8,"write_timeout":0.3},
                          protocol={"name":"tenso_m","model":"tv003_05n","address":1,"crc":True,"expected_channel":1,"division_g":"100"})
    assert validate_settings(d)["scales"][0]["protocol"]["units_verified"] is False


def test_journal_cleanup_settings_migration_and_validation(tmp_path):
    d = defaults()
    del d["cache"]["journal_cleanup_enabled"]
    del d["cache"]["journal_retention_days"]
    cache = validate_settings(d)["cache"]
    assert cache["journal_cleanup_enabled"] is True
    assert cache["journal_retention_days"] == 1
    d["cache"]["journal_retention_days"] = 0
    with pytest.raises(SettingsError):
        validate_settings(d)
    d = defaults()
    d["cache"]["filename"] = "arm_outbox.sqlite3"
    with pytest.raises(SettingsError):
        validate_settings(d)


def test_sqlite_journal_api_persistence(tmp_path):
    from uuid import uuid4
    app = create_app(instance_path=str(tmp_path))
    headers = {"X-ARM-Settings":"1"}
    with app.test_client() as client:
        initial = client.get("/api/weighings").json
        assert initial["records"] == []
        assert initial["catalog"]["origin"] == "local_catalog"
        assert len(initial["catalog"]["stages"]) == 6
        assert len(initial["catalog"]["stock"]) == 10, "one row per stage/batch, not per cell"
        assert all("warehouse" not in item and "cell" not in item for item in initial["catalog"]["stock"])
        row = dict(id=str(uuid4()), kind="in", stage="g", item="ГВ-241",
                   name="Полутуша говяжья", party="ГВ-241",
                   scale="s1", weight_kg="12.345", places=1, parts=["Перед"], day=initial["day"])
        assert client.post("/api/weighings",json=row).status_code == 403
        saved = client.post("/api/weighings",json=row,headers=headers)
        assert saved.status_code == 201
        assert saved.json["record"]["locations"] == []
        assert client.post("/api/weighings",json=row,headers=headers).status_code == 200
        assert client.get("/api/weighings").json["records"][0]["delivery"] == "pending"
    with create_app(instance_path=str(tmp_path)).test_client() as client:
        listing = client.get("/api/weighings").json
        assert len(listing["records"]) == 1
        assert listing["records"][0]["weight_kg"] == "12.345"
        assert client.delete("/api/weighings/"+row["id"],json={},headers=headers).status_code == 200
        assert client.delete("/api/weighings/"+row["id"],json={},headers=headers).status_code == 200
        assert client.get("/api/weighings").json["records"] == []
        assert client.get("/api/weighings").json["pending_operations"] == 2


def test_scale_sse_route_and_guards(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    url = "/api/workstation/scales/stream?id=s1&id=s2"
    client = app.test_client()
    assert client.get("/api/workstation/scales/stream").status_code == 400
    assert client.get(url+"&id=s3").status_code == 400
    assert client.get("/api/workstation/scales/stream?id=s1&id=s1").status_code == 400
    assert client.get("/api/workstation/scales/stream?id=missing").status_code == 404
    assert client.get(url,headers={"Origin":"http://untrusted.test"}).status_code == 403
    assert client.get(url,environ_overrides={"REMOTE_ADDR":"192.0.2.1"}).status_code == 403
    a = client.get(url,buffered=False)
    b = client.get(url,buffered=False)
    try:
        assert a.status_code == b.status_code == 200
        assert a.mimetype == "text/event-stream"
        assert a.headers["Cache-Control"] == "no-store"
        assert a.headers["X-Accel-Buffering"] == "no"
        lines = next(iter(a.response)).decode("utf-8").splitlines()
        assert lines[0] == "event: readings"
        frame = json.loads(lines[1].removeprefix("data: "))
        assert set(frame["readings"]) == {"s1","s2"}
        assert frame["readings"]["s1"]["error_code"] == "manual"
        assert client.get(url,buffered=False).status_code == 503
        assert client.get("/api/weighings").status_code == 200
    finally:
        a.close()
        b.close()
    c = client.get(url,buffered=False)
    assert c.status_code == 200
    c.close()

def test_getmaterials_refresh_interval_defaults_migrates_and_persists(tmp_path):
    current = defaults()
    assert current["one_c"]["materials_refresh_interval_seconds"] == 0
    # Existing settings files are upgraded on load without deleting credentials.
    old = defaults()
    old["one_c"].pop("materials_refresh_interval_seconds")
    old["one_c"]["username"] = "operator"
    old["one_c"]["password"] = "secret"
    (tmp_path / "settings.json").write_text(json.dumps(old), encoding="utf-8")
    loaded = SettingsStore(tmp_path).load()
    assert loaded["one_c"]["materials_refresh_interval_seconds"] == 0
    assert loaded["one_c"]["password"] == "secret"

    loaded["one_c"]["materials_refresh_interval_seconds"] = 300
    SettingsStore(tmp_path).save(loaded)
    restored = SettingsStore(tmp_path).load()
    assert restored["one_c"]["materials_refresh_interval_seconds"] == 300
    assert restored["one_c"]["password"] == "secret"

    with create_app(instance_path=str(tmp_path)).test_client() as client:
        public = client.get("/api/settings").json["one_c"]
        assert public["materials_refresh_interval_seconds"] == 300
        assert public["password_set"] is True
        assert "password" not in public


@pytest.mark.parametrize("interval", [-1, 1, 15, 29, 86401, 3.14, True, "300", None])
def test_invalid_getmaterials_refresh_interval_is_rejected(interval):
    d = defaults()
    d["one_c"]["materials_refresh_interval_seconds"] = interval
    with pytest.raises(SettingsError, match="Интервал обновления GetMaterials"):
        validate_settings(d)


@pytest.mark.parametrize("interval", [0, 30, 60, 180, 300, 86400])
def test_valid_getmaterials_refresh_interval(interval):
    d = defaults()
    d["one_c"]["materials_refresh_interval_seconds"] = interval
    assert validate_settings(d)["one_c"]["materials_refresh_interval_seconds"] == interval

def test_minimum_raw_stock_default_migration_and_persistence(tmp_path):
    base = defaults()
    assert base["one_c"]["min_stock_kg"] == 20
    base["one_c"].pop("min_stock_kg")
    base["one_c"]["username"] = "operator"
    base["one_c"]["password"] = "preserved"
    SettingsStore(tmp_path).save(base)
    assert SettingsStore(tmp_path).load()["one_c"]["min_stock_kg"] == 20
    assert SettingsStore(tmp_path).load()["one_c"]["password"] == "preserved"

    current = SettingsStore(tmp_path).load()
    current["one_c"]["min_stock_kg"] = 19.75
    SettingsStore(tmp_path).save(current)
    assert SettingsStore(tmp_path).load()["one_c"]["min_stock_kg"] == 19.75
    with create_app(instance_path=str(tmp_path)).test_client() as client:
        response = client.get("/api/settings")
        assert response.json["one_c"]["min_stock_kg"] == 19.75
        assert response.json["one_c"]["password_set"] is True


@pytest.mark.parametrize("value", [-1, -0.01, 1000000001, True, None, "20", float("nan")])
def test_minimum_raw_stock_validation_rejects_bad_values(value):
    config = defaults()
    config["one_c"]["min_stock_kg"] = value
    with pytest.raises(SettingsError, match="Минимальный остаток"):
        validate_settings(config)


@pytest.mark.parametrize("value", [0, 0.1, 19.9, 20, 2000])
def test_minimum_raw_stock_validation_accepts_nonnegative_weights(value):
    config = defaults()
    config["one_c"]["min_stock_kg"] = value
    assert validate_settings(config)["one_c"]["min_stock_kg"] == value

def test_gs1_marking_rules_visible_persisted_and_legacy_settings(tmp_path):
    d=defaults()
    assert d["marking"]=={
        "batch_template":"(01){GTIN}(11){YYMMDD}",
        "barcode_template":"{BATCH}(3103){WEIGHT6}"}
    assert validate_settings(d)["marking"]==d["marking"]
    d.pop("marking")
    assert validate_settings(d)["marking"]==defaults()["marking"]
    store=SettingsStore(tmp_path)
    store.prepare()
    (tmp_path/"settings.json").write_text(json.dumps(d),encoding="utf-8")
    assert store.load()["marking"]==defaults()["marking"]
    app=create_app(instance_path=str(tmp_path))
    with app.test_client() as client:
        response=client.get("/api/settings")
        assert response.status_code==200
        assert response.json["marking"]==defaults()["marking"]
        page=client.get("/").get_data(as_text=True)
        assert 'data-tab="marking"' in page

        config=response.json
        config["one_c"].pop("password_set")
        saved=client.put("/api/settings",json=config,headers={"X-ARM-Settings":"1"})
        assert saved.status_code==200 and saved.json["marking"]==defaults()["marking"]
        assert SettingsStore(tmp_path).load()["marking"]==defaults()["marking"]

        config["marking"]["barcode_template"]="{BATCH}(3102){WEIGHT6}"
        rejected=client.put("/api/settings",json=config,headers={"X-ARM-Settings":"1"})
        assert rejected.status_code==400
        assert "3103" in rejected.json["error"]
        assert SettingsStore(tmp_path).load()["marking"]==defaults()["marking"]

