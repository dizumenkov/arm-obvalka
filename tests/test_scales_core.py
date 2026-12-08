from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from scales_client import ReadingPolicy, ScaleReading
from scales_client.protocols.massa_1c import HEADER, ProtocolError, crc16, parse_weight, weight_request


def frame(raw, division, stable, command=0x10):
    body = bytes([command]) + raw.to_bytes(4, "little", signed=True) + bytes([division, stable])
    return HEADER + b"\x07\x00" + body + crc16(body).to_bytes(2, "little")


def test_manufacturer_examples():
    assert weight_request() == bytes.fromhex("F8 55 CE 01 00 A0 A0 00")
    zero = parse_weight(bytes.fromhex("F8 55 CE 07 00 10 00 00 00 00 01 01 5B 05"))
    assert zero.weight_raw == 0 and zero.stable and zero.division_g == Decimal(1)


@pytest.mark.parametrize("raw,division,expected", [(1235, 2, "12.35"), (-25, 0, "-0.0025"), (1, 4, "1")])
def test_signed_and_scaling(raw, division, expected):
    result = parse_weight(frame(raw, division, 0))
    assert result.stable is False
    assert result.weight_kg("division", units_verified=True) == Decimal(expected)
    assert result.weight_kg("grams", units_verified=True) == Decimal(raw) / 1000
    with pytest.raises(ProtocolError):
        result.weight_kg("grams", units_verified=False)


@pytest.mark.parametrize("bad", [b"", frame(1, 1, 1)[:-1], frame(1, 1, 1)[:-1] + b"\xff", frame(1, 8, 1), frame(1, 1, 2), frame(1, 1, 1, 0x12)])
def test_reject_invalid_frames(bad):
    with pytest.raises(ProtocolError):
        parse_weight(bad)


def test_reading_policy_and_errors():
    now = datetime.now(timezone.utc)
    r = ScaleReading("s1", "massa_k", "serial", Decimal("0"), "indicated", Decimal("1"), True,
                     True, True, None, now, now, None, False, "current", raw={"items": [1]})
    assert not r.is_usable(ReadingPolicy(), observation_age=0)
    p = ReadingPolicy(units_verified=True, allow_unknown_overload=True)
    assert r.is_usable(p, observation_age=0)
    assert not r.is_usable(p, observation_age=-1)
    assert not r.is_usable(p, observation_age=3)
    assert not r.is_usable(replace(p, require_sample_time=True), observation_age=0)
    assert replace(r, online=False).weight_kg is None
    overloaded = replace(r, overload=True)
    assert overloaded.weight_kg is None and overloaded.overload is True
    assert r.raw["items"] == (1,)
    with pytest.raises(TypeError):
        r.raw["items"] = ()
