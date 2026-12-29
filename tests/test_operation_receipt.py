import json
import sqlite3
from uuid import uuid4
import pytest
from arm_outbox import Outbox
from arm_one_c import decode_response
from arm_operation_receipt import accept_receipt, next_request
from arm_stock_guard import stock_dirty


@pytest.mark.parametrize("batch,expected,refresh", [
    ("valid", 374660000000, False),
    ("invalid", 500000000000, True),
    ("missing", 500000000000, True),
])
def test_receipt(tmp_path, batch, expected, refresh):
    q = Outbox(tmp_path / "db.sqlite")
    uid, entity, database, station = [str(uuid4()) for _ in range(4)]
    with q._transaction() as db:
        db.execute("CREATE TABLE weighings(id TEXT, kind TEXT, batch_id TEXT)")
        db.execute("INSERT INTO weighings VALUES(?,?,?)", (entity, "in", uid))
        db.execute("CREATE TABLE arm_batch_stock_v1(batch_id TEXT, weight_nkg INTEGER, fetched_at TEXT)")
        db.execute("INSERT INTO arm_batch_stock_v1 VALUES(?,?,?)", (uid, 500000000000, "old"))
    q.enqueue(operation_id=entity, destination=database, entity_id=entity,
              action="create", payload={})
    attempt = q.begin_attempt(database)
    original = dict(DatabaseUID=database, WorkstationUID=station,
                    OperationUID=entity, EntityUID=entity, Action="create")
    data = dict(original, OperationStatus="applied", AppliedAt="2026-12-16T08:00:00+05:00")
    if batch == "valid":
        data["Batch"] = dict(UID=uid, Weight="374.660")
    elif batch == "invalid":
        data["Batch"] = dict(uid=uid, Weight="374.660")
    response = decode_response(200, "application/json", json.dumps(
        dict(Result="OK", Request_ID=entity, Data=data, Description="")).encode(),
        entity, type_="ApplyOperation")
    calls = []
    assert accept_receipt(q, response, original, attempt["attempt_token"], lambda: calls.append(1))
    assert q.counts(database)["synced"] == 1
    with sqlite3.connect(q.path) as db:
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1").fetchone()[0] == expected
        assert stock_dirty(db, uid) is refresh
    assert bool(calls) == refresh


@pytest.mark.parametrize("result,expected", [("ERROR","ApplyOperation"),("OTHER","ApplyOperation"),
                                           ("WAIT","GetOperationStatus"),("OK","GetOperationStatus")])
def test_retry(result, expected):
    r = decode_response(200, "application/json", json.dumps(
        dict(Result=result, Request_ID="r", Data={}, Description="")).encode(),
        "r", type_="GetOperationStatus")
    assert next_request(r) == expected
    assert next_request(r, changed=True) == "ApplyOperation"
    assert next_request() == "GetOperationStatus"
