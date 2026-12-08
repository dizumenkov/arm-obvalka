import asyncio
from decimal import Decimal
from uuid import uuid4
import subprocess

import pytest

from scales_client import ScaleClient, ScaleError
from scales_client.protocols import tenso_m as t
from scales_client.protocols.massa_1c import ProtocolError
from scales_client.controller5 import ControllerClient
from scales_client.controller_worker import read_controller
from test_scale_client import Port, config


def decode(packet):
    d=t.FrameDecoder()
    frames=[r for b in packet if (r:=d.feed(b)) is not None]
    assert len(frames)==1
    return frames[0]


def test_tenso_documented_example_and_escaping():
    body=bytes.fromhex('01 C2 05 00 00 91')
    parsed=t.parse_weight(decode(b'noise'+t.encode(body)),1)
    assert parsed.weight_kg==Decimal('-0.5') and parsed.stable and not parsed.overload
    assert decode(t.encode(b'\x01\xff\xfe'))[:-1]==b'\x01\xff\xfe'
    assert t.crc8(decode(t.request_weight(1)))==0
    assert t.parse_weight(decode(t.encode(body,False)),1,False).weight_kg==Decimal('-0.5')


@pytest.mark.parametrize('body,address',[(b'\x02\xc2\x01\0\0\x10',1),(b'\x01\xc3\x01\0\0\x10',1),(b'\x01\xc2\xfa\0\0\x10',1),(b'\x01\xc2\x01',1)])
def test_reject_tenso(body,address):
    with pytest.raises(ProtocolError):t.parse_weight(decode(t.encode(body)),address)


def test_tenso_crc_and_overload():
    b=decode(t.encode(bytes.fromhex('01 C2 23 01 00 1A')))
    assert t.parse_weight(b,1).overload
    with pytest.raises(ProtocolError): t.parse_weight(b[:-1]+bytes([b[-1]^1]),1)


def test_serial_tenso_weight_not_scaled_and_overload():
    cfg=config();cfg.update(manufacturer='tenso_m',protocol={'name':'tenso_m','model':'tv003_05n','address':1,'crc':True,'expected_channel':1,'division_g':'100','units_verified':True})
    class TPort(Port):
        def write(self,data):
            assert data==t.request_weight(1)
            self.writes+=1;self.buffer=next(self.replies,b'');return len(data)
    p=TPort([b'noise'+t.encode(bytes.fromhex('01 C2 23 01 00 12')),t.encode(bytes.fromhex('01 C2 23 01 00 1A'))])
    async def main():
        async with ScaleClient(cfg,serial_factory=lambda **kw:p) as c:
            r=await c.read(fresh=True)
            assert r.weight_kg==Decimal('1.23') and r.division_g==Decimal('100') and r.weight_kind=='net'
            with pytest.raises(ScaleError,match='перегруз'):await c.read(fresh=True)
            assert c.get_cached() is None
    asyncio.run(main())


def ccfg():
    return {'id':'ole','manufacturer':'tenso_m','source':'controller5','controller5':{'prog_id':'Controller.ScAuto','controller_address':0,'controller_channel':2,'attach_only':True,'timeout':1.0,'weight_decimals':1,'max_abs_weight_kg':'500','units_verified':True}}


class OLE:
    def __init__(self,statuses,weight): self.statuses=iter(statuses);self.weight=weight;self.calls=[]
    def GetStatus(self,*args):self.calls.append(('status',args));return next(self.statuses)
    def GetWeightNetto(self,*args):self.calls.append(('net',args));return self.weight


def test_controller_status_sequence():
    o=OLE([-5002,-5003],-12.3)
    r=read_controller(o,ccfg()['controller5'])
    assert r['weight_kg']=='-12.3' and r['stable'] is False
    assert o.calls==[('status',(0,2)),('net',(0,2)),('status',(0,2))]


@pytest.mark.parametrize('weight',[-5002,501,True,float('nan'),float('inf'),1.234])
def test_controller_reject_values(weight):
    with pytest.raises(ValueError):read_controller(OLE([-5002,-5002],weight),ccfg()['controller5'])


def test_controller_client_and_timeout():
    def runner(cfg,timeout):return read_controller(OLE([-5002,-5002],0.0),cfg)
    async def main():
        async with ControllerClient(ccfg(),runner=runner) as c:
            r=await c.read(fresh=True);assert r.weight_kg==0 and r.stable and r.overload is None
        def fail(cfg,timeout):raise subprocess.TimeoutExpired('worker',timeout)
        async with ControllerClient(ccfg(),runner=fail) as c:
            with pytest.raises(ScaleError) as e:await c.read(fresh=True)
            assert e.value.code=='timeout'
    asyncio.run(main())
