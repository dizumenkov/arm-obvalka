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
