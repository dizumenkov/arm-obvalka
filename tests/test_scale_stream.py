import json
from threading import RLock
from types import SimpleNamespace

import pytest

from arm_scale_stream import scale_events, settings_stamp, MAX_LIFETIME


class Clock:
    def __init__(self): self.now=100.0
    def __call__(self): return self.now
    def sleep(self,seconds): self.now+=seconds


class Runtime:
    def __init__(self): self.calls=[];self.values={}
    def get(self,cfg):
        self.calls.append(cfg['id'])
        return self.values.get(cfg['id'],{'ok':True,'weight_kg':'125.340','stable':True,'valid_for_ms':1900})


def parse(frame):
    lines=frame.splitlines()
    assert frame.endswith('\n\n')
    return lines[0].removeprefix('event: '),json.loads(lines[1].removeprefix('data: '))


def setup(tmp_path):
    store=SimpleNamespace(path=tmp_path/'settings.json',lock=RLock())
    clock=Clock();rt=Runtime()
    stream=scale_events(store,rt,[{'id':'s1'},{'id':'s2'}],settings_stamp(store),clock=clock,sleep=clock.sleep)
    return store,clock,rt,stream


def test_full_snapshots_and_errors(tmp_path):
    store,clock,rt,stream=setup(tmp_path)
    a=parse(next(stream));b=parse(next(stream))
    assert a[0]==b[0]=='readings'
    assert b[1]['sent_ms']-a[1]['sent_ms']==500
    assert a[1]['readings']==b[1]['readings']
    assert rt.calls==['s1','s2','s1','s2']
    rt.values['s1']={'ok':False,'weight_kg':None,'error_code':'timeout'}
    c=parse(next(stream))[1]['readings']
    assert c['s1']['weight_kg'] is None and c['s2']['weight_kg']=='125.340'
    stream.close()


def test_settings_change_stops_old_config(tmp_path):
    store,clock,rt,stream=setup(tmp_path)
    next(stream);store.path.write_text('{}')
    assert parse(next(stream))==('settings',{})
    with pytest.raises(StopIteration):next(stream)
    assert rt.calls==['s1','s2']


def test_max_lifetime(tmp_path):
    store,clock,rt,stream=setup(tmp_path)
    next(stream);clock.now+=MAX_LIFETIME
    assert parse(next(stream))==('restart',{}), 'intentional 120s rollover is not an error'
    with pytest.raises(StopIteration):next(stream)
    assert rt.calls==['s1','s2']
