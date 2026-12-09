"""Production-day stages: offline fallback, retry cadence, safe retention."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import sqlite3

import pytest

from arm_journal import JournalStore
from arm_settings import defaults
from arm_stages import StageSynchronizer, production_day
from test_journal import Clock, Runtime, lookup, request

A = "d88490bc-9c85-4816-ad6b-30e516506e80"
B = "5e569ed5-22f4-44db-9229-aa10ef0241b2"
C = "eb504340-ed6f-4e85-8f5b-3771506d4887"
DB = "fe8a0b52-df87-4326-9aca-aa0ce49021ba"
STATION = "b758a764-218b-4ebd-b664-024b075c6d19"


class FakeStation:
    def __init__(self, directory):
        pass

    def get(self):
        return STATION


class Remote:
    def __init__(self):
        self.calls = []
        self.items = [dict(id=A,code="ST-01",name="Обвалка",daily=True,position=1,active=True)]
        self.fail_identity = False
        self.fail_stages = False
        self.extra_data = {}
        self.start = "00:00:00"
        self.zone = "Etc/UTC"
        self.db_id = DB

    def __call__(self, _config):
        return self

    def call(self, name, data):
        self.calls.append((name, data))
        if (name == "GetIdentity" and self.fail_identity) or (name == "GetStages" and self.fail_stages):
            raise ConnectionError("simulated offline")
        if name == "GetIdentity":
            payload = dict(database_id=self.db_id,timezone=self.zone,production_day_start=self.start)
        elif name == "GetStages":
            assert set(data) == {"database_id", "workstation_id", "date"}
            payload = dict(items=self.items)
            payload.update(self.extra_data)
        else:
            raise AssertionError("Unexpected request " + name)
        return SimpleNamespace(kind="json",transport_ok=True,result="OK",
                               body={"Data":payload})


def config():
    result = defaults()
    result["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
    return result


def clock():
    c=Clock()
    c.now=datetime(2026,12,8,12,tzinfo=timezone.utc)
    return c


def manager(tmp_path,c,remote):
    JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    return StageSynchronizer(tmp_path,clock=c,client_factory=remote,
                             workstation_factory=FakeStation)


def active(store):
    with store._outbox(config())._transaction() as db:
        return [tuple(row) for row in db.execute("""SELECT id,daily,position FROM production_stages
            WHERE active=1 ORDER BY position,id""")]


def test_one_daily_fetch_even_across_restart_and_new_day(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    assert [x[0] for x in active(m)]==[A]
    assert [name for name,_ in remote.calls]==["GetIdentity","GetStages"]
    assert m.refresh(cfg)["code"]=="already_current"
    again=manager(tmp_path,c,remote)
    assert again.refresh(cfg)["code"]=="already_current"
    assert len(remote.calls)==2
    c.now+=timedelta(days=1)
    assert again.refresh(cfg)["ok"]
    assert remote.calls[-1][1]["date"]=="2026-12-09"


def test_fallback_prior_day_retry_after_300_seconds(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    c.now+=timedelta(days=1)
    remote.fail_identity=True
    result=m.refresh(cfg)
    assert not result["ok"]
    assert m.status(cfg)["state"]=="fallback"
    assert m.status(cfg)["source_day"]=="2026-12-08"
    assert [x[0] for x in active(m)]==[A]
    old_calls=len(remote.calls)
    c.now+=timedelta(seconds=299)
    assert m.refresh(cfg)["code"]=="retry_later"
    assert len(remote.calls)==old_calls
    c.now+=timedelta(seconds=1)
    remote.fail_identity=False
    remote.items=[dict(id=B,code="ST-02",name="Новый",daily=True,position=1,active=True)]
    assert m.refresh(cfg)["ok"]
    assert [x[0] for x in active(m)]==[B]
    assert m.status(cfg)["state"]=="current"


def test_failure_after_identity_applies_correct_timezone_day_and_retry(tmp_path):
    c=clock();c.now=datetime(2026,12,9,1,tzinfo=timezone.utc)
    remote=Remote();remote.start="06:00:00";remote.fail_stages=True
    m=manager(tmp_path,c,remote);cfg=config()
    assert not m.refresh(cfg)["ok"]
    # At 01:00 UTC it is still the previous production day.
    assert m.status(cfg)["day"]=="2026-12-08"
    before=len(remote.calls)
    assert m.refresh(cfg)["code"]=="retry_later"
    assert len(remote.calls)==before
    c.now+=timedelta(hours=5)
    remote.fail_stages=False
    assert m.refresh(cfg)["ok"]
    assert m.status(cfg)["day"]=="2026-12-09"


def test_manual_refresh_bypasses_success(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    remote.items=[dict(id=B,code="ST-02",name="Новый",daily=False,position=1,active=True)]
    assert m.refresh(cfg,force=True)["ok"]
    assert [x[0] for x in active(m)]==[B]


def test_worked_stage_is_kept_at_end_for_today_only(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    # Historical local stage g receives a real weighing today.
    local=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    local.create(request(),lookup(),Runtime())
    remote.items=[dict(id=A,code="ST-01",name="Из 1С",daily=True,position=1,active=True)]
    assert m.refresh(cfg)["ok"]
    rows=active(m)
    assert rows[0]==(A,1,1)
    assert rows[-1][0]=="g" and rows[-1][1]==0
    c.now+=timedelta(days=1)
    assert m.refresh(cfg)["ok"]
    assert "g" not in [x[0] for x in active(m)]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT 1 FROM weighings WHERE stage_id='g'").fetchone()


def test_after_month_delete_unseen_only_if_no_weighings(tmp_path):
    c=clock();remote=Remote();cfg=config();m=manager(tmp_path,c,remote)
    remote.items=[dict(id=A,code="A",name="Этап A",daily=True,position=1,active=True)]
    assert m.refresh(cfg)["ok"]
    # The seeded local g has a weighing, so it must never be removed.
    # A has no weighing and disappears from subsequent replies.
    with m._outbox(cfg)._transaction() as db:
        # Journal requires the original stock and local stage.
        db.execute("UPDATE production_stages SET active=1 WHERE id='g'")
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    journal.create(request(),lookup(),Runtime())
    remote.items=[dict(id=B,code="B",name="Этап B",daily=True,position=1,active=True)]
    c.now+=timedelta(days=1)
    assert m.refresh(cfg)["ok"]
    c.now+=timedelta(days=31)
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT 1 FROM production_stages WHERE id=?", (A,)).fetchone() is None
        assert db.execute("SELECT 1 FROM production_stages WHERE id='g'").fetchone() is not None
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_duplicate_or_legacy_paginated_response_never_replaces_active_list(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    stage=dict(id=B,code="B",name="B",daily=True,position=1,active=True)
    remote.items=[stage,dict(stage,name="duplicate")]
    assert m.refresh(cfg,force=True)["code"]=="duplicate_stage"
    assert [x[0] for x in active(m)]==[A]
    remote.items=[stage]
    for extra in ({"next_cursor": "next-page", "complete": False},
                  {"next_cursor": None, "complete": True}):
        remote.extra_data=extra
        assert m.refresh(cfg,force=True)["code"]=="invalid_stages"
        assert [x[0] for x in active(m)]==[A]
    remote.extra_data={}
    assert m.refresh(cfg,force=True)["ok"]
    assert [x[0] for x in active(m)]==[B]


def test_single_full_response_can_hold_more_than_old_page_limit(tmp_path):
    from uuid import NAMESPACE_URL, uuid5
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[
        dict(id=str(uuid5(NAMESPACE_URL, f"stage-{i}")), code=f"ST-{i}",
             name=f"Этап {i}", daily=False, position=i+1, active=True)
        for i in range(501)
    ]
    assert m.refresh(cfg)["ok"]
    assert len(active(m))==501
    assert [kind for kind,_ in remote.calls]==["GetIdentity","GetStages"]


def test_database_switch_is_rejected_without_destroying_fallback(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    cfg["one_c"]["base_url"]="https://another.invalid/base/hs/arm"
    assert m.refresh(cfg,force=True)["code"]=="database_binding_mismatch"
    assert [x[0] for x in active(m)]==[A]
    assert m.status(cfg)["state"]=="fallback"  # old base is never treated as current


def test_production_day_boundary():
    now=datetime(2026,12,9,2,59,59,tzinfo=timezone.utc)
    assert production_day(now,"06:00:00","Europe/Moscow").isoformat()=="2026-12-08"
    now+=timedelta(seconds=1)
    assert production_day(now,"06:00:00","Europe/Moscow").isoformat()=="2026-12-09"
