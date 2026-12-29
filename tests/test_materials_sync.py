"""GetMaterials full snapshots: missing material UID zeroes balance, not history."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from arm_journal import JournalStore
from arm_materials import MaterialsSynchronizer, MaterialsSyncError, validate_get_materials
from arm_relational import catalog
from arm_settings import defaults
from arm_stages import StageSynchronizer
from test_stage_sync import (
    A, B, DB, STATION, RAW_A, RAW_B, FakeStation, Remote,
    material, stage, clock,
)

LOT_A = "b06a1709-c2fb-4e52-ad87-f6db9a1a6b9a"
LOT_A2 = "207c55c9-a383-410e-bc72-61967bdf9cff"
LOT_B = "730ed072-9710-4ab9-8cd8-31b9cb45c90c"
OTHER = "f61ce872-5127-4512-968a-8fd78943f561"


def lot(uid=LOT_A, name="Партия 001", day="2026-12-10", weight=125.75, description=""):
    return dict(UID=uid, Name=name, Date=day, Weight=weight, Description=description)


def stock(uid, *batches):
    return dict(UID=uid, Batches=list(batches))


class MaterialsRemote:
    def __init__(self):
        self.calls = []
        self.stage_data = {A: {"Items": [
            stock(RAW_A, lot()), stock(RAW_B, lot(LOT_B, "Партия 002", weight=7.0))
        ]}}
        self.result = "OK"
        self.db_id = DB

    def __call__(self, _config):
        return self

    def call(self, operation, data):
        self.calls.append((operation, data))
        if operation == "GetIdentity":
            assert data == {"WorkstationUID": STATION}
            payload = dict(DatabaseUID=self.db_id, Timezone="Etc/UTC",
                           ProductionDayStart="00:00:00")
            result = "OK"
        elif operation == "GetMaterials":
            assert set(data) == {"DatabaseUID", "WorkstationUID", "Date", "StageUID"}
            assert data["DatabaseUID"] == DB and data["WorkstationUID"] == STATION
            assert data["Date"] == "2026-12-10"
            payload = deepcopy(self.stage_data[data["StageUID"]])
            result = self.result
        else:
            raise AssertionError(operation)
        return SimpleNamespace(kind="json", transport_ok=True, result=result,
                               body={"Data": payload})


def prepared(tmp_path, *, two_stages=False):
    c = clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    cfg = defaults()
    cfg["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
    JournalStore(tmp_path / "arm_outbox.sqlite3", clock=c)
    stages_remote = Remote()
    stages_remote.items = [
        stage(UID=A, Name="Обвалка", Daily=True, Position=1, Active=True,
              Materials=[material(UID=RAW_A),
                         material(UID=RAW_B, Name="Грудинка")]),
    ]
    if two_stages:
        stages_remote.items.append(
            stage(UID=B, Name="Вторая обвалка", Daily=True, Position=2,
                  Active=True, Materials=[material(UID=RAW_A)]))
    stages = StageSynchronizer(tmp_path, clock=c, client_factory=stages_remote,
                               workstation_factory=FakeStation)
    assert stages.refresh(cfg)["ok"]
    remote = MaterialsRemote()
    if two_stages:
        remote.stage_data[B] = {"Items": [stock(RAW_A, lot())]}
    materials = MaterialsSynchronizer(tmp_path, clock=c, client_factory=remote,
                                      workstation_factory=FakeStation)
    return materials, cfg, remote


def rows(materials, cfg, stage_id=A):
    with materials._outbox(cfg)._transaction() as db:
        return [tuple(r) for r in db.execute("""
            SELECT b.id,b.nomenclature_id,b.number,s.weight_nkg
            FROM arm_batch_stock_v1 s JOIN batches b ON b.id=s.batch_id
            JOIN arm_batch_stage_v1 m ON m.batch_id=s.batch_id
            WHERE m.stage_id=? AND b.nomenclature_id IN (?,?)
            ORDER BY b.id""", (stage_id, RAW_A, RAW_B))]


def test_getmaterials_success_then_omitted_uid_zeroes_only_weight(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    result = materials.refresh(cfg)
    assert result["ok"] and result["materials"] == 2 and result["stages"] == 1
    assert remote.calls[-1] == ("GetMaterials", {
        "DatabaseUID": DB, "WorkstationUID": STATION,
        "Date": "2026-12-10", "StageUID": A,
    })
    values = {r[0]: r[3] for r in rows(materials, cfg)}
    assert values[LOT_A] == 125750000000 and values[LOT_B] == 7000000000

    # RAW_B omitted; older RAW_A batch also omitted. Both are zeroed,
    # while stable batch/nomenclature UIDs remain intact for history.
    remote.stage_data[A] = {"Items": [
        stock(RAW_A, lot(LOT_A2, "Партия новая", weight=12.25))
    ]}
    assert materials.refresh(cfg)["ok"]
    state = {r[0]: r for r in rows(materials, cfg)}
    assert LOT_A not in state and LOT_B not in state, "omitted parties no longer belong to active stage"
    assert state[LOT_A2][1] == RAW_A and state[LOT_A2][3] == 12250000000
    with materials._outbox(cfg)._transaction() as db:
        weights = dict(db.execute("SELECT batch_id, weight_nkg FROM arm_batch_stock_v1"))
        assert weights[LOT_A] == 0 and weights[LOT_B] == 0
        assert db.execute("SELECT id FROM batches WHERE id=?", (LOT_A,)).fetchone()
        snapshot = catalog(db)
        assert "Грудинка" in [x["name"] for x in snapshot["materials"][A]]
        assert not any(x["name"] == "Грудинка" and x["stage"] == A
                       for x in snapshot["stock"]), "omitted batch is not displayed at its stage"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_getmaterials_empty_items_zeroes_all_raw_stock(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    remote.stage_data[A] = {"Items": []}
    assert materials.refresh(cfg)["ok"]
    assert rows(materials, cfg) == [], "empty stage snapshot clears active parties"
    with materials._outbox(cfg)._transaction() as db:
        assert all(r[0] == 0 for r in db.execute(
            "SELECT weight_nkg FROM arm_batch_stock_v1")), "historical UID retained at zero"


@pytest.mark.parametrize("bad", [
    {"items": []},                          # wrong case
    {"Items": [], "Extra": 0},               # not a complete valid shape
    {"Items": None},
    {"Items": [dict(UID=RAW_A)]},           # missing Batches
    {"Items": [{"Batches": []}]},           # missing UID, not omission
    {"Items": [stock(RAW_A, lot(weight=-2))]},
    {"Items": [stock(RAW_A, lot(weight=True))]},
    {"Items": [stock(RAW_A, lot(weight="2.1234567891"))]},
    {"Items": [stock(RAW_A, lot(day="bad"))]},
    {"Items": [stock(RAW_A, lot(name=""))]},
    {"Items": [stock(RAW_A, lot(description=123))]},
    {"Items": [stock(RAW_A, lot(description=None))]},
    {"Items": [stock(RAW_A, lot(description="x" * 65537))]},
    {"Items": [stock(RAW_A, dict(lot(), description="не PascalCase"))]},
    {"Items": [stock(RAW_A, lot(LOT_A), lot(LOT_A))]},
    {"Items": [stock(RAW_A, lot(LOT_A)), stock(RAW_A)]},
    {"Items": [stock(OTHER, lot())]},       # UID not in stage assortment
])
def test_invalid_getmaterials_does_not_zero_known_balances(tmp_path, bad):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    before = rows(materials, cfg)
    remote.stage_data[A] = bad
    result = materials.refresh(cfg)
    assert result["ok"] is False
    assert rows(materials, cfg) == before


@pytest.mark.parametrize("status", ["ERROR", "WAIT"])
def test_error_or_wait_cannot_zero_balances(tmp_path, status):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    before = rows(materials, cfg)
    remote.result = status
    remote.stage_data[A] = {"Items": []}
    assert materials.refresh(cfg)["code"] == "materials_not_ready"
    assert rows(materials, cfg) == before


def test_changing_1c_database_does_not_replace_snapshot(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    before = rows(materials, cfg)
    remote.db_id = OTHER
    assert materials.refresh(cfg)["code"] == "database_binding_mismatch"
    assert rows(materials, cfg) == before


def test_all_stage_responses_apply_atomically_or_none(tmp_path):
    materials, cfg, remote = prepared(tmp_path, two_stages=True)
    assert materials.refresh(cfg)["ok"]
    before_a = rows(materials, cfg, A)
    before_b = rows(materials, cfg, B)
    remote.stage_data[A] = {"Items": []}
    remote.stage_data[B] = {"items": []}
    assert materials.refresh(cfg)["ok"] is False
    assert rows(materials, cfg, A) == before_a
    assert rows(materials, cfg, B) == before_b
    remote.stage_data[B] = {"Items": []}
    assert materials.refresh(cfg)["ok"]
    assert rows(materials, cfg, A) == []
    assert rows(materials, cfg, B) == []
    with materials._outbox(cfg)._transaction() as db:
        assert all(row[0] == 0 for row in db.execute(
            "SELECT weight_nkg FROM arm_batch_stock_v1"))


def test_batch_uid_cannot_be_reused_for_other_material(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    before = rows(materials, cfg)
    remote.stage_data[A] = {"Items": [stock(RAW_B, lot(LOT_A, "Другая партия"))]}
    assert materials.refresh(cfg)["code"] == "batch_identity_conflict"
    assert rows(materials, cfg) == before


def test_repeated_snapshot_preserves_batch_identity_and_updates_weight(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    remote.stage_data[A] = {"Items": [stock(RAW_A, lot(weight="7.125"))]}
    assert materials.refresh(cfg)["ok"]
    state = {r[0]: r for r in rows(materials, cfg)}
    assert state[LOT_A][3] == 7125000000
    assert LOT_B not in state
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_B,)).fetchone()[0] == 0


def test_cannot_refresh_without_successful_daily_getstages(tmp_path):
    c = clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    cfg = defaults()
    cfg["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
    JournalStore(tmp_path / "arm_outbox.sqlite3", clock=c)
    remote = MaterialsRemote()
    materials = MaterialsSynchronizer(tmp_path, clock=c, client_factory=remote,
                                      workstation_factory=FakeStation)
    assert materials.refresh(cfg)["code"] == "identity_not_bound"
    assert len(remote.calls) == 1


def test_strict_parser_accepts_zero_and_multiple_batches():
    response = SimpleNamespace(
        kind="json", transport_ok=True, result="OK",
        body={"Data": {"Items": [stock(RAW_A, lot(weight=0),
                                              lot(LOT_A2, "Другая", weight="0.000000001"))]}})
    result = validate_get_materials(response)
    assert result[0][1][0][3] == 0
    assert result[0][1][1][3] == 1


def test_multiline_batch_description_is_saved_updated_and_not_lost_on_omission(tmp_path):
    materials, cfg, remote = prepared(tmp_path)
    description = "Смена: утро\nМаркировка: <код & номер>\nДополнительная строка"
    remote.stage_data[A] = {"Items": [
        stock(RAW_A, lot(description=description)),
    ]}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        row = db.execute("SELECT description FROM batches WHERE id=?", (LOT_A,)).fetchone()
        assert row["description"] == description
        exposed = next(x for x in catalog(db)["stock"]
                       if x["party"] == "Партия 001" and x["stage"] == A)
        assert exposed["partyDescription"] == description

    replacement = "Смена: вечер\r\nПервый сорт"
    remote.stage_data[A] = {"Items": [stock(RAW_A, lot(weight=5, description=replacement))]}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        row = db.execute("SELECT description FROM batches WHERE id=?", (LOT_A,)).fetchone()
        assert row["description"] == "Смена: вечер\nПервый сорт"

    # A missing optional Description clears old text on a received batch,
    # but omitting the batch retains its historical metadata.
    remote.stage_data[A] = {"Items": []}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT description FROM batches WHERE id=?", (LOT_A,)).fetchone()[0] == "Смена: вечер\nПервый сорт"
    remote.stage_data[A] = {"Items": [stock(RAW_A, {k: v for k, v in lot().items() if k != "Description"})]}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT description FROM batches WHERE id=?", (LOT_A,)).fetchone()[0] == ""


def test_getmaterials_parser_supports_legacy_batches_without_description():
    response = SimpleNamespace(
        kind="json", transport_ok=True, result="OK",
        body={"Data": {"Items": [stock(
            RAW_A, {k: v for k, v in lot().items() if k != "Description"}
        )]}}
    )
    items = validate_get_materials(response)
    assert items[0][1][0][4] == ""


def test_shared_batch_uid_has_one_global_balance_in_multiple_stages(tmp_path):
    materials, cfg, remote = prepared(tmp_path, two_stages=True)
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        source=db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()
        assert source["weight_nkg"] == 125_750_000_000
        assert [x[0] for x in db.execute(
            "SELECT stage_id FROM arm_batch_stage_v1 WHERE batch_id=? ORDER BY stage_id",
            (LOT_A,))] == sorted([A, B])
        views=[x for x in catalog(db)["stock"] if x["batchUID"] == LOT_A]
        assert len(views) == 2
        assert {x["stage"] for x in views} == {A,B}
        assert [x["balance"] for x in views] == ["125.75","125.75"] or sorted(
            x["balance"] for x in views) == ["125.75","125.75"]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    # The same UID's weight is never summed across the stage replies.
    remote.stage_data[A] = {"Items": [stock(RAW_A,lot(weight="100"))]}
    remote.stage_data[B] = {"Items": [stock(RAW_A,lot(weight="100"))]}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0] == 100_000_000_000
        assert len([x for x in catalog(db)["stock"] if x["batchUID"] == LOT_A]) == 2

    # A stage can omit a shared batch without erasing another stage's stock.
    remote.stage_data[B] = {"Items": []}
    assert materials.refresh(cfg)["ok"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0] == 100_000_000_000
        views=[x for x in catalog(db)["stock"] if x["batchUID"] == LOT_A]
        assert len(views) == 1 and views[0]["stage"] == A


def test_conflicting_shared_uid_weights_reject_entire_snapshot(tmp_path):
    materials, cfg, remote = prepared(tmp_path, two_stages=True)
    assert materials.refresh(cfg)["ok"]
    original_a,original_b = rows(materials,cfg,A),rows(materials,cfg,B)
    remote.stage_data[B] = {"Items": [stock(RAW_A,lot(weight="124.75"))]}
    assert materials.refresh(cfg)["code"] == "shared_batch_conflict"
    assert rows(materials,cfg,A) == original_a
    assert rows(materials,cfg,B) == original_b
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0] == 125_750_000_000


def test_daily_reset_is_once_only_and_preserves_history_and_batch_uid(tmp_path):
    from datetime import timedelta
    from test_journal import Runtime,lookup,request
    from arm_relational import catalog
    materials,cfg,remote=prepared(tmp_path, two_stages=True)
    assert materials.refresh(cfg)["ok"]
    clock_now=materials.clock
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=clock_now)
    payload=request(stage=A,name="Полутуша говяжья",
                    item="Партия 001",party="Партия 001",
                    parts=[],places=1,locations=[],weight_kg="12.5",day="2026-12-10")
    assert journal.create(payload,lookup("demo"),Runtime())["id"] == payload["id"]
    with materials._outbox(cfg)._transaction() as db:
        old_batches=db.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        old_outbox=db.execute("SELECT COUNT(*) FROM arm_outbox_v1").fetchone()[0]
        assert db.execute("SELECT COUNT(*) FROM arm_batch_stage_v1").fetchone()[0] > 0

    clock_now.now+=timedelta(days=1)
    day1=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=clock_now)
    first=day1.list_today(cleanup_enabled=False)
    assert first["day"]=="2026-12-11" and not first["catalog"]["stock"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM arm_batch_stage_v1").fetchone()[0] == 0
        assert all(r[0]==0 for r in db.execute("SELECT weight_nkg FROM arm_batch_stock_v1"))
        assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == old_batches
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM arm_outbox_v1").fetchone()[0] == old_outbox
        assert db.execute("SELECT production_day FROM arm_batch_day_v1").fetchone()[0]=="2026-12-11"

        # First fresh stock of the new day must survive another startup.
        db.execute("UPDATE arm_batch_stock_v1 SET weight_nkg=? WHERE batch_id=?",
                   (42_000_000_000,LOT_A))
        db.execute("INSERT INTO arm_batch_stage_v1 VALUES(?,?)", (A,LOT_A))
    second=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=clock_now)
    assert any(r["batchUID"]==LOT_A and r["balance"]=="42"
               for r in second.list_today(cleanup_enabled=False)["catalog"]["stock"])
    assert second.create(payload,lookup("demo"),Runtime())["replayed"]

    clock_now.now+=timedelta(days=1)
    day2=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=clock_now)
    assert not day2.list_today(cleanup_enabled=False)["catalog"]["stock"]
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_shared_uid_pending_weighs_are_checked_across_stages_in_sqlite(tmp_path):
    from arm_journal import JournalConflict
    from test_journal import Runtime,lookup,request
    materials,cfg,remote=prepared(tmp_path, two_stages=True)
    assert materials.refresh(cfg)["ok"]
    journal=JournalStore(tmp_path/"arm_outbox.sqlite3",clock=materials.clock)
    def weigh(stage_id,weight):
        return request(stage=stage_id,name="Полутуша говяжья",
                       item="Партия 001",party="Партия 001",places=1,
                       parts=[],locations=[],weight_kg=str(weight),day="2026-12-10")
    first=weigh(A,80)
    assert journal.create(first,lookup("demo"),Runtime())["id"]==first["id"]
    with pytest.raises(JournalConflict,match="расчётный остаток"):
        journal.create(weigh(B,60),lookup("demo"),Runtime())
    second=weigh(B,40)
    assert journal.create(second,lookup("demo"),Runtime())["id"]==second["id"]
    current=journal.list_today(cleanup_enabled=False)["records"]
    assert {r["batchUID"] for r in current if r["kind"]=="in"}=={LOT_A}
    assert {r["stage"] for r in current if r["kind"]=="in"}=={A,B}
    with materials._outbox(cfg)._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0]==2
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0]==125_750_000_000


def test_concurrent_receipt_invalidates_materials_snapshot(tmp_path):
    from arm_stock_guard import record_stock_receipt, stock_dirty
    materials, cfg, remote = prepared(tmp_path)
    assert materials.refresh(cfg)["ok"]
    remote_call = remote.call

    def during_refresh(operation, data):
        response = remote_call(operation, data)
        if operation == "GetMaterials":
            with materials._outbox(cfg)._transaction() as db:
                db.execute("UPDATE arm_batch_stock_v1 SET weight_nkg=? WHERE batch_id=?",
                           (100_000_000_000, LOT_A))
                record_stock_receipt(db, LOT_A, False)
        return response

    remote.call = during_refresh
    result = materials.refresh(cfg)
    assert not result["ok"] and result["code"] == "stock_changed_during_refresh"
    with materials._outbox(cfg)._transaction() as db:
        assert stock_dirty(db, LOT_A)
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (LOT_A,)).fetchone()[0] == 100_000_000_000
        assert next(r for r in catalog(db)["stock"] if r["batchUID"] == LOT_A)["stock_unverified"]
    remote.call = remote_call
    assert materials.refresh(cfg)["ok"]
    assert not materials.needs_refresh()
