import sqlite3
from arm_maintenance import MaintenanceGate
from app import create_app


def test_normal_requests_do_not_lock_each_other():
    gate = MaintenanceGate()
    assert gate.enter()
    assert gate.enter()
    assert not gate.enter(exclusive=True)
    gate.leave()
    gate.leave()
    assert gate.enter(exclusive=True)
    assert not gate.enter()
    gate.leave(exclusive=True)
    assert gate.enter()
    gate.leave()


def test_local_journal_reads_while_another_connection_has_writer_lock(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    initial = client.get("/api/weighings")
    assert initial.status_code == 200, initial.get_json()
    path = tmp_path / "arm_outbox.sqlite3"
    db = sqlite3.connect(path, timeout=.1, isolation_level=None)
    try:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.execute("BEGIN IMMEDIATE")
        result = client.get("/api/weighings")
        assert result.status_code == 200, result.get_json()
        assert result.get_json()["records"] == initial.get_json()["records"]
    finally:
        db.rollback()
        db.close()
