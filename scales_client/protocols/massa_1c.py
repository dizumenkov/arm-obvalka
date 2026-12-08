"""Read-only Massa-K 1C protocol, manual Mk.5.031.045 (2022), sections 3.4 and 4.1."""
from dataclasses import dataclass
from decimal import Decimal


HEADER = bytes.fromhex("F8 55 CE")
DIVISION_G = tuple(Decimal(x) for x in ("0.1", "1", "10", "100", "1000"))


class ProtocolError(ValueError):
    pass


def crc16(data: bytes) -> int:
    # The manufacturer's recurrence is not CRC-CCITT-FALSE.
    crc = 0
    for byte in data:
        high = crc & 0xFF00
        for _ in range(8):
            high = ((high << 1) ^ (0x1021 if high & 0x8000 else 0)) & 0xFFFF
        crc = high ^ ((crc << 8) & 0xFFFF) ^ byte
    return crc


def weight_request() -> bytes:
    body = b"\xa0"
    return HEADER + b"\x01\x00" + body + crc16(body).to_bytes(2, "little")


@dataclass(frozen=True)
class WeightFrame:
    weight_raw: int
    division_g: Decimal
    stable: bool
    division_code: int

    def weight_kg(self, mode: str, *, units_verified: bool) -> Decimal:
        if units_verified is not True:
            raise ProtocolError("weight scale not verified for this installation")
        if mode not in ("grams", "division"):
            raise ProtocolError("unknown weight mode")
        return Decimal(self.weight_raw) * (self.division_g if mode == "division" else 1) / 1000


def parse_weight(frame: bytes) -> WeightFrame:
    if len(frame) != 14 or not frame.startswith(HEADER) or frame[3:5] != b"\x07\x00":
        raise ProtocolError("invalid frame length or header")
    body = frame[5:-2]
    if crc16(body) != int.from_bytes(frame[-2:], "little"):
        raise ProtocolError("CRC mismatch")
    if body[0] != 0x10 or body[5] not in range(len(DIVISION_G)) or body[6] not in (0, 1):
        raise ProtocolError("invalid weight response fields")
    return WeightFrame(int.from_bytes(body[1:5], "little", signed=True), DIVISION_G[body[5]], bool(body[6]), body[5])
