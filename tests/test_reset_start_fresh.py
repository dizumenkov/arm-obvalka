"""A one-time reset never destroys the only copy or recreates legacy tables."""
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3

import pytest

from arm_journal import JournalStore
from arm_reset_start_fresh import ResetError, reset, audit
from arm_relational import LEGACY_TABLES
from arm_settings import defaults
from arm_sqlite_cleanup import maintain
from arm_stages import StageSynchronizer
from arm_materials import MaterialsSynchronizer
from test_journal import Clock, Runtime, lookup, request
from test_stage_sync import (
    A, RAW_A, RAW_B, PRODUCT_A, FakeStation, Remote, material, product, stage,
)
from test_materials_sync import MaterialsRemote, LOT_A


def prepare(tmp_path, *, weighing=True):
    path = tmp_path / "arm_outbox.sqlite3"
    store = JournalStore(path, clock=Clock())
    record = store.create(request(), lookup(), Runtime())["record"] if weighing else None
    return path, store, record


def tables_of(path):
    with sqlite3.connect(path) as db:
        return {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def test_dry_run_never_modifies_database_or_settings(tmp_path):
    path, store, record = prepare(tmp_path)
    settings = tmp_path / "settings.json"
    settings.write_text('{"printer":"keep"}', encoding="utf-8")
    before = path.read_bytes()
    report = reset(path, today="2026-12-15")
    assert report["mode"] == "dry-run"
    assert report["before"]["version"] == 2
    assert report["before"]["weighings_to_delete"] == 1
    assert report["before"]["unsent_or_unconfirmed_1c_operations"] == 1
    assert set(LEGACY_TABLES) <= set(report["before"]["legacy_tables"])
    assert report["production_day"] == "2026-12-15"
    assert path.read_bytes() == before
    assert settings.read_text(encoding="utf-8") == '{"printer":"keep"}'
    assert not (tmp_path / "backups").exists()
    assert store.get_record(record["id"])["id"] == record["id"]


def test_reject_unconfirmed_reset_pending_outbox_or_invalid_date(tmp_path):
    path, store, record = prepare(tmp_path)
    before = path.read_bytes()
    with pytest.raises(ResetError, match="--confirm RESET"):
        reset(path, apply=True)
    with pytest.raises(ResetError, match="неподтверждённых операций"):
        reset(path, apply=True, confirm="RESET")
    with pytest.raises(ResetError, match="Дата должна"):
        reset(path, today="2026-13-99")
    assert path.read_bytes() == before
    assert store.get_record(record["id"])["id"] == record["id"]


def test_reset_removes_all_history_and_legacy_after_backup(tmp_path):
    path, store, record = prepare(tmp_path)
    settings = tmp_path / "settings.json"
    settings.write_text("keep1Cprinters", encoding="utf-8")
    with store.outbox._transaction() as db:
        db.execute("""CREATE TABLE arm_materials_sync_v1 (
            stage_id TEXT PRIMARY KEY, last_success TEXT NOT NULL)""")
        db.execute("INSERT INTO arm_materials_sync_v1 VALUES ('g','yesterday')")
    result = reset(path, apply=True, confirm="RESET",
                   discard_pending=True, today=date(2026, 12, 15))
    backup = Path(result["backup"])
    assert backup.is_file()
    assert result["mode"] == "applied"
    assert result["before"]["outbox_receipts_to_delete"] == 1
    assert result["after"]["version"] == 3
    assert result["after"]["weighings_to_delete"] == 0
    assert result["after"]["outbox_receipts_to_delete"] == 0
    assert result["after"]["unsent_or_unconfirmed_1c_operations"] == 0
    assert result["after"]["legacy_tables"] == []
    assert result["after"]["tables"]["nomenclature"] == 0
    assert result["after"]["tables"]["production_stages"] == 0
    assert settings.read_text(encoding="utf-8") == "keep1Cprinters"
    assert set(LEGACY_TABLES).isdisjoint(tables_of(path))
    assert "arm_materials_sync_v1" not in tables_of(path)
    assert "arm_journal_v1" not in tables_of(path)
    assert "arm_product_marking_v1" in tables_of(path)
    assert "arm_label_context_v1" in tables_of(path)
    assert "arm_part_options_v1" in tables_of(path)
    # The full original database, including pending 1C and old tables,
    # is stored as a separate verified SQLite backup.
    assert audit(sqlite3.connect(backup))["weighings_to_delete"] == 1
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
    # Ordinary restart does not re-seed the demonstration catalog.
    after = JournalStore(path, clock=Clock())
    assert after.list_today(cleanup_enabled=False)["records"] == []
    assert after.list_today(cleanup_enabled=False)["catalog"]["stages"] == []
    assert set(LEGACY_TABLES).isdisjoint(tables_of(path))
    with pytest.raises(ResetError, match="уже имеет новую схему"):
        reset(path, apply=True, confirm="RESET")


def test_reset_without_pending_does_not_need_discard_flag(tmp_path):
    path, _, _ = prepare(tmp_path, weighing=False)
    result = reset(path, apply=True, confirm="RESET", today="2026-12-15")
    assert result["mode"] == "applied"
    assert result["before"]["unsent_or_unconfirmed_1c_operations"] == 0
    assert result["after"]["legacy_tables"] == []
    # Older conservative CLI still works, but has nothing to prune on v3.
    preview = maintain(path)
    assert preview["mode"] == "dry-run"
    cleanup = maintain(path, apply=True)
    assert cleanup["changes"]["clean_schema"].startswith("v3")
    assert set(LEGACY_TABLES).isdisjoint(tables_of(path))


def test_post_reset_real_1c_stage_and_material_refresh_without_legacy_tables(tmp_path):
    path, _, _ = prepare(tmp_path, weighing=False)
    reset(path, apply=True, confirm="RESET", today="2026-12-10")
    c = Clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    cfg = defaults()
    cfg["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
    remote = Remote()
    remote.items = [stage(UID=A, Name="Новый этап", Daily=True, Position=1, Active=True,
                          Materials=[material(UID=RAW_A), material(UID=RAW_B, Name="Грудинка")],
                          Products=[product(UID=PRODUCT_A, Name="Лопатка б/к",
                                            FullName="Лопатка охлаждённая",
                                            GTIN="04601234567894")])]
    stages = StageSynchronizer(tmp_path, clock=c, client_factory=remote,
                               workstation_factory=FakeStation)
    assert stages.refresh(cfg)["ok"]
    materials_remote = MaterialsRemote()
    materials = MaterialsSynchronizer(tmp_path, clock=c,
                                    client_factory=materials_remote,
                                    workstation_factory=FakeStation)
    assert materials.refresh(cfg)["ok"]
    current = JournalStore(path, clock=c)
    listing = current.list_today(cleanup_enabled=False)
    assert [x["id"] for x in listing["catalog"]["stages"]] == [A]
    assert any(x["batchUID"] == LOT_A for x in listing["catalog"]["stock"])
    assert set(LEGACY_TABLES).isdisjoint(tables_of(path))
    outgoing = request(kind="out", stage=A, item=PRODUCT_A, name="Лопатка б/к",
                       party="ignored", locations=[], places=None, parts=[],
                       day="2026-12-10", weight_kg="3.125")
    result = current.create(outgoing, lookup("demo"), None)
    assert result["record"]["gtin"] == "04601234567894"
    assert current.get_record(result["id"])["fullName"] == "Лопатка охлаждённая"
    incoming = request(kind="in", stage=A, item="Партия 001",
                       materialUID=RAW_A, batchUID=LOT_A,
                       party="Партия 001", name="Полутуша говяжья",
                       locations=[], places=2, parts=[], weight_kg="10.0",
                       day="2026-12-10")
    runtime = Runtime()
    runtime.sample["weight_kg"] = "10.0"
    created = current.create(incoming, lookup(), runtime)
    assert created["record"]["party"] == "Партия 001"
    assert current.list_today(cleanup_enabled=False)["pending_operations"] == 2
    assert set(LEGACY_TABLES).isdisjoint(tables_of(path))


def test_reset_refuses_symlink_unknown_or_corrupt_database(tmp_path):
    missing = tmp_path / "absent.sqlite3"
    with pytest.raises(ResetError, match="отсутствует"):
        reset(missing)
    unknown = tmp_path / "not-arm.sqlite3"
    sqlite3.connect(unknown).close()
    with pytest.raises(ResetError, match="рабочая SQLite"):
        reset(unknown, apply=True, confirm="RESET")
    symbolic = tmp_path / "link.sqlite3"
    symbolic.symlink_to(unknown)
    with pytest.raises(ResetError, match="ссылкой"):
        reset(symbolic, apply=True, confirm="RESET")
    assert not (tmp_path / "backups").exists()
