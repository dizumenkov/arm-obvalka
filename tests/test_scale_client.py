import asyncio
from decimal import Decimal
import time
from uuid import uuid4

import pytest

from scales_client import ScaleClient, ScaleError, UnsupportedCombinationError
from scales_client.protocols.massa_1c import HEADER, crc16, weight_request


def config():
    return {'id':'test','manufacturer':'massa_k','source':'serial',
            'serial':{'port':'fake-'+str(uuid4()),'baudrate':57600,'bytesize':8,'parity':'N','stopbits':1,'read_timeout':0.05,'write_timeout':0.05},
            'protocol':{'name':'massa_k_1c','weight_mode':'division','units_verified':True}}


def frame(raw=1235, stable=1):
    data = b'\x10' + raw.to_bytes(4,'little',signed=True) + bytes((2,stable))
    return HEADER + b'\x07\x00' + data + crc16(data).to_bytes(2,'little')


class Port:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.buffer = b''
        self.writes = 0
        self.closed = False
        self.timeout = 0.01

    def reset_input_buffer(self):
        self.buffer = b''

    def write(self, data):
        assert data == weight_request()
        self.writes += 1
        self.buffer = next(self.replies,b'')
        return len(data)

    def read(self, n):
        if not self.buffer:
            time.sleep(self.timeout)
        result,self.buffer = self.buffer[:n],self.buffer[n:]
        return result

    def close(self):
        self.closed = True


def test_fragmented_frame_cache_and_fresh():
    p = Port([b'noise'+frame(),frame(-25)])
    async def main():
        async with ScaleClient(config(),serial_factory=lambda **kw:p) as c:
            a = await c.read(fresh=True)
            assert a.weight_kg == Decimal('12.35') and a.stable is True
            assert a.overload is None and a.sampled_at is None
            assert (await c.read()).weight_kg == a.weight_kg and p.writes == 1
            assert c.get_cached().freshness == 'stale'
            assert (await c.read(fresh=True)).weight_kg == Decimal('-0.25') and p.writes == 2
        assert p.closed
    asyncio.run(main())


@pytest.mark.parametrize('response,code',[(b'', 'timeout'),(frame()[:-1]+b'\xff','invalid_response')])
def test_failed_transaction_invalidates_and_quarantines(response,code):
    cfg=config(); p=Port([frame(),response])
    async def main():
        async with ScaleClient(cfg,serial_factory=lambda **kw:p) as c:
            await c.read()
            with pytest.raises(ScaleError) as e:
                await c.read(fresh=True)
            assert e.value.code == code and c.get_cached() is None and p.closed
        c=ScaleClient(cfg,serial_factory=lambda **kw:pytest.fail('quarantined port opened'))
        with pytest.raises(ScaleError) as e:
            await c.connect()
        assert e.value.code == 'resync_required'
    asyncio.run(main())


def test_port_exclusive_and_release():
    cfg=config()
    async def main():
        a=ScaleClient(cfg,serial_factory=lambda **kw:Port([]))
        b=ScaleClient(cfg,serial_factory=lambda **kw:Port([]))
        async with a:
            with pytest.raises(ScaleError) as e:
                await b.connect()
            assert e.value.code == 'port_busy'
        async with b:
            pass
    asyncio.run(main())


def test_unsupported_and_unverified():
    with pytest.raises(UnsupportedCombinationError) as e:
        ScaleClient.from_dict({'id':'x','manufacturer':'tenso_m','source':'serial'})
    assert e.value.code == 'driver_not_ready'
    cfg=config();cfg['protocol']['units_verified']=False;p=Port([frame()])
    async def main():
        async with ScaleClient(cfg,serial_factory=lambda **kw:p) as c:
            with pytest.raises(ScaleError) as e:
                await c.read()
            assert e.value.code == 'units_unverified' and p.writes == 0
    asyncio.run(main())


def test_cancelled_transaction_does_not_release_port_early():
    cfg=config();p=Port([b''])
    async def main():
        async with ScaleClient(cfg,serial_factory=lambda **kw:p) as c:
            task=asyncio.create_task(c.read(fresh=True))
            while not p.writes:
                await asyncio.sleep(0.001)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert p.closed and c.get_cached() is None
    asyncio.run(main())
