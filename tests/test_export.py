from arm_settings import defaults, validate_one_c
from arm_export import ExportWorker
from types import SimpleNamespace
import pytest


def test_export_defaults():
    c = defaults()["one_c"]
    assert c["export_enabled"] is False
    assert c["apply_retry_seconds"] == c["status_retry_seconds"] == 30
    assert validate_one_c(c) == c


def test_disabled_export_does_not_open_database():
    def forbidden(*args):
        pytest.fail("disabled export must not access journal or network")
    worker = ExportWorker(SimpleNamespace(load=defaults), forbidden, None,
                          client_factory=forbidden)
    worker.tick()


def test_export_intervals():
    c = defaults()["one_c"]
    c.update(export_enabled=True, apply_retry_seconds=12, status_retry_seconds=45)
    assert validate_one_c(c)["apply_retry_seconds"] == 12
    assert validate_one_c(c)["status_retry_seconds"] == 45
    c["status_retry_seconds"] = 0
    with pytest.raises(ValueError):
        validate_one_c(c)


def test_worker_sends_and_stops_after_receipt(tmp_path):
    import json
    from uuid import uuid4
    from arm_outbox import Outbox
    from arm_export import table
    from arm_identity import WorkstationIdentity
    from arm_one_c import OneCResponse
    q = Outbox(tmp_path / "db.sqlite")
    station = WorkstationIdentity(tmp_path).get()
    database, entity, batch = [str(uuid4()) for _ in range(3)]
    config = defaults()
    config["one_c"].update(export_enabled=True, base_url="http://localhost/hs/arm")
    c = config["one_c"]
    wire = dict(DatabaseUID=database, WorkstationUID=station, OperationUID=entity,
                EntityUID=entity, Action="create", Payload={})
    q.enqueue(operation_id=entity, destination="local:unbound", entity_id=entity,
              action="create", payload={})
    with q._transaction() as db:
        table(db)
        db.execute("CREATE TABLE arm_stage_identity_v1(singleton INTEGER, base_url TEXT, database_id TEXT, workstation_id TEXT)")
        db.execute("INSERT INTO arm_stage_identity_v1 VALUES(1,?,?,?)", (c["base_url"],database,station))
        db.execute("CREATE TABLE weighings(id TEXT, kind TEXT, batch_id TEXT)")
        db.execute("INSERT INTO weighings VALUES(?,?,?)", (entity,"in",batch))
        db.execute("CREATE TABLE arm_batch_stock_v1(batch_id TEXT, weight_nkg INTEGER, fetched_at TEXT)")
        db.execute("INSERT INTO arm_batch_stock_v1 VALUES(?,?,?)", (batch,500000000000,"old"))
        db.execute("INSERT INTO arm_export_v1(operation_id,base_url,wire,user_code) VALUES(?,?,?,?)",
                   (entity,c["base_url"],json.dumps(wire),""))
    calls = []
    class Client:
        def call(self, kind, data, **kwargs):
            calls.append(kind)
            result = dict(DatabaseUID=database) if kind == "GetIdentity" else dict(
                wire, OperationStatus="applied", AppliedAt="2026-12-16T08:00:00+05:00",
                Batch=dict(UID=batch,Weight="10"))
            return OneCResponse(200,"application/json","json",entity,dict(Result="OK",Data=result))
    worker = ExportWorker(SimpleNamespace(load=lambda:config,directory=tmp_path),
                          lambda _:SimpleNamespace(outbox=q),None,client_factory=lambda _:Client())
    worker.tick()
    worker.tick()
    assert calls == ["GetIdentity","ApplyOperation"]
    assert q.counts("local:unbound")["synced"] == 1
    with q._transaction() as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1").fetchone()[0] == 10000000000


def test_wait_does_not_block_new_operations_and_not_found_requeues(tmp_path):
    import json
    from uuid import uuid4
    from arm_outbox import Outbox
    from arm_export import table
    from arm_identity import WorkstationIdentity
    from arm_one_c import OneCResponse
    q = Outbox(tmp_path / "db.sqlite")
    station = WorkstationIdentity(tmp_path).get()
    database, first, second = [str(uuid4()) for _ in range(3)]
    config = defaults()
    c = config["one_c"]
    c.update(export_enabled=True, base_url="http://localhost/hs/arm")
    for entity in (first, second):
        q.enqueue(operation_id=entity, destination="local:unbound",
                  entity_id=entity, action="create", payload={})
    with q._transaction() as db:
        table(db)
        db.execute("CREATE TABLE arm_stage_identity_v1(singleton INTEGER, base_url TEXT, database_id TEXT, workstation_id TEXT)")
        db.execute("INSERT INTO arm_stage_identity_v1 VALUES(1,?,?,?)", (c["base_url"],database,station))
        for entity in (first, second):
            wire = dict(DatabaseUID=database, WorkstationUID=station, OperationUID=entity,
                        EntityUID=entity, Action="create", Payload={})
            db.execute("INSERT INTO arm_export_v1(operation_id,base_url,wire,user_code) VALUES(?,?,?,?)",
                       (entity,c["base_url"],json.dumps(wire),""))
    calls = []
    class Client:
        def call(self, kind, data, **kwargs):
            if kind == "GetIdentity":
                body = dict(Result="OK", Data=dict(DatabaseUID=database))
            else:
                calls.append((kind,data["OperationUID"]))
                body = dict(Result="WAIT", Data={}) if kind == "ApplyOperation" else dict(
                    Result="OK", Data=dict(OperationStatus="not_found"))
            return OneCResponse(200,"application/json","json",first,body)
    worker = ExportWorker(SimpleNamespace(load=lambda:config,directory=tmp_path),
                          lambda _:SimpleNamespace(outbox=q),None,client_factory=lambda _:Client())
    worker.tick()
    worker.tick()
    assert calls == [("ApplyOperation",first),("ApplyOperation",second)]
    worker.tick("GetOperationStatus")
    assert calls[-1] == ("GetOperationStatus",first)
    worker.tick()
    assert calls[-1] == ("ApplyOperation",first)
    with q._transaction() as db:
        assert db.execute("SELECT next_type FROM arm_export_v1 WHERE operation_id=?", (first,)).fetchone()[0] == "GetOperationStatus"


@pytest.mark.parametrize("action", ["create", "delete"])
@pytest.mark.parametrize("use_delete", [False, True])
def test_explicit_error_stops_and_manual_retry_preserves_uid(tmp_path, action, use_delete):
    from arm_journal import JournalStore, reject_operation
    from arm_export import table
    from uuid import uuid4
    import json
    j = JournalStore(tmp_path / "journal.sqlite")
    q = j.outbox
    entity, operation, token = [str(uuid4()) for _ in range(3)]
    wire = dict(OperationUID=operation, EntityUID=entity, Action=action)
    # Use a minimal isolated weighing schema to exercise the state transition.
    with q._transaction() as db:
        db.execute("PRAGMA defer_foreign_keys=ON")
        db.execute("DROP TABLE arm_weighing_error_v1")
        db.execute("ALTER TABLE weighings RENAME TO test_original_weighings")
        db.execute("CREATE TABLE weighings(id TEXT PRIMARY KEY,name_snapshot TEXT,party_snapshot TEXT,kind TEXT,weight_nkg INTEGER,deleted INTEGER DEFAULT 0)")
        db.execute("INSERT INTO weighings(id,name_snapshot,party_snapshot,kind,weight_nkg) VALUES(?,?,?,?,?)",(entity,"Meat","Batch","in",1000000000))
        j._append(db,operation,entity,action,{}, "2026-12-17T00:00:00Z")
        db.execute("UPDATE arm_outbox_v1 SET state='uncertain',attempt_token=? WHERE operation_id=?",(token,operation))
        table(db)
        db.execute("INSERT INTO arm_export_v1(operation_id,base_url,wire,user_code) VALUES(?,?,?,?)",(operation,"http://localhost/hs/arm",json.dumps(wire),""))
    assert reject_operation(q,wire,token,"Rejected")
    assert not reject_operation(q,wire,token,"Late")
    with q._transaction() as db:
        assert db.execute("SELECT state,error_code FROM arm_outbox_v1 WHERE operation_id=?",(operation,)).fetchone()[:] == ("conflict","apply_error")
    if use_delete:
        result = j.delete(entity)
        assert result["discarded"] == (action == "create")
    else:
        assert j.retry_error(entity)["operation_id"] == operation
    with q._transaction() as db:
        assert db.execute("SELECT state,action FROM arm_outbox_v1 WHERE operation_id=?",(operation,)).fetchone()[:] == (("conflict" if use_delete and action == "create" else "pending"),action)
        if use_delete and action == "create":
            assert db.execute("SELECT deleted FROM weighings WHERE id=?",(entity,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM arm_weighing_error_v1").fetchone()[0] == 0
