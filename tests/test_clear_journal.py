from pathlib import Path
import sqlite3

import pytest

from arm_clear_journal import ClearJournalError, clear_journal
from arm_journal import JournalStore
from arm_reset_start_fresh import reset
from test_journal import Clock, Runtime, lookup, request


def prepare(path):
    store = JournalStore(path, clock=Clock())
    record = store.create(request(), lookup(), Runtime())["record"]
    return store, record


def test_dry_run_does_not_change_database_or_create_backup(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)
    before = path.read_bytes()

    result = clear_journal(path)

    assert result["mode"] == "dry-run"
    assert result["rows_to_clear"]["weighings"] == 1
    assert result["rows_to_clear"]["arm_outbox_v1"] == 1
    assert path.read_bytes() == before
    assert not (tmp_path / "backups").exists()
    assert store.get_record(record["id"])["id"] == record["id"]


def test_pending_operations_require_explicit_discard_and_confirmation(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)
    before = path.read_bytes()

    with pytest.raises(ClearJournalError, match="CLEAR-JOURNAL"):
        clear_journal(path, apply=True)
    with pytest.raises(ClearJournalError, match="--discard-pending"):
        clear_journal(path, apply=True, confirm="CLEAR-JOURNAL")

    assert path.read_bytes() == before
    assert store.get_record(record["id"])["id"] == record["id"]
    assert not (tmp_path / "backups").exists()


def test_clear_removes_history_and_outbox_but_preserves_catalog_and_stock(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)

    result = clear_journal(path, apply=True, confirm="CLEAR-JOURNAL",
                           discard_pending=True)

    backup = Path(result["backup"])
    assert result["mode"] == "applied"
    assert backup.is_file()
    assert result["after"]["tables"]["weighings"] == 0
    assert result["after"]["tables"]["arm_outbox_v1"] == 0
    assert result["after"]["unconfirmed_operations"] == 0
    for table, count in result["before"]["tables"].items():
        if table not in {
            "weighings", "arm_outbox_v1", "arm_journal_v1", "weighing_parts",
            "weighing_locations", "arm_weighing_part_uid_v1",
            "arm_product_marking_v1", "arm_label_context_v1", "arm_weighing_error_v1", "arm_export_v1",
        }:
            assert result["after"]["tables"][table] == count
    with store.outbox._transaction() as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM arm_outbox_v1").fetchone()[0] == 0
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM arm_outbox_v1").fetchone()[0] == 1
    assert store.get_record(record["id"]) is None


def test_clear_accepts_fully_confirmed_operations_without_discard_flag(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    store, _record = prepare(path)
    with store.outbox._transaction() as db:
        db.execute("""UPDATE arm_outbox_v1 SET state='synced',
            synced_at='2026-12-15T10:00:00+00:00'""")

    result = clear_journal(path, apply=True, confirm="CLEAR-JOURNAL")

    assert result["mode"] == "applied"
    assert result["before"]["unconfirmed_operations"] == 0
    assert result["after"]["tables"]["weighings"] == 0


def test_clear_supports_clean_v3_database(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    JournalStore(path, clock=Clock())
    reset(path, apply=True, confirm="RESET", today="2026-12-15")

    result = clear_journal(path, apply=True, confirm="CLEAR-JOURNAL")

    assert result["before"]["version"] == 3
    assert result["after"]["version"] == 3
    assert result["after"]["tables"]["weighings"] == 0
    assert result["after"]["tables"]["arm_outbox_v1"] == 0


def test_clear_rejects_unknown_database_and_symlink(tmp_path):
    unknown = tmp_path / "unknown.sqlite3"
    sqlite3.connect(unknown).close()
    with pytest.raises(ClearJournalError, match="рабочая SQLite"):
        clear_journal(unknown)

    link = tmp_path / "link.sqlite3"
    link.symlink_to(unknown)
    with pytest.raises(ClearJournalError, match="символической"):
        clear_journal(link)


def test_full_clear_preserves_settings_and_archives_label_snapshots(tmp_path):
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)
    settings = tmp_path / "settings.json"
    settings.write_text('{"label_printing":{"template":"keep"}}', encoding="utf-8")
    identity = tmp_path / "workstation.json"
    identity.write_text('{"workstation_id":"keep"}', encoding="utf-8")
    with store.outbox._transaction() as db:
        db.execute("INSERT OR REPLACE INTO arm_label_context_v1 VALUES(?,?,?)",
                   (record["id"], "stage", "label name"))
    preview = clear_journal(path, full=True)
    assert preview["rows_to_clear"]["nomenclature"] > 0
    with pytest.raises(ClearJournalError, match="CLEAR-ALL"):
        clear_journal(path, full=True, apply=True, confirm="CLEAR-JOURNAL")
    result = clear_journal(path, full=True, apply=True, confirm="CLEAR-ALL",
                           discard_pending=True)
    assert not any(result["after"]["tables"].values())
    assert settings.read_text(encoding="utf-8") == '{"label_printing":{"template":"keep"}}'
    assert identity.read_text(encoding="utf-8") == '{"workstation_id":"keep"}'
    with sqlite3.connect(result["backup"]) as db:
        assert db.execute("SELECT full_name FROM arm_label_context_v1").fetchone()[0] == "label name"
    JournalStore(path, clock=Clock())
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM nomenclature").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("full", [False, True])
def test_clear_export_queue_before_outbox(tmp_path, full):
    from arm_export import table
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)
    with store.outbox._transaction() as db:
        table(db)
        db.execute("""INSERT INTO arm_export_v1(operation_id,base_url,wire,user_code)
            VALUES(?,?,?,?)""", (record["id"], "http://example.invalid", "{}", "test"))
    preview = clear_journal(path, full=full)
    assert preview["rows_to_clear"]["arm_export_v1"] == 1
    result = clear_journal(path, full=full, apply=True,
                           confirm="CLEAR-ALL" if full else "CLEAR-JOURNAL",
                           discard_pending=True)
    assert result["after"]["tables"]["arm_export_v1"] == 0
    assert result["after"]["tables"]["arm_outbox_v1"] == 0
    with sqlite3.connect(result["backup"]) as db:
        assert db.execute("SELECT COUNT(*) FROM arm_export_v1").fetchone()[0] == 1
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("full", [False, True])
def test_clear_weighing_errors_before_parent_tables(tmp_path, full):
    from arm_journal import error_table
    path = tmp_path / "arm_outbox.sqlite3"
    store, record = prepare(path)
    with store.outbox._transaction() as db:
        error_table(db)
        db.execute("INSERT INTO arm_weighing_error_v1 VALUES(?,?,?,?,?)",
                   (record["id"], record["id"], "1C error", "event",
                    "2026-12-15T10:00:00+00:00"))
    preview = clear_journal(path, full=full)
    assert preview["rows_to_clear"]["arm_weighing_error_v1"] == 1
    result = clear_journal(path, full=full, apply=True,
                           confirm="CLEAR-ALL" if full else "CLEAR-JOURNAL",
                           discard_pending=True)
    for name in ("arm_weighing_error_v1", "arm_outbox_v1", "weighings"):
        assert result["after"]["tables"][name] == 0
    with sqlite3.connect(result["backup"]) as db:
        assert db.execute("SELECT description FROM arm_weighing_error_v1").fetchone()[0] == "1C error"
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
