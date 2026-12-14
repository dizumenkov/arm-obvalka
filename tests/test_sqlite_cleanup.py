"""Safety contract for offline SQL cleanup: never remove weighing/1C receipts."""
from pathlib import Path
import sqlite3

import pytest

from arm_journal import JournalStore
from arm_sqlite_cleanup import CleanupError, maintain
from arm_stages import StageSynchronizer
from test_journal import Clock, Runtime, lookup, request


def fixture(tmp_path, *, live=False, with_weighing=False):
    path = tmp_path / "arm_outbox.sqlite3"
    store = JournalStore(path, clock=Clock())
    record = None
    if with_weighing:
        record = store.create(request(), lookup(), Runtime())["record"]
    with store.outbox._transaction() as db:
        db.execute("""CREATE TABLE arm_materials_sync_v1(
            stage_id TEXT PRIMARY KEY NOT NULL,production_day TEXT NOT NULL,last_success TEXT NOT NULL)""")
        db.execute("INSERT INTO arm_materials_sync_v1 VALUES('g','2026-12-08','2026-12-08')")
        if live:
            StageSynchronizer._tables(db)
            db.execute("UPDATE production_stages SET active=0 WHERE id IN ('g','p','m','t','l','f')")
            db.execute("INSERT INTO production_stages VALUES('real-stage','С этапа 1С',1,1,1)")
            db.execute("""INSERT INTO arm_stage_sync_v1
                (production_day,source_day,last_success) VALUES('2026-12-08','2026-12-08',
                    '2026-12-08T10:00:00+00:00')""")
    return path, store, record


def test_dry_run_does_not_change_any_data(tmp_path):
    path, store, record = fixture(tmp_path, live=True, with_weighing=True)
    before = path.read_bytes()
    result = maintain(path)
    assert result["mode"] == "dry-run"
    assert result["database"]["live_1c_confirmed"] is True
    assert "arm_materials_sync_v1" in result["database"]["obsolete_tables"]
    # A read-only audit must not write or create backup files.
    assert before == path.read_bytes()
    assert not (tmp_path / "backups").exists()
    assert store.get_record(record["id"])["id"] == record["id"]


def test_cleanup_removes_unused_table_and_demo_without_harming_history(tmp_path):
    path, store, record = fixture(tmp_path, live=True, with_weighing=True)
    before = store.outbox.counts("one_c")
    result = maintain(path, apply=True)
    assert result["mode"] == "applied"
    backup = Path(result["backup"])
    assert backup.is_file() and backup.stat().st_size > 0
    assert result["changes"]["obsolete_materials_sync_rows"] == 1
    assert result["changes"]["obsolete_tables_removed"] == 1
    assert result["changes"]["demo_stages_removed"] == 5
    with store.outbox._transaction() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "arm_materials_sync_v1" not in tables
        assert db.execute("SELECT id FROM production_stages WHERE id='g'").fetchone()
        assert db.execute("SELECT id FROM production_stages WHERE id='real-stage'").fetchone()
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert store.get_record(record["id"])["id"] == record["id"]
    assert store.outbox.counts("one_c") == before
    assert maintain(backup)["database"]["obsolete_tables"] == ["arm_materials_sync_v1"]


def test_demo_is_kept_until_successful_1c_snapshot(tmp_path):
    path, store, record = fixture(tmp_path, live=False)
    result = maintain(path, apply=True)
    assert result["changes"]["demo_catalog"].startswith("untouched")
    with store.outbox._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM production_stages").fetchone()[0] == 6
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 0


def test_idempotent_cleanup_and_nonexistent_file(tmp_path):
    with pytest.raises(CleanupError, match="не существует"):
        maintain(tmp_path / "absent.db", apply=True)
    path, store, _ = fixture(tmp_path, live=True)
    first = maintain(path, apply=True)
    second = maintain(path, apply=True)
    assert first["changes"]["obsolete_tables_removed"] == 1
    assert second["changes"].get("obsolete_tables_removed", 0) == 0
    assert second["changes"]["demo_stages_removed"] == 0
    with store.outbox._transaction() as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_refuse_incompatible_schema_and_symlink(tmp_path):
    path = tmp_path / "alien.sqlite3"
    sqlite3.connect(path).close()
    with pytest.raises(CleanupError, match="обязательная таблица"):
        maintain(path, apply=True)
    other = tmp_path / "link.sqlite3"
    other.symlink_to(path)
    with pytest.raises(CleanupError, match="символической"):
        maintain(other)
