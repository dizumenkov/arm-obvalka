from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from arm_journal import DESTINATION, JournalStore, JournalError, JournalConflict


class Clock:
    def __init__(self): self.now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    def __call__(self): return self.now


class Runtime:
    def __init__(self):
        self.sample = dict(ok=True, stable=True, freshness='current', overload=None,
                           valid_for_ms=1500, weight_kg='125.340',observed_at='2026-12-08T12:00:00+00:00')
    def get(self, scale): return dict(self.sample)


def request(**kw):
    return dict(id=str(uuid4()),kind='in',stage='g',item='ГВ-241',name='Полутуша говяжья',
                party='ГВ-241',locations=[{'warehouse':'Сырьё','cell':'А-01'}],scale='s1',
                weight_kg='125.340',places=2,parts=['Перед','Зад'],day='2026-12-08') | kw


def lookup(source='massagateway'):
    return lambda sid: dict(id=sid,source=source,name='Вход-01',color='#1b629b') if sid=='s1' else None


def mark(store):
    op=store.outbox.begin_attempt(DESTINATION)
    assert op
    store.outbox.resolve(op['operation_id'],op['attempt_token'],outcome='synced')
    return op


def test_persistence_replay_and_exact_weight(tmp_path):
    clock=Clock();path=tmp_path/'journal.db';runtime=Runtime();store=JournalStore(path,clock=clock)
    r=request();result=store.create(r,lookup(),runtime)
    assert result['record']['weight_kg']=='125.34'
    assert result['record']['parts']==['Перед','Зад']
    assert result['record']['scale_color']=='#1b629b'
    store=JournalStore(path,clock=clock)
    runtime.sample['ok']=False
    assert store.create(r,lookup(),runtime)['replayed']
    assert store.list_today()['records'][0]['delivery']=='pending'
    assert store.outbox.counts(DESTINATION)['pending']==1
    with pytest.raises(JournalConflict):store.create(dict(r,weight_kg='12'),lookup(),runtime)


@pytest.mark.parametrize('patch',[{'stable':False},{'stable':None},{'overload':True},{'valid_for_ms':0},{'freshness':'stale'},{'ok':False},{'weight_kg':'126'},{'weight_kg':'0'},{'observed_at':None}])
def test_reject_bad_capture(tmp_path,patch):
    store=JournalStore(tmp_path/'journal.db',clock=Clock());runtime=Runtime();runtime.sample.update(patch)
    with pytest.raises(JournalConflict):store.create(request(),lookup(),runtime)
    assert not store.list_today()['records']
    assert store.outbox.counts(DESTINATION)['pending']==0


def test_cleanup_only_delivered_and_keep_today(tmp_path):
    clock=Clock();store=JournalStore(tmp_path/'journal.db',clock=clock);rt=Runtime();a=request();b=request()
    store.create(a,lookup(),rt);store.create(b,lookup(),rt);mark(store)
    assert len(store.list_today()['records'])==2
    clock.now+=timedelta(days=1)
    assert store.list_today(cleanup_enabled=False)['cleaned']==0
    assert store.list_today(retention_days=2)['cleaned']==0
    c=request(day='2026-12-09')
    with pytest.raises(JournalConflict):
        store.create(c,lookup(),rt)  # yesterday's parties were cleared on day rollover
    # Fresh daily catalog from 1C (or an explicit local demo snapshot).
    with store.outbox._transaction() as db:
        bid=db.execute("SELECT batch_id FROM stock_balances WHERE id='r1'").fetchone()[0]
        db.execute("UPDATE arm_batch_stock_v1 SET weight_nkg=? WHERE batch_id=?",
                   (300_000_000_000,bid))
        db.execute("INSERT INTO arm_batch_stage_v1 VALUES(?,?)",("g",bid))
    store.create(c,lookup(),rt)
    listing=store.list_today();assert listing['cleaned']==1 and listing['previous_pending']==1
    assert [x['id'] for x in listing['records']]==[c['id']]
    assert store.create(a,lookup(),rt)['replayed']  # old UUID receipt survives purge
    mark(store);mark(store)
    assert store.list_today()['cleaned']==1
    assert store.list_today()['records'][0]['delivery']=='synced'
    assert store.list_today()['pending_operations']==0


def test_delete_durable_and_cleanup_waits_for_delete(tmp_path):
    clock=Clock();store=JournalStore(tmp_path/'journal.db',clock=clock);rt=Runtime();a=request()
    store.create(a,lookup(),rt);mark(store)
    assert not store.delete(a['id'])['replayed'];assert store.delete(a['id'])['replayed']
    assert not store.list_today()['records']
    clock.now+=timedelta(days=1)
    assert store.list_today()['cleaned']==0 and store.list_today()['previous_pending']==1
    assert mark(store)['action']=='delete'
    assert store.list_today()['cleaned']==1
    assert store.delete(a['id'])['replayed']


def test_concurrent_idempotency_and_rollback(tmp_path):
    store=JournalStore(tmp_path/'journal.db',clock=Clock());rt=Runtime();r=request()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(lambda _:store.create(r,lookup(),rt),range(8)))
    assert sum(not x['replayed'] for x in results)==1
    original=store._append
    def fail(*a): raise RuntimeError('simulated failure')
    store._append=fail
    with pytest.raises(RuntimeError):store.create(request(),lookup(),rt)
    store._append=original
    assert len(store.list_today()['records'])==1 and store.outbox.counts(DESTINATION)['pending']==1


def test_manual_out_and_bad_day(tmp_path):
    store=JournalStore(tmp_path/'journal.db',clock=Clock());r=request(kind='out',item='g1',name='Лопатка говяжья б/к',locations=[],places=None,parts=[],weight_kg='3.125')
    assert store.create(r,lookup('demo'),None)['record']['weight_kg']=='3.125'
    with pytest.raises(JournalError):store.create(request(weight_kg='3.1234'),lookup('demo'),None)
    with pytest.raises(JournalConflict):store.create(request(day='2026-12-07'),lookup('demo'),None)
    with pytest.raises(JournalError):store.create(request(parts=['Перед']),lookup('demo'),None)

def test_location_free_new_weighing_and_legacy_locations_survive(tmp_path):
    store = JournalStore(tmp_path / 'journal.db', clock=Clock())
    runtime = Runtime()
    older = request()
    stored_old = store.create(older, lookup(), runtime)
    assert stored_old['record']['locations'] == older['locations']

    current = request()
    current.pop('locations')
    stored = store.create(current, lookup(), runtime)
    assert stored['record']['locations'] == []
    assert store.create(current, lookup(), runtime)['replayed']
    listing = store.list_today()
    assert len(listing['records']) == 2
    assert next(row for row in listing['records'] if row['id'] == older['id'])['locations'] == older['locations']
    with store.outbox._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM weighing_locations WHERE weighing_id=?", (current['id'],)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM weighing_locations WHERE weighing_id=?", (older['id'],)).fetchone()[0] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_input_party_must_have_stock_on_selected_stage(tmp_path):
    store = JournalStore(tmp_path / 'journal.db', clock=Clock())
    incoming = request(stage='p')
    incoming.pop('locations')
    with pytest.raises(JournalConflict, match='выбранного этапа'):
        store.create(incoming, lookup(), Runtime())
    assert store.outbox.counts(DESTINATION)['pending'] == 0

def test_catalog_stock_is_not_locally_decremented_on_pending_or_synced_weighing(tmp_path):
    """The UI must subtract unconfirmed journal operations; stock_balances is a 1C snapshot."""
    store = JournalStore(tmp_path / 'journal.db', clock=Clock())
    before = store.list_today()['catalog']['stock']
    r = request()
    store.create(r, lookup(), Runtime())
    listing = store.list_today()
    assert listing['catalog']['stock'] == before
    assert listing['records'][0]['delivery'] == 'pending'
    mark(store)
    delivered = store.list_today()
    assert delivered['records'][0]['delivery'] == 'synced'
    assert delivered['catalog']['stock'] == before


def test_capture_recovery_after_browser_restart_and_cleanup(tmp_path):
    clock = Clock()
    store = JournalStore(tmp_path / "journal.db", clock=clock)
    req = request()
    assert not store.capture_status(req["id"])["committed"]
    created = store.create(req, lookup(), Runtime())
    mark(store)
    clock.now += timedelta(days=1)
    store.list_today()
    reopened = JournalStore(store.outbox.path, clock=clock)
    assert reopened.capture_status(req["id"]) == {
        "id": req["id"], "committed": True, "record": created["record"]}


def test_commit_latest_stable_mass_within_software_tolerance(tmp_path):
    store = JournalStore(tmp_path / "journal.db", clock=Clock())
    rt = Runtime()
    rt.sample["weight_kg"] = "125.390"
    def config(sid):
        return dict(lookup()(sid), stabilization={"mode": "software", "tolerance_g": 100})
    req = request()
    result = store.create(req, config, rt)
    assert result["record"]["weight_kg"] == "125.39"
    assert store.create(req, config, rt)["replayed"]


def test_cancelled_uuid_cannot_be_committed_by_late_request(tmp_path):
    store = JournalStore(tmp_path / "journal.db", clock=Clock())
    req = request()
    assert store.cancel_capture(req["id"])["cancelled"]
    with pytest.raises(JournalConflict, match="отменена"):
        store.create(req, lookup(), Runtime())
    assert not store.capture_status(req["id"])["committed"]
    other = request()
    result = store.create(other, lookup(), Runtime())
    assert store.cancel_capture(other["id"])["record"] == result["record"]
