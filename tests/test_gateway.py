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
                    if mode=='future': s = state(at+timedelta(days=7))
                    if mode=='future_static': s = state(now+timedelta(days=7))
                    await ws.send(json.dumps(state(at,scale_id='other')))
                    await ws.send(json.dumps({'type':'snapshot','states':[s]}))
        async with serve(handler,'127.0.0.1',0) as server:
            port = server.sockets[0].getsockname()[1]
            async with ScaleClient.from_dict(cfg(f'ws://127.0.0.1:{port}')) as client:
                if mode in ('ok','future'):
                    r=await client.read(fresh=True,timeout=2)
                    assert r.weight_kg==Decimal('12.35') and r.division_g==Decimal(10)
                    assert r.overload is None and r.sampled_at is None and r.stable is True
                    assert calls.count('get')>=2 and client.get_cached().freshness=='stale'
                else:
                    with pytest.raises(ScaleError) as e:
                        await client.read(fresh=True,timeout=0.8)
                    assert e.value.code=={'stale':'stale','error':'overload','unknown':'unknown_scale','future_static':'stale'}[mode]
                    assert client.get_cached() is None and client.ws is None
    asyncio.run(main())


@pytest.mark.parametrize('mode',['ok','stale','error','unknown','future','future_static'])
def test_gateway(mode):
    run_case(mode)


def test_gateway_uses_only_source_progression_and_monotonic_age(monkeypatch):
    """Neither future nor past source clock is compared to the ARM clock."""
    from scales_client.gateway import GatewayClient

    frozen = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen if tz is not None else frozen.replace(tzinfo=None)

    monotonic = [100.0]
    monkeypatch.setattr("scales_client.gateway.datetime", FrozenDateTime)
    monkeypatch.setattr("scales_client.gateway.time.monotonic", lambda: monotonic[0])
    client = GatewayClient(cfg("ws://127.0.0.1:8085"))

    # A first snapshot is unverified even if it is only a millisecond old.
    future = frozen + timedelta(days=30)
    first = state(future, weight_kg=Decimal("12.35"))
    reading = client._parse(first, max_age=2.0)
    assert reading.freshness == "stale"
    assert reading.observed_at > reading.received_at
    assert reading.raw["observed_at"] == first["observed_at"]

    # A changed gateway timestamp proves new data without comparing wall clocks.
    monotonic[0] += .2
    new = state(future + timedelta(seconds=.1), weight_kg=Decimal("12.35"))
    reading = client._parse(new, max_age=2.0)
    assert reading.freshness == "current"
    assert reading.weight_kg == Decimal("12.35")
    monotonic[0] += 1.0
    assert client._parse(new, max_age=2.0).freshness == "current"
    monotonic[0] += 1.1
    assert client._parse(new, max_age=2.0).freshness == "stale"

    # A backward jump in gateway's *own* timestamp remains invalid.
    with pytest.raises(ScaleError) as error:
        client._parse(state(future - timedelta(seconds=1),
                            weight_kg=Decimal("12.35")), max_age=2.0)
    assert error.value.code == "clock_skew"
    assert "пошло назад" in str(error.value)

    # After disconnection the first frame is unverified again.
    client._last_observed_at = None
    client._last_advanced_mono = None
    client._confirmed_updates = False
    very_old = frozen - timedelta(days=365)
    assert client._parse(state(very_old, weight_kg=Decimal("12.35")),
                         max_age=2.0).freshness == "stale"
    monotonic[0] += .1
    assert client._parse(state(very_old + timedelta(seconds=1),
                               weight_kg=Decimal("12.35")), max_age=2.0).freshness == "current"
