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
RAW_A = "4a1ea061-432c-4088-a0c2-e1b622cb51aa"
RAW_B = "e19f04f4-48f8-493d-9b88-cb5fd01c8478"
PRODUCT_A = "5327ef87-09ef-4a7d-8d2d-96d2b8ee5e0e"
PRODUCT_B = "5a07acef-f477-49e2-b259-5948aa326088"
PART_FRONT = "564a4ab3-21b9-4ce8-b77a-3fe360f2a291"
PART_BACK = "a2c9011b-1b26-44d3-805d-a5a102596eb4"


def stage(**kwargs):
    result = dict(Materials=[],Products=[])
    result.update(kwargs)
    return result


def part(UID=PART_FRONT,Name="Перед",Priority=1):
    return {"UID":UID,"Name":Name,"Priority":Priority}


def material(UID=RAW_A,Name="Полутуша говяжья",options=None,**extra):
    return dict(UID=UID,Name=Name,PartOptions=[] if options is None else options,**extra)


def product(UID=PRODUCT_A,Name="Лопатка б/к",Position=1,FullName="",GTIN=""):
    return dict(UID=UID,Name=Name,Position=Position,FullName=FullName,GTIN=GTIN)


class FakeStation:
    def __init__(self, directory):
        pass

    def get(self):
        return STATION


class Remote:
    def __init__(self):
        self.calls = []
        self.items = [stage(UID=A,Name="Обвалка",Daily=True,Position=1,Active=True)]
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
            assert set(data) == {"WorkstationUID"}
            assert data["WorkstationUID"] == STATION
            payload = dict(DatabaseUID=self.db_id,Timezone=self.zone,ProductionDayStart=self.start)
        elif name == "GetStages":
            assert set(data) == {"DatabaseUID", "WorkstationUID", "Date"}
            assert data["DatabaseUID"] == self.db_id and data["WorkstationUID"] == STATION
            payload = dict(Items=self.items)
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
    assert remote.calls[-1][1]["Date"]=="2026-12-09"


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
    remote.items=[stage(UID=B,Name="Новый",Daily=True,Position=1,Active=True)]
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
    remote.items=[stage(UID=B,Name="Новый",Daily=False,Position=1,Active=True)]
    assert m.refresh(cfg,force=True)["ok"]
    assert [x[0] for x in active(m)]==[B]


def test_worked_stage_is_kept_at_end_for_today_only(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    # Historical local stage g receives a real weighing today.
    local=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    local.create(request(),lookup(),Runtime())
    remote.items=[stage(UID=A,Name="Из 1С",Daily=True,Position=1,Active=True)]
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
    remote.items=[stage(UID=A,Name="Этап A",Daily=True,Position=1,Active=True)]
    assert m.refresh(cfg)["ok"]
    # The seeded local g has a weighing, so it must never be removed.
    # A has no weighing and disappears from subsequent replies.
    with m._outbox(cfg)._transaction() as db:
        # Journal requires the original stock and local stage.
        db.execute("UPDATE production_stages SET active=1 WHERE id='g'")
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    journal.create(request(),lookup(),Runtime())
    remote.items=[stage(UID=B,Name="Этап B",Daily=True,Position=1,Active=True)]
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
    stage_b=stage(UID=B,Name="B",Daily=True,Position=1,Active=True)
    remote.items=[stage_b,dict(stage_b,Name="duplicate")]
    assert m.refresh(cfg,force=True)["code"]=="duplicate_stage"
    assert [x[0] for x in active(m)]==[A]
    remote.items=[stage_b]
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
        stage(UID=str(uuid5(NAMESPACE_URL, f"stage-{i}")),
             Name=f"Этап {i}", Daily=False, Position=i+1, Active=True)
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


def test_nested_assortments_are_persisted_and_returned_for_each_stage(tmp_path):
    from arm_relational import catalog
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[
        stage(UID=A,Name="Обвалка",Daily=True,Position=1,Active=True,
              Materials=[material(options=[part(UID=PART_BACK,Name="Зад",Priority=20),
                                         part(UID=PART_FRONT,Name="Перед",Priority=10)]),
                         material(UID=RAW_B,Name="Грудинка")],
              Products=[product(Position=2),product(UID=PRODUCT_B,Name="Обрезь",Position=1)]),
        stage(UID=B,Name="Жиловка",Daily=False,Position=2,Active=True,
              Materials=[material(options=[part(UID=PART_FRONT,Name="Перед",Priority=10),
                                         part(UID=PART_BACK,Name="Зад",Priority=20)])],
              Products=[product(Position=3)])
    ]
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        rows=[tuple(r) for r in db.execute("""SELECT stage_id,nomenclature_id,parts_required
            FROM stage_materials ORDER BY stage_id,nomenclature_id""")]
        assert rows==sorted([(A,RAW_A,1),(A,RAW_B,0),(B,RAW_A,1)])
        assert [tuple(r) for r in db.execute("""SELECT part_id,name,priority
            FROM arm_part_options_v1 WHERE nomenclature_id=? ORDER BY priority,part_id""",
            (RAW_A,))]==[(PART_FRONT,"Перед",10),(PART_BACK,"Зад",20)]
        item=catalog(db)
        assert item["products"][A]==[
            {"id":PRODUCT_B,"name":"Обрезь","priority":1,"fullName":"Обрезь","gtin":""},
            {"id":PRODUCT_A,"name":"Лопатка б/к","priority":2,"fullName":"Лопатка б/к","gtin":""},
        ]
        assert item["products"][B]==[{"id":PRODUCT_A,"name":"Лопатка б/к","priority":3,"fullName":"Лопатка б/к","gtin":""}]
        assert item["materials"][A]==[
            {"id":RAW_B,"name":"Грудинка"},
            {"id":RAW_A,"name":"Полутуша говяжья"},
        ]
        assert item["materialPartOptionsByUID"][RAW_A]==[
            {"id":PART_FRONT,"name":"Перед","priority":10},
            {"id":PART_BACK,"name":"Зад","priority":20}]
        assert item["materialParts"]["Полутуша говяжья"]==["Перед","Зад"]
    # The entries are available without a separate GetNomenclature call.
    assert [name for name,_ in remote.calls]==["GetIdentity","GetStages"]


def test_manual_refresh_replaces_assortments_and_preserves_retained_stage(tmp_path):
    from arm_relational import catalog
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[
        stage(UID=A,Name="A",Daily=True,Position=1,Active=True,
              Materials=[material()],Products=[product()]),
        stage(UID=B,Name="B",Daily=True,Position=2,Active=True,
              Materials=[material(UID=RAW_B,Name="Грудинка")],Products=[product(UID=PRODUCT_B,Name="Обрезь")]),
    ]
    assert m.refresh(cfg)["ok"]
    remote.items=[stage(UID=A,Name="Новый A",Daily=True,Position=1,Active=True,
                        Materials=[],Products=[product(UID=PRODUCT_B,Name="Новое название",Position=7)])]
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        items=catalog(db)
        assert items["materials"][A]==[]
        assert items["products"][A]==[
            {"id":PRODUCT_B,"name":"Новое название","priority":7,"fullName":"Новое название","gtin":""}]
        # B is no longer active but keeps stored relations for historical use.
        assert [tuple(r) for r in db.execute(
            "SELECT nomenclature_id FROM stage_materials WHERE stage_id=?", (B,))]==[(RAW_B,)]


def test_invalid_nested_assortments_cannot_partially_change_sqlite(tmp_path):
    from copy import deepcopy
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[stage(UID=A,Name="A",Daily=True,Position=1,Active=True,
                       Materials=[material()],Products=[product()])]
    assert m.refresh(cfg)["ok"]
    originals=deepcopy(remote.items)
    bad=[
        {k:v for k,v in originals[0].items() if k!="Materials"},
        dict(originals[0], Materials=[material(options="yes")]),
        dict(originals[0], Materials=[material(UID="bad")]),
        dict(originals[0], Materials=[material(),material()]),
        dict(originals[0], Products=[product(UID=RAW_A)]),  # kind clash
        dict(originals[0], Products=[product(Position="1")]),
        dict(originals[0], Materials=[dict(UID=RAW_A,Name="Полутуша говяжья",Parts=True)]),
        dict(originals[0], Materials=[dict(UID=RAW_A,Name="Полутуша говяжья")]),
        dict(originals[0], Materials=[material(options=["Перед","Зад"])]),
        dict(originals[0], Materials=[material(options=[part(),part()])]),
        dict(originals[0], Materials=[material(options=[
            part(),part(UID=PART_BACK,Name="Перед",Priority=2)])]),
        dict(originals[0], Materials=[material(options=[part(Priority="1")])]),
        dict(originals[0], Materials=[material(options=[part(UID="")])]),
    ]
    for item in bad:
        remote.items=[item]
        assert not m.refresh(cfg,force=True)["ok"]
        with m._outbox(cfg)._transaction() as db:
            assert [tuple(r) for r in db.execute(
                "SELECT nomenclature_id FROM stage_materials WHERE stage_id=?", (A,))]==[(RAW_A,)]
            assert [tuple(r) for r in db.execute(
                "SELECT nomenclature_id FROM stage_products WHERE stage_id=?", (A,))]==[(PRODUCT_A,)]
    assert m.status(cfg)["state"]=="current"


def test_part_options_count_drives_required_parts_and_full_replacement(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[stage(UID=A,Name="A",Daily=True,Position=1,Active=True,
                       Materials=[material(options=[])],Products=[])]
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT parts_required FROM stage_materials WHERE stage_id=?",(A,)).fetchone()[0]==0
        assert not db.execute("SELECT 1 FROM arm_part_options_v1 WHERE nomenclature_id=?",(RAW_A,)).fetchone()
    remote.items[0]["Materials"][0]["PartOptions"]=[part()]
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT parts_required FROM stage_materials WHERE stage_id=?",(A,)).fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM arm_part_options_v1 WHERE nomenclature_id=?",(RAW_A,)).fetchone()[0]==1
    remote.items[0]["Materials"][0]["PartOptions"]=[
        part(UID=PART_BACK,Name="Зад",Priority=2),
        part(UID=PART_FRONT,Name="Перед",Priority=1)]
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT parts_required FROM stage_materials WHERE stage_id=?",(A,)).fetchone()[0]==1
        assert [r[0] for r in db.execute("""SELECT part_id FROM arm_part_options_v1
             WHERE nomenclature_id=? ORDER BY priority,part_id""",(RAW_A,))]==[PART_FRONT,PART_BACK]
    remote.items[0]["Materials"][0]["PartOptions"]=[]
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT parts_required FROM stage_materials WHERE stage_id=?",(A,)).fetchone()[0]==0
        assert not db.execute("SELECT 1 FROM arm_part_options_v1 WHERE nomenclature_id=?",(RAW_A,)).fetchone()



def test_part_option_ids_preserved_with_name_snapshot_on_weighing(tmp_path):
    from arm_relational import ensure_batch
    from arm_journal import JournalStore, JournalConflict
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[stage(UID=A,Name="Обвалка",Daily=True,Position=1,Active=True,
         Materials=[material(options=[
             part(UID=PART_BACK,Name="Зад",Priority=2),
             part(UID=PART_FRONT,Name="Перед",Priority=1)])],Products=[])]
    assert m.refresh(cfg)["ok"]
    # Simulate a validated 1C material batch/stock. GetStages itself
    # never generates stock balances or adopts demo balances.
    with m._outbox(cfg)._transaction() as db:
        bid=ensure_batch(db,RAW_A,"P-001")
        db.execute("INSERT INTO arm_batch_stock_v1 VALUES(?,?,?)",
                   (bid,200_000_000_000,"2026-12-08"))
        db.execute("INSERT INTO arm_batch_stage_v1 VALUES(?,?)",(A,bid))
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    input_request=request(stage=A,item="P-001",party="P-001",parts=[PART_FRONT,PART_BACK],locations=[])
    created=journal.create(input_request,lookup(),Runtime())
    assert created["record"]["parts"]==["Перед","Зад"]
    assert created["record"]["part_ids"]==[PART_FRONT,PART_BACK]
    assert journal.create(input_request,lookup(),Runtime())["replayed"]
    assert journal.list_today()["records"][0]["part_ids"]==[PART_FRONT,PART_BACK]
    with m._outbox(cfg)._transaction() as db:
        assert [tuple(row) for row in db.execute("""SELECT place_no,part_id
          FROM arm_weighing_part_uid_v1 WHERE weighing_id=? ORDER BY place_no""",
          (input_request["id"],))]==[(1,PART_FRONT),(2,PART_BACK)]
        assert [tuple(row) for row in db.execute("""SELECT place_no,part
          FROM weighing_parts WHERE weighing_id=? ORDER BY place_no""",
          (input_request["id"],))]==[(1,"Перед"),(2,"Зад")]
    remote.items[0]["Materials"][0]["PartOptions"]=[
        part(UID=PART_FRONT,Name="Передняя часть",Priority=2),
        part(UID=PART_BACK,Name="Задняя часть",Priority=1)]
    assert m.refresh(cfg,force=True)["ok"]
    assert journal.list_today()["records"][0]["parts"]==["Перед","Зад"]
    with pytest.raises(JournalConflict):
        journal.create(request(stage=A,item="P-001",party="P-001",
                       parts=["Перед","Зад"],locations=[]),lookup(),Runtime())


def test_single_part_option_never_requires_saved_parts(tmp_path):
    from arm_relational import ensure_batch
    from arm_journal import JournalStore,JournalConflict
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.items=[stage(UID=A,Name="A",Daily=True,Position=1,Active=True,
               Materials=[material(options=[part()])],Products=[])]
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        bid=ensure_batch(db,RAW_A,"P-001")
        db.execute("INSERT INTO arm_batch_stock_v1 VALUES(?,?,?)",
                   (bid,200_000_000_000,"2026-12-08"))
        db.execute("INSERT INTO arm_batch_stage_v1 VALUES(?,?)",(A,bid))
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=c)
    valid=request(stage=A,item="P-001",party="P-001",parts=[],locations=[])
    assert journal.create(valid,lookup(),Runtime())["record"]["parts"]==[]
    with pytest.raises(JournalConflict):
        journal.create(request(stage=A,item="P-001",party="P-001",parts=[PART_FRONT]*2,locations=[]),
                       lookup(),Runtime())


def test_stage_payload_has_only_uid_and_name_without_legacy_code(tmp_path):
    from arm_relational import catalog
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert "code" not in {r["name"] for r in db.execute("PRAGMA table_info(production_stages)")}
        assert set(catalog(db)["stages"][0])=={"id","name","daily"}
    # A legacy 1C response with a stage code must not replace active data.
    remote.items=[dict(remote.items[0],code="OLD")]
    assert m.refresh(cfg,force=True)["code"]=="invalid_stages"
    assert [r[0] for r in active(m)]==[A]


def test_legacy_lowercase_stages_and_part_options_are_rejected(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    assert m.refresh(cfg)["ok"]
    good=remote.items[0].copy()
    mutations=[
        dict(good, id=A),
        dict(good, name="old"),
        dict(good, daily=True),
        dict(good, position=1),
        dict(good, active=True),
        dict(good, Materials=[material(options=[{"id":PART_FRONT,"name":"Перед","priority":1}])]),
        dict(good, Materials=[material(options=[{"UID":PART_FRONT,"Name":"Перед","priority":1}])]),
        dict(good, Products=[{"UID":PRODUCT_A,"Name":"Лопатка", "position":1}]),
    ]
    for item in mutations:
        remote.items=[item]
        outcome=m.refresh(cfg,force=True)
        assert not outcome["ok"],outcome
        assert [row[0] for row in active(m)]==[A]
    remote.items=[good]
    remote.extra_data={"items":[]}
    assert m.refresh(cfg,force=True)["code"]=="invalid_stages"


def test_legacy_identity_data_names_do_not_update_stage_binding(tmp_path):
    c=clock();remote=Remote();m=manager(tmp_path,c,remote);cfg=config()
    remote.zone="Etc/UTC"
    assert m.refresh(cfg)["ok"]
    orig=remote.call
    def old_identity(name,data):
        if name=="GetIdentity":
            return SimpleNamespace(kind="json",transport_ok=True,result="OK",
                body={"Data":{"database_id":DB,"timezone":"Etc/UTC","production_day_start":"00:00:00"}})
        return orig(name,data)
    remote.call=old_identity
    assert m.refresh(cfg,force=True)["code"]=="invalid_identity"
    assert [row[0] for row in active(m)]==[A]


def test_get_stages_matches_agreed_wire_envelope_and_accepts_priority(tmp_path):
    from arm_relational import catalog
    c = clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    remote = Remote()
    remote.items = [stage(
        UID=A, Name="Обвалка говядины", Daily=True, Position=1, Active=True,
        Materials=[material(options=[
            part(UID=PART_BACK, Name="Зад", Priority=2),
            part(UID=PART_FRONT, Name="Перед", Priority=1)])],
        Products=[product()])]
    m = manager(tmp_path, c, remote)
    assert m.refresh(config())["ok"]
    assert remote.calls[-1] == ("GetStages", {
        "DatabaseUID": DB, "WorkstationUID": STATION, "Date": "2026-12-10"})
    with m._outbox(config())._transaction() as db:
        assert catalog(db)["materialPartOptionsByUID"][RAW_A] == [
            {"id": PART_FRONT, "name": "Перед", "priority": 1},
            {"id": PART_BACK, "name": "Зад", "priority": 2}]


def test_product_metadata_last_wire_occurrence_and_catalog_persistence(tmp_path):
    from arm_relational import catalog
    c=clock(); remote=Remote(); m=manager(tmp_path,c,remote); cfg=config()
    remote.items=[
        stage(UID=A,Name="A",Daily=True,Position=20,
              Products=[product(Position=2,FullName="Первое полное имя",GTIN="00123456789012")]),
        stage(UID=B,Name="B",Daily=True,Position=1,
              Products=[product(Position=3,FullName="Последнее полное имя",GTIN="0000123")]),
    ]
    assert m.refresh(cfg)["ok"]
    # Reopen the same database, and verify that the global product metadata
    # is the last in the JSON array even though its stage Position is lower.
    reopened=manager(tmp_path,c,remote)
    with reopened._outbox(cfg)._transaction() as db:
        stored=db.execute("SELECT full_name,gtin,typeof(gtin) FROM nomenclature WHERE id=?",
                          (PRODUCT_A,)).fetchone()
        assert tuple(stored)==("Последнее полное имя","0000123","text")
        items=catalog(db)["products"]
        assert items[A]==[{"id":PRODUCT_A,"name":"Лопатка б/к","priority":2,
                           "fullName":"Последнее полное имя","gtin":"0000123"}]
        assert items[B]==[{"id":PRODUCT_A,"name":"Лопатка б/к","priority":3,
                           "fullName":"Последнее полное имя","gtin":"0000123"}]
    remote.items.reverse()
    assert reopened.refresh(cfg,force=True)["ok"]
    with reopened._outbox(cfg)._transaction() as db:
        assert tuple(db.execute("SELECT full_name,gtin FROM nomenclature WHERE id=?",
                                (PRODUCT_A,)).fetchone())==("Первое полное имя","00123456789012")
    # Empty strings are valid and replace old values; whitespace-only names
    # also use Name. GTIN remains an opaque string, without digit/checksum rules.
    remote.items=[stage(UID=A,Name="A",Daily=True,Position=1,
                        Products=[product(FullName="   ",GTIN="not a numeric GTIN")])]
    assert reopened.refresh(cfg,force=True)["ok"]
    with reopened._outbox(cfg)._transaction() as db:
        assert tuple(db.execute("SELECT full_name,gtin FROM nomenclature WHERE id=?",
                                (PRODUCT_A,)).fetchone())==("Лопатка б/к","not a numeric GTIN")
    remote.items[0]["Products"]=[product(FullName="",GTIN="")]
    assert reopened.refresh(cfg,force=True)["ok"]
    with reopened._outbox(cfg)._transaction() as db:
        assert tuple(db.execute("SELECT full_name,gtin FROM nomenclature WHERE id=?",
                                (PRODUCT_A,)).fetchone())==("Лопатка б/к","")


def test_inactive_stage_last_metadata_does_not_activate_its_membership(tmp_path):
    from arm_relational import catalog
    c=clock(); remote=Remote(); m=manager(tmp_path,c,remote); cfg=config()
    remote.items=[
        stage(UID=A,Name="A",Daily=True,Position=1,Products=[product(FullName="Активное")]),
        stage(UID=B,Name="B",Daily=True,Position=2,Active=False,
              Products=[product(FullName="Последнее",GTIN="0000")]),
    ]
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        items=catalog(db)["products"]
        assert B not in items
        assert items[A][0]["fullName"]=="Последнее"
        assert items[A][0]["gtin"]=="0000"


def test_invalid_product_metadata_rejects_complete_snapshot_without_mutation(tmp_path):
    c=clock(); remote=Remote(); m=manager(tmp_path,c,remote); cfg=config()
    remote.items=[stage(UID=A,Name="A",Daily=True,Position=1,
                        Products=[product(FullName="Старое полное имя",GTIN="000123")])]
    assert m.refresh(cfg)["ok"]
    invalid=[
        {k:v for k,v in product().items() if k!="FullName"},
        {k:v for k,v in product().items() if k!="GTIN"},
        product(FullName=None),product(FullName=123),product(FullName=[]),
        product(GTIN=None),product(GTIN=123),product(GTIN=False),product(GTIN={}),
    ]
    for bad in invalid:
        remote.items=[
            stage(UID=A,Name="A",Daily=True,Position=1,
                  Products=[product(FullName="Нельзя записать",GTIN="999")]),
            stage(UID=B,Name="B",Daily=True,Position=2,Products=[bad]),
        ]
        assert not m.refresh(cfg,force=True)["ok"]
        with m._outbox(cfg)._transaction() as db:
            assert tuple(db.execute("SELECT full_name,gtin FROM nomenclature WHERE id=?",
                                    (PRODUCT_A,)).fetchone())==("Старое полное имя","000123")
            assert db.execute("SELECT COUNT(*) FROM stage_products WHERE stage_id=?",(B,)).fetchone()[0]==0


def test_last_name_by_uid_across_stages(tmp_path):
    c=clock(); remote=Remote(); m=manager(tmp_path,c,remote); cfg=config()
    remote.items=[
        stage(UID=A,Name="Коммерция",Daily=True,Position=20,
              Materials=[material(Name="Полное имя сырья")],
              Products=[product(Name="Первое имя продукции",Position=2)]),
        stage(UID=B,Name="Магазины",Daily=True,Position=1,
              Materials=[material(Name="Короткое имя сырья")],
              Products=[product(Name="Последнее имя продукции",Position=3)]),
    ]
    assert m.refresh(cfg)["ok"]
    with m._outbox(cfg)._transaction() as db:
        for uid, expected in ((RAW_A,"Короткое имя сырья"),
                              (PRODUCT_A,"Последнее имя продукции")):
            assert db.execute("SELECT name FROM nomenclature WHERE id=?",(uid,)).fetchone()[0]==expected
        assert db.execute("SELECT COUNT(*) FROM stage_materials WHERE nomenclature_id=?",(RAW_A,)).fetchone()[0]==2
        assert db.execute("SELECT COUNT(*) FROM stage_products WHERE nomenclature_id=?",(PRODUCT_A,)).fetchone()[0]==2
    remote.items.reverse()
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT name FROM nomenclature WHERE id=?",(RAW_A,)).fetchone()[0]=="Полное имя сырья"
    remote.items[1]["Active"]=False
    assert m.refresh(cfg,force=True)["ok"]
    with m._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT name FROM nomenclature WHERE id=?",(RAW_A,)).fetchone()[0]=="Полное имя сырья"
        assert db.execute("SELECT active FROM production_stages WHERE id=?",(A,)).fetchone()[0]==0


def test_stage_diagnostics_preserve_conflict_checks(tmp_path, caplog):
    c=clock(); remote=Remote(); m=manager(tmp_path,c,remote); cfg=config()
    first=stage(UID=A,Name="Коммерция",Daily=True,Position=1,
                Materials=[material(options=[part()])])
    remote.items=[first]
    assert m.refresh(cfg)["ok"]
    for second, code in [
        (stage(UID=B,Name="Магазины",Daily=True,Position=2,
               Products=[product(UID=RAW_A)]),"nomenclature_identity_conflict"),
        (stage(UID=B,Name="Магазины",Daily=True,Position=2,
               Materials=[material(options=[])]),"parts_options_conflict"),
        (stage(UID=B,Name="Магазины",Daily=True,Position=2,
               Materials=[material(options=[part()]),material(options=[part()])]),
         "duplicate_nomenclature"),
    ]:
        remote.items=[first,second]
        result=m.refresh(cfg,force=True)
        assert not result["ok"] and result["code"]==code
        assert code in result["message"] and result["reason"] in result["message"]
        assert m.status(cfg)["error_code"]==code
        assert RAW_A in caplog.text and B in caplog.text
        assert [x[0] for x in active(m)]==[A]
    remote.items=[first]
    assert m.refresh(cfg,force=True)["ok"]
    assert m.status(cfg)["error_code"] is None
