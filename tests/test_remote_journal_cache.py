import json
import logging
import time

from arm_remote_journal import RemoteJournalCache


class ActiveWorker:
    def is_alive(self):
        return True


def cache():
    def unexpected_load():
        raise AssertionError("Remote request must not read storage")
    result = RemoteJournalCache(unexpected_load, json.dumps, logging.getLogger(__name__))
    result.worker = ActiveWorker()
    return result


def test_remote_get_reuses_serialized_snapshot():
    c = cache()
    c.publish({"records": [{"id": "first"}]}, time.monotonic())
    payload, stale, error = c.get()
    assert not stale and error is None
    assert json.loads(payload)["records"] == [{"id": "first"}]
    assert c.get()[0] is payload


def test_remote_get_preserves_stale_data():
    c = cache()
    c.publish({"records": [1]}, time.monotonic())
    c.updated -= c.STALE_AFTER + 1
    payload, stale, error = c.get()
    assert stale
    assert json.loads(payload)["records"] == [1]


def test_older_background_result_does_not_replace_newer_snapshot():
    c = cache()
    now = time.monotonic()
    c.publish({"records": [2]}, now)
    c.publish({"records": [1]}, now - 1)
    assert json.loads(c.get()[0])["records"] == [2]


def test_initial_remote_request_does_not_wait_for_storage():
    c = cache()
    assert c.get() == (None, False, None)
