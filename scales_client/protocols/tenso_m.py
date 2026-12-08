"""Tenso-M standard C2, one platform, manufacturer PDF pp. 1, 2, 7."""
from dataclasses import dataclass
from decimal import Decimal

from .massa_1c import ProtocolError


def crc8(data):
    crc = 0
    for byte in data:
        for bit in range(7, -1, -1):
            crc = ((crc << 1) ^ (0x69 if crc & 0x80 else 0) ^ ((byte >> bit) & 1)) & 255
    return crc


def encode(body, crc=True):
    if crc:
        body += bytes([crc8(body + b'\x00')])
    return b'\xff' + body.replace(b'\xff', b'\xff\xfe') + b'\xff\xff'


def request_weight(address, crc=True):
    if type(address) is not int or not 1 <= address <= 127:
        raise ProtocolError('TV003 address must be 1..127')
    return encode(bytes([address, 0xc2]), crc)


class FrameDecoder:
    """Incremental FF / FF FE / FF FF framing, bounded by standard."""
    def __init__(self):
        self.started = False
        self.body = bytearray()
        self.escape = False

    def feed(self, byte):
        if not self.started:
            if byte == 255:
                self.started = True
            return None
        if self.escape:
            self.escape = False
            if byte == 255:
                if not self.body:
                    return None
                result = bytes(self.body)
                self.body.clear()
                return result
            if byte != 254 or not self.body:
                raise ProtocolError('bad delimiter/escape')
            self.body.append(255)
        elif byte == 255:
            if self.body:
                self.escape = True
        elif byte == 254 and not self.body:
            return None
        else:
            self.body.append(byte)
        if len(self.body) > 255:
            raise ProtocolError('frame too long')
        return None


@dataclass(frozen=True)
class WeightFrame:
    weight_kg: Decimal
    stable: bool
    overload: bool
    flags: int


def parse_weight(body, address, crc=True):
    if crc:
        if not body or crc8(body) != 0:
            raise ProtocolError('CRC8 mismatch')
        body = body[:-1]
    if len(body) != 6 or body[0] != address or body[1] != 0xc2:
        raise ProtocolError('wrong length/address/command')
    raw = 0
    for b in reversed(body[2:5]):
        hi, lo = b >> 4, b & 15
        if hi > 9 or lo > 9:
            raise ProtocolError('invalid BCD')
        raw = raw * 100 + hi * 10 + lo
    flags = body[5]
    weight = Decimal(-raw if flags & 128 else raw).scaleb(-(flags & 7))
    return WeightFrame(weight, bool(flags & 16), bool(flags & 8), flags)
