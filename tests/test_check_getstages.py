"""Unit tests for the standalone GetStages diagnostic; no live 1C required."""
from types import SimpleNamespace

import pytest

import check_getstages


DB = "88cbf629-5727-513c-bd1f-209ff4500a9c"
STATION = "1c2c50a3-ea0a-404f-b32d-8d5b617545bf"


def _mock_services(monkeypatch, *, stages_data=None):
    calls = []

    monkeypatch.setattr(
        check_getstages, "SettingsStore",
        lambda directory: SimpleNamespace(
            load=lambda: {"one_c": {"user_code": "", "base_url": "https://test.invalid/hs/arm"}}
        ),
    )
    monkeypatch.setattr(
        check_getstages, "WorkstationIdentity",
        lambda directory: SimpleNamespace(get=lambda: STATION),
    )

    class FakeClient:
        def __init__(self, config):
            assert config["base_url"] == "https://test.invalid/hs/arm"

        def call(self, type_, data, **kwargs):
            calls.append((type_, data, kwargs))
            if type_ == "GetIdentity":
                payload = {
                    "DatabaseUID": DB,
                    "Timezone": "Etc/UTC",
                    "ProductionDayStart": "06:00:00",
                }
            elif type_ == "GetStages":
                payload = {"items": []} if stages_data is None else stages_data
            else:
                raise AssertionError(type_)

            return SimpleNamespace(
                status=200, media_type="application/json", kind="json",
                transport_ok=True, result="OK", body={"Data": payload},
            )

    monkeypatch.setattr(check_getstages, "OneCClient", FakeClient)
    return calls


def test_check_getstages_prints_pascalcase_request_and_validates_response(monkeypatch, capsys):
    calls = _mock_services(monkeypatch)

    assert check_getstages.main(["--date", "2026-12-10"]) == 0

    assert len(calls) == 2
    assert calls[0][0] == "GetIdentity"
    assert calls[0][1] == {"WorkstationUID": STATION}
    assert calls[1][0] == "GetStages"
    assert calls[1][1] == {
        "DatabaseUID": DB, "WorkstationUID": STATION, "Date": "2026-12-10",
    }
    assert calls[1][2]["user"] == ""
    assert calls[1][2]["request_id"]
    output = capsys.readouterr()
    assert '"Type": "GetStages"' in output.out
    assert '"DatabaseUID": "' + DB + '"' in output.out
    assert '"WorkstationUID": "' + STATION + '"' in output.out
    assert '"Date": "2026-12-10"' in output.out
    assert "GetStages: OK" in output.out
    assert "Data.items=[]" in output.out


def test_check_getstages_rejects_incorrect_response(monkeypatch, capsys):
    _mock_services(monkeypatch, stages_data={"Items": []})

    assert check_getstages.main(["--date", "2026-12-10"]) == 1

    error_output = capsys.readouterr().err
    assert "invalid_stages" in error_output


@pytest.mark.parametrize("invalid", ["20261210", "2026-13-10", "2026-02-30"])
def test_check_getstages_date_argument_requires_valid_iso(monkeypatch, invalid):
    with pytest.raises(SystemExit) as exc:
        check_getstages.main(["--date", invalid])
    assert exc.value.code == 2
