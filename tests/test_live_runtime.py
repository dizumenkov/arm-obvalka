import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import time
from scales_client import ScaleReading, ScaleError
from arm_scale_runtime import ScaleRuntime, SERIAL_RECOVERY_SAMPLES, WeightStabilizer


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
        a=wait(rt,good,lambda r:r['ok']);assert Decimal(a['weight_kg'])>=SERIAL_RECOVERY_SAMPLES
        assert wait(rt,bad,lambda r:r['error_code']=='recovering')['weight_kg'] is None
        assert wait(rt,good,lambda r:r['ok'] and Decimal(r['weight_kg'])>Decimal(a['weight_kg']))['stable']
        assert calls.count(('open','good'))==1
        with rt.paused() as stopped:
            assert stopped and rt.get(good)['error_code']=='paused'
            assert ('close','good') in calls
        assert wait(rt,good,lambda r:r['ok'])
    finally:
        with rt.paused():pass


def test_runtime_gateway_does_not_compare_local_and_gateway_clocks():
    from datetime import timedelta

    for offset in (timedelta(days=30), -timedelta(days=30)):
        class Gateway:
            def __init__(self, config):
                self.config = config

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def read(self, **kwargs):
                # The client already established freshness by source timestamp
                # progression and a monotonic timer (different hosts may disagree).
                when = datetime.now(timezone.utc) + offset
                return ScaleReading(self.config["id"], "massa_k", "massagateway",
                                    Decimal("12.345"), "unknown", Decimal("1"), True,
                                    True, True, None, when, datetime.now(timezone.utc),
                                    None, False, "current")

        rt = ScaleRuntime(Gateway)
        config = {"id": "gateway", "source": "massagateway"}
        try:
            result = wait(rt, config, lambda r:r["ok"])
            assert result["weight_kg"] == "12.345"
            assert 0 < result["valid_for_ms"] <= 2000
        finally:
            with rt.paused():
                pass


def test_runtime_still_rejects_bad_age_for_local_serial_source():
    from datetime import timedelta

    class OldLocalReading:
        def __init__(self, config):
            self.config = config

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read(self, **kwargs):
            now = datetime.now(timezone.utc)
            return ScaleReading(self.config["id"], "massa_k", "serial",
                                Decimal("12.345"), "unknown", Decimal("1"), True,
                                True, True, None, now - timedelta(seconds=10), now,
                                None, False, "current")

    rt = ScaleRuntime(OldLocalReading)
    config = {"id": "serial_old", "source": "serial"}
    try:
        result = wait(rt, config, lambda r:r["error_code"] == "stale")
        assert result["ok"] is False
        assert result["weight_kg"] is None
    finally:
        with rt.paused():
            pass


def test_software_stability_keeps_minimum_samples_with_slow_device():
    s = WeightStabilizer({"mode": "software", "tolerance_g": 100,
                          "window_seconds": 1, "min_samples": 6})
    for i in range(5):
        assert s.update("10", False, i, i * .6) == (False, None)
    assert s.update("10", False, 5, 3.0) == (True, "software")
    assert s.update("10", False, 5, 3.2) == (True, "software")
    assert s.update("10", False, 5, 5.1) == (False, None)


def test_combined_stability_reacquires_window_after_weight_change():
    s = WeightStabilizer({"mode": "combined", "tolerance_g": 100,
                          "window_seconds": 1, "min_samples": 3})
    assert s.update("10", True, 0, 0) == (True, "hardware")
    assert s.update("11", True, 1, .5) == (False, None)
    assert s.update("11", True, 2, 1) == (False, None)
    assert s.update("11", True, 3, 1.5) == (True, "hardware")
