import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import json

import pytest
from websockets.asyncio.server import serve

from scales_client import ScaleClient, ScaleError


def cfg(url):
    return {'id':'local','source':'massagateway','manufacturer':'massa_k','gateway':{'url':url,'scale_id':'post_test'}}


def state(at, **overrides):
    return dict(type='state',scale_id='post_test',online=True,weight_kg=12.35,division_g=10,stable=True,observed_at=at.isoformat(),error=None,**{}) | overrides


def run_case(mode):
    async def main():
        now = datetime.now(timezone.utc)
        calls = []
        async def handler(ws):
            async for msg in ws:
                data = json.loads(msg)
                assert data['scale_ids'] == ['post_test']
                calls.append(data['type'])
                if data['type']=='subscribe':
                    await ws.send(json.dumps({'type':'subscribed'}))
                else:
                    at = now if mode=='stale' or calls.count('get')==1 else datetime.now(timezone.utc)
                    s = state(at)
                    if mode=='error': s = state(at, online=False,weight_kg=None,error='overload')
                    if mode=='unknown': s = state(at,scale_id='other')
                    if mode=='future': s = state(now+timedelta(minutes=1))
                    await ws.send(json.dumps(state(at,scale_id='other')))
                    await ws.send(json.dumps({'type':'snapshot','states':[s]}))
        async with serve(handler,'127.0.0.1',0) as server:
            port = server.sockets[0].getsockname()[1]
            async with ScaleClient.from_dict(cfg(f'ws://127.0.0.1:{port}')) as client:
                if mode=='ok':
                    r=await client.read(fresh=True,timeout=2)
                    assert r.weight_kg==Decimal('12.35') and r.division_g==Decimal(10)
                    assert r.overload is None and r.sampled_at is None and r.stable is True
                    assert calls.count('get')>=2 and client.get_cached().freshness=='stale'
                else:
                    with pytest.raises(ScaleError) as e:
                        await client.read(fresh=True,timeout=0.8)
                    assert e.value.code=={'stale':'stale','error':'overload','unknown':'unknown_scale','future':'clock_skew'}[mode]
                    assert client.get_cached() is None and client.ws is None
    asyncio.run(main())


@pytest.mark.parametrize('mode',['ok','stale','error','unknown','future'])
def test_gateway(mode):
    run_case(mode)
