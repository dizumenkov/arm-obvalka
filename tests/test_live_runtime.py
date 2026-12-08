import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import time
from scales_client import ScaleReading, ScaleError
from arm_scale_runtime import ScaleRuntime


class Fake:
    def __init__(self,config,calls):self.config=config;self.calls=calls
    async def __aenter__(self):self.calls.append(('open',self.config['id']));return self
    async def __aexit__(self,*exc):self.calls.append(('close',self.config['id']))
    async def read(self,**kwargs):
        sid=self.config['id'];self.calls.append(('read',sid))
        if sid=='bad':raise ScaleError(sid,'serial','timeout','Нет ответа')
        n=sum(c==('read',sid) for c in self.calls);now=datetime.now(timezone.utc)
        return ScaleReading(sid,'massa_k','serial',Decimal(n),'indicated',Decimal(1),True,True,True,None,now,now,None,False,'current')


def wait(runtime,cfg,condition):
    end=time.monotonic()+3
    while time.monotonic()<end:
        r=runtime.get(cfg)
        if condition(r):return r
        time.sleep(.03)
    raise AssertionError(r)


def test_runtime_shared_independent_and_pause():
    calls=[];rt=ScaleRuntime(lambda c:Fake(c,calls));good={'id':'good','source':'serial'};bad={'id':'bad','source':'serial'}
    try:
        a=wait(rt,good,lambda r:r['ok']);assert a['weight_kg']=='1'
        assert wait(rt,bad,lambda r:r['error_code']=='timeout')['weight_kg'] is None
        assert wait(rt,good,lambda r:r['ok'] and Decimal(r['weight_kg'])>1)['stable']
        assert calls.count(('open','good'))==1
        with rt.paused() as stopped:
            assert stopped and rt.get(good)['error_code']=='paused'
            assert ('close','good') in calls
        assert wait(rt,good,lambda r:r['ok'])
    finally:
        with rt.paused():pass
