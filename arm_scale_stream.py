"""Bounded SSE stream of current snapshots; no per-event HTTP or settings parse."""
import json
import time

INTERVAL = 0.5
MAX_LIFETIME = 120.0
# Allow brief overlap during reconnection and two browser tabs. The cap
# remains bounded; run.py provides spare request workers for accounting/API.
MAX_STREAMS = 4


def settings_stamp(store):
    try:
        st = store.path.stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return None


def event(name, data):
    return 'event: '+name+'\ndata: '+json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n\n'


def scale_events(store, runtime, configs, stamp, *, clock=time.monotonic, sleep=time.sleep):
    """Full snapshots include unchanged readings and errors, never replay history.

    The monotonic send clock lets the client bound delivery delay, including
    buffering, without synchronizing browser and server wall clocks.
    """
    deadline = clock()+MAX_LIFETIME
    while clock()<deadline:
        with store.lock:
            if settings_stamp(store)!=stamp:
                changed=True
                readings=None
            else:
                changed=False
                sent_ms=int(clock()*1000)
                readings={cfg['id']:runtime.get(cfg) for cfg in configs}
        if changed:
            yield event('settings',{})
            return
        yield event('readings',{'sent_ms':sent_ms,'readings':readings})
        sleep(INTERVAL)
    # The 120-second rotation is intentional, not a network/server failure.
    # Tell EventSource clients to switch before the normal WSGI EOF.
    yield event('restart', {})
