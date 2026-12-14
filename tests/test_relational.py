from datetime import timedelta
from decimal import Decimal
import hashlib
import sqlite3
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest

from arm_journal import JournalStore, JournalConflict, DESTINATION, canonical, validate_request
from arm_outbox import Outbox
from arm_relational import kg, nkg
from test_journal import Clock, Runtime, lookup, request


def legacy(path, rows):
    box=Outbox(path)
    with box._transaction() as db:
        db.execute('''CREATE TABLE arm_journal_v1 (
            id TEXT PRIMARY KEY, production_day TEXT NOT NULL, record_json TEXT NOT NULL,
            deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)))''')
        for r,record,deleted,state in rows:
            db.execute('INSERT INTO arm_journal_v1 VALUES(?,?,?,?)',(r['id'],r['day'],canonical(record),deleted))
            db.execute('''INSERT INTO arm_outbox_v1(operation_id,destination,entity_id,action,payload_json,created_at,state,synced_at)
                       VALUES(?,?,?,?,?,?,?,?)''',(r['id'],DESTINATION,r['id'],'create',canonical({
                'request_hash':hashlib.sha256(canonical(validate_request(r)).encode('utf-8')).hexdigest(),'record':record}),
                record['created_at'],state,record['created_at'] if state=='synced' else None))
            if deleted:
                db.execute('''INSERT INTO arm_outbox_v1(operation_id,destination,entity_id,action,payload_json,created_at)
                           VALUES(?,?,?,?,?,?)''',(str(uuid5(NAMESPACE_URL,'arm:delete:'+r['id'])),DESTINATION,r['id'],'delete',canonical({'id':r['id']}),record['created_at']))
    return box


def historic(r):
    return dict(validate_request(r),production_day=r['day'],time='12:00:00',created_at=r['day']+'T12:00:00+00:00',
                scale_name='Старые весы',scale_color='#123456',source='demo',reference_origin='local_catalog',
                observed_at=None,stable=None,overload=None)


def test_migration_preserves_old_records_queue_and_cascade(tmp_path):
    path=tmp_path/'old.db';clock=Clock();a=request(weight_kg='125.340000001');b=request();c=request(day='2026-12-07')
    rows=[(a,historic(a),0,'pending'),(b,historic(b),1,'synced'),(c,historic(c),0,'synced')]
    old=legacy(path,rows)
    with old._transaction() as db:
        before=[tuple(r) for r in db.execute('SELECT * FROM arm_outbox_v1 ORDER BY seq')]
    store=JournalStore(path,clock=clock)
    listing=store.list_today(cleanup_enabled=False)
    assert [{k:v for k,v in item.items() if k not in ('batchUID','materialUID')}
            for item in listing['records']] == [dict(historic(a),delivery='pending')]
    assert listing['records'][0]['batchUID']
    assert listing['records'][0]['materialUID']
    assert store.create(a,lookup(),None)['record']==historic(a)
    assert store.delete(b['id'])['replayed']
    with store.outbox._transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==2
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='arm_journal_v1'").fetchone()
        assert [tuple(r) for r in db.execute('SELECT * FROM arm_outbox_v1 ORDER BY seq')]==before
        assert db.execute('SELECT COUNT(*) FROM weighings').fetchone()[0]==3
        assert db.execute('SELECT COUNT(*) FROM weighing_parts').fetchone()[0]==6
        assert db.execute('SELECT COUNT(*) FROM weighing_locations').fetchone()[0]==3
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert store.list_today()['cleaned']==1
    clock.now+=timedelta(days=1)
    assert store.list_today()['cleaned']==0
    with store.outbox._transaction() as db:
        assert db.execute('SELECT COUNT(*) FROM weighings').fetchone()[0]==2
        assert db.execute('SELECT COUNT(*) FROM weighing_parts').fetchone()[0]==4
        assert db.execute('SELECT COUNT(*) FROM weighing_locations').fetchone()[0]==2
        assert [tuple(r) for r in db.execute('SELECT * FROM arm_outbox_v1 ORDER BY seq')]==before
    assert JournalStore(path,clock=clock).create(a,lookup(),None)['replayed']


def test_migration_rollback_corrupt_record(tmp_path):
    path=tmp_path/'bad.db';a=request();b=request()
    box=legacy(path,[(a,historic(a),0,'pending'),(b,dict(historic(b),id=str(uuid4())),0,'pending')])
    with pytest.raises(sqlite3.DatabaseError):JournalStore(path,clock=Clock())
    with box._transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==0
        assert db.execute('SELECT COUNT(*) FROM arm_journal_v1').fetchone()[0]==2
        assert db.execute('SELECT COUNT(*) FROM arm_outbox_v1').fetchone()[0]==2
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='weighings'").fetchone()


def test_catalog_is_persistent_and_scale_history_is_frozen(tmp_path):
    path=tmp_path/'new.db';clock=Clock();store=JournalStore(path,clock=clock)
    r=request();record=store.create(r,lookup(),Runtime())['record']
    with store.outbox._transaction() as db:
        db.execute("""UPDATE arm_batch_stock_v1 SET weight_nkg=?
            WHERE batch_id=(SELECT batch_id FROM stock_balances WHERE id='r1')""",
            (nkg('12.345'),))
    new=JournalStore(path,clock=clock)
    listing=new.list_today(scales=[dict(id='s1',name='Новые весы',color='#abcdef',source='demo')])
    assert listing['records'][0]['scale_name']==record['scale_name']
    assert listing['records'][0]['scale_color']==record['scale_color']
    assert next(r for r in listing['catalog']['stock']
                if r['stage']=='g' and r['party']=='ГВ-241')['balance']=='12.345'
    with new.outbox._transaction() as db:
        assert db.execute("SELECT name FROM scales WHERE id='s1'").fetchone()[0]=='Новые весы'
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('INSERT INTO weighing_parts VALUES(?,?,?)',(str(uuid4()),1,'Перед'))
    assert kg(nkg('125.340000001'))=='125.340000001'


@pytest.mark.parametrize('changes',[{'stage':'unknown'},{'item':'unknown'},{'parts':['Перед','Несуществующая']},
                                    {'locations':[{'warehouse':'Сырьё','cell':'неизвестно'}]},
                                    {'kind':'out','item':'p1','name':'Окорок свиной б/к','places':None,'parts':[],'locations':[]}])
def test_new_writes_require_catalog_references(tmp_path,changes):
    store=JournalStore(tmp_path/'new.db',clock=Clock())
    with pytest.raises(JournalConflict):store.create(request(**changes),lookup(),Runtime())
    assert not store.list_today()['records']
    assert store.outbox.counts(DESTINATION)['pending']==0


def test_old_stage_code_column_is_migrated_without_losing_history(tmp_path):
    from datetime import date
    from arm_relational import initialize
    from arm_outbox import Outbox
    from arm_journal import JournalStore
    from test_journal import request, lookup, Runtime, Clock
    path=tmp_path/"old-schema.db"
    journal=JournalStore(path,clock=Clock())
    receipt=journal.create(request(),lookup(),Runtime())
    with journal.outbox._transaction() as db:
        # Simulate old v2 layout with a code; keep its existing data/references.
        db.execute("ALTER TABLE production_stages ADD COLUMN code TEXT NOT NULL DEFAULT 'LEGACY'")
        before=db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0]
        assert db.execute("PRAGMA user_version").fetchone()[0]==2
    with journal.outbox._transaction() as db:
        initialize(db,date(2026,12,8))
        initialize(db,date(2026,12,8))
        assert "code" not in {r["name"] for r in db.execute("PRAGMA table_info(production_stages)")}
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0]==before
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]
    assert JournalStore(path,clock=Clock()).list_today()["records"][0]["id"]==receipt["id"]

def test_catalog_stock_has_no_warehouse_cell_fields_but_preserves_balances(tmp_path):
    store = JournalStore(tmp_path / 'journal.db', clock=Clock())
    rows = store.list_today()['catalog']['stock']
    assert len(rows) == 10, "two cells of the same party must yield one shared balance"
    assert all('warehouse' not in row and 'cell' not in row for row in rows)
    combined = sum(Decimal(row['balance']) for row in rows
                   if row['stage'] == 'g' and row['party'] == 'ГВ-241')
    assert combined == Decimal('386.4')


def test_v2_batch_description_migration_preserves_existing_batches_and_weighings(tmp_path):
    path = tmp_path / "existing-v2.db"
    store = JournalStore(path, clock=Clock())
    receipt = store.create(request(), lookup(), Runtime())
    with store.outbox._transaction() as db:
        initial = [tuple(row) for row in db.execute(
            "SELECT id,number,batch_date FROM batches ORDER BY id")]
        # Simulate the currently deployed v2 schema with no description column.
        db.execute("ALTER TABLE batches DROP COLUMN description")
        assert "description" not in {
            r["name"] for r in db.execute("PRAGMA table_info(batches)")}
    reopened = JournalStore(path, clock=Clock())
    with reopened.outbox._transaction() as db:
        assert "description" in {
            r["name"] for r in db.execute("PRAGMA table_info(batches)")}
        assert initial == [tuple(row) for row in db.execute(
            "SELECT id,number,batch_date FROM batches ORDER BY id")]
        assert all(row["description"] == "" for row in db.execute(
            "SELECT description FROM batches"))
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    listing = reopened.list_today()
    assert any(r["id"] == receipt["id"] for r in listing["records"])
    assert all(r["partyDescription"] == "" for r in listing["catalog"]["stock"])


def test_legacy_stage_cell_stock_migrates_to_one_shared_batch_uid(tmp_path):
    path=tmp_path/"shared-migration.db"
    c=Clock()
    store=JournalStore(path,clock=c)
    old=store.create(request(),lookup(),Runtime())
    with store.outbox._transaction() as db:
        raw=db.execute("SELECT batch_id,cell_id FROM stock_balances WHERE id='r1'").fetchone()
        bid,cid=raw
        # Simulate the old schema with a duplicated stage snapshot of one UID.
        db.execute("""INSERT INTO stock_balances
            VALUES(?,?,?,?,?,?)""",("legacy-shared","p",bid,cid,nkg("386.4"),"2026-12-08"))
        db.execute("DROP TABLE arm_batch_day_v1")
        db.execute("DROP TABLE arm_batch_stage_v1")
        db.execute("DROP TABLE arm_batch_stock_v1")

    new=JournalStore(path,clock=c)
    with new.outbox._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (bid,)).fetchone()[0] == 1
        assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                          (bid,)).fetchone()[0] == nkg("386.4"),"never sum stage replicas"
        assert set(r[0] for r in db.execute(
            "SELECT stage_id FROM arm_batch_stage_v1 WHERE batch_id=?", (bid,))) == {"g","p"}
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    listing=new.list_today(cleanup_enabled=False)
    assert {r["stage"] for r in listing["catalog"]["stock"]
            if r["batchUID"] == bid} == {"g","p"}
    assert new.create(request(**{k:v for k,v in old["record"].items() if k in
        ("id","kind","stage","item","name","party","scale","weight_kg","places","parts","day","locations")}),
        lookup(),Runtime())["replayed"]

    # Upgrade/restart on a new day must not expose yesterday's migrated batches.
    c.now+=timedelta(days=1)
    first=JournalStore(path,clock=c)
    assert first.list_today(cleanup_enabled=False)["catalog"]["stock"] == []
    with first.outbox._transaction() as db:
        assert db.execute("SELECT id FROM batches WHERE id=?", (bid,)).fetchone()
        assert db.execute("SELECT COUNT(*) FROM weighings").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

def test_v2_product_metadata_migration_preserves_existing_catalog_and_history(tmp_path):
    path=tmp_path/"old-product-schema.db"
    store=JournalStore(path,clock=Clock())
    receipt=store.create(request(),lookup(),Runtime())
    with store.outbox._transaction() as db:
        initial=[tuple(r) for r in db.execute(
            "SELECT id,name,kind,active FROM nomenclature ORDER BY id")]
        history=[tuple(r) for r in db.execute("SELECT * FROM weighings ORDER BY id")]
        queue=[tuple(r) for r in db.execute("SELECT * FROM arm_outbox_v1 ORDER BY seq")]
        db.execute("ALTER TABLE nomenclature DROP COLUMN full_name")
        db.execute("ALTER TABLE nomenclature DROP COLUMN gtin")
    reopened=JournalStore(path,clock=Clock())
    with reopened.outbox._transaction() as db:
        assert initial==[tuple(r) for r in db.execute(
            "SELECT id,name,kind,active FROM nomenclature ORDER BY id")]
        assert history==[tuple(r) for r in db.execute("SELECT * FROM weighings ORDER BY id")]
        assert queue==[tuple(r) for r in db.execute("SELECT * FROM arm_outbox_v1 ORDER BY seq")]
        for row in db.execute("SELECT name,kind,full_name,gtin FROM nomenclature"):
            assert row["full_name"]==(row["name"] if row["kind"]=="product" else "")
            if row["kind"]=="product":
                assert row["gtin"].startswith("0290000"), "known demo products receive valid sample GTIN"
                assert len(row["gtin"])==14
            else:
                assert row["gtin"]==""
        assert db.execute("PRAGMA user_version").fetchone()[0]==2
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]
        db.execute("UPDATE nomenclature SET full_name=?,gtin=? WHERE kind='product'",
                   ("Полное имя","000123"))
    again=JournalStore(path,clock=Clock())
    listing=again.list_today(cleanup_enabled=False)
    assert any(r["id"]==receipt["id"] for r in listing["records"])
    for products in listing["catalog"]["products"].values():
        for product in products:
            assert product["fullName"]=="Полное имя"
            assert product["gtin"]=="000123"
