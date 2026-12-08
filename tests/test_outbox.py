from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from arm_outbox import Outbox, QueueConflict


def append(box, *, op=None, entity=None, destination="base-A", action="create", payload=None):
    return box.enqueue(operation_id=op or uuid4(), entity_id=entity or uuid4(),
                       destination=destination, action=action,
                       payload={"weight_kg": "132.400"} if payload is None else payload)


def test_persistence_and_exact_replay(tmp_path):
    path = tmp_path / "cache.sqlite3"
    box = Outbox(path)
    row = append(box)
    new_box = Outbox(path)
    same = append(new_box, op=row["operation_id"], entity=row["entity_id"])
    assert same == row
    with pytest.raises(QueueConflict):
        append(new_box, op=row["operation_id"], entity=row["entity_id"], payload={"weight_kg": "4"})
    assert new_box.counts("base-A")["pending"] == 1


def test_uncertain_blocks_delete_and_other_destination_isolated(tmp_path):
    path = tmp_path / "cache.sqlite3"
    box = Outbox(path)
    first = append(box)
    second = append(box, entity=first["entity_id"], action="delete", payload={})
    other = append(box, destination="base-B")
    attempt = box.begin_attempt("base-A")
    assert attempt["operation_id"] == first["operation_id"]
    after_crash = Outbox(path)
    assert after_crash.head("base-A")["state"] == "uncertain"
    assert after_crash.begin_attempt("base-A") is None
    assert after_crash.begin_attempt("base-B")["operation_id"] == other["operation_id"]
    with pytest.raises(QueueConflict):
        after_crash.resolve(first["operation_id"], uuid4(), outcome="synced")
    after_crash.resolve(first["operation_id"], attempt["attempt_token"], outcome="synced")
    delete = after_crash.begin_attempt("base-A")
    assert delete["operation_id"] == second["operation_id"]
    after_crash.resolve(delete["operation_id"], delete["attempt_token"], outcome="conflict", error_code="rejected")
    assert after_crash.begin_attempt("base-A") is None
    assert after_crash.counts("base-A") == {"pending": 0, "uncertain": 0, "synced": 1, "conflict": 1}


def test_concurrent_claim_and_safe_retry(tmp_path):
    box = Outbox(tmp_path / "cache.sqlite3")
    row = append(box)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: box.begin_attempt("base-A"), range(8)))
    claims = [r for r in results if r is not None]
    assert len(claims) == 1
    claim = claims[0]
    box.resolve(row["operation_id"], claim["attempt_token"], outcome="pending")
    again = box.begin_attempt("base-A")
    assert again["attempts"] == 2
    assert again["attempt_token"] != claim["attempt_token"]
    with pytest.raises(QueueConflict):
        box.resolve(row["operation_id"], claim["attempt_token"], outcome="synced")
