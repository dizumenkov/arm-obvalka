"""Version 2 SQLite schema. Legacy journal migration is atomic with its DDL."""
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from arm_stock_guard import ensure_stock_guard, stock_dirty, invalidate_stock_revision
from uuid import NAMESPACE_URL, uuid5


DDL = (
    """CREATE TABLE production_stages (
        id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL,
        daily INTEGER NOT NULL CHECK(daily IN (0,1)), position INTEGER NOT NULL,
        active INTEGER NOT NULL CHECK(active IN (0,1)))""",
    """CREATE TABLE nomenclature (
        id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('raw','product')),
        active INTEGER NOT NULL CHECK(active IN (0,1)),
        full_name TEXT NOT NULL DEFAULT '', gtin TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE nomenclature_parts (
        nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id),
        position INTEGER NOT NULL CHECK(position>0), name TEXT NOT NULL,
        PRIMARY KEY(nomenclature_id,position), UNIQUE(nomenclature_id,name))""",
    """CREATE TABLE warehouses (id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL UNIQUE)""",
    """CREATE TABLE warehouse_cells (
        id TEXT PRIMARY KEY NOT NULL, warehouse_id TEXT NOT NULL REFERENCES warehouses(id),
        name TEXT NOT NULL, UNIQUE(warehouse_id,name))""",
    """CREATE TABLE batches (
        id TEXT PRIMARY KEY NOT NULL, nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id),
        number TEXT NOT NULL, batch_date TEXT,
        description TEXT NOT NULL DEFAULT '', UNIQUE(nomenclature_id,number),
        UNIQUE(id,nomenclature_id))""",
    """CREATE TABLE stock_balances (
        id TEXT PRIMARY KEY NOT NULL, stage_id TEXT NOT NULL REFERENCES production_stages(id),
        batch_id TEXT NOT NULL REFERENCES batches(id), cell_id TEXT NOT NULL REFERENCES warehouse_cells(id),
        weight_nkg INTEGER NOT NULL CHECK(typeof(weight_nkg)='integer' AND weight_nkg>=0),
        fetched_at TEXT NOT NULL, UNIQUE(stage_id,batch_id,cell_id))""",
    """CREATE TABLE stage_products (
        stage_id TEXT NOT NULL REFERENCES production_stages(id),
        nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id), priority INTEGER NOT NULL CHECK(priority>0),
        PRIMARY KEY(stage_id,nomenclature_id))""",
    """CREATE TABLE scales (
        id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, color TEXT NOT NULL, source TEXT NOT NULL,
        active INTEGER NOT NULL CHECK(active IN (0,1)))""",
    """CREATE TABLE weighings (
        id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('in','out')),
        stage_id TEXT NOT NULL REFERENCES production_stages(id),
        nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id), batch_id TEXT NOT NULL,
        item TEXT NOT NULL, name_snapshot TEXT NOT NULL, party_snapshot TEXT NOT NULL,
        scale_id TEXT NOT NULL REFERENCES scales(id), scale_name TEXT NOT NULL, scale_color TEXT NOT NULL,
        source TEXT NOT NULL, weight_nkg INTEGER NOT NULL CHECK(typeof(weight_nkg)='integer' AND weight_nkg BETWEEN 1 AND 1000000000000000000),
        places INTEGER, production_day TEXT NOT NULL, request_day TEXT NOT NULL,
        local_time TEXT NOT NULL, created_at TEXT NOT NULL, observed_at TEXT,
        stable INTEGER CHECK(stable IN (0,1)), overload INTEGER CHECK(overload IN (0,1)),
        reference_origin TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
        CHECK((kind='in' AND places IS NOT NULL AND places BETWEEN 1 AND 99) OR (kind='out' AND places IS NULL)),
        FOREIGN KEY(batch_id,nomenclature_id) REFERENCES batches(id,nomenclature_id))""",
    """CREATE TABLE weighing_parts (
        weighing_id TEXT NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
        place_no INTEGER NOT NULL CHECK(place_no BETWEEN 1 AND 99), part TEXT NOT NULL,
        PRIMARY KEY(weighing_id,place_no))""",
    """CREATE TABLE weighing_locations (
        weighing_id TEXT NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK(position>0), cell_id TEXT NOT NULL REFERENCES warehouse_cells(id),
        warehouse_snapshot TEXT NOT NULL, cell_snapshot TEXT NOT NULL,
        PRIMARY KEY(weighing_id,position), UNIQUE(weighing_id,cell_id))""",
    "CREATE INDEX weighings_day_stage_kind ON weighings(production_day,stage_id,kind,deleted,created_at)",
    "CREATE INDEX weighings_nomenclature ON weighings(nomenclature_id)",
    "CREATE INDEX weighings_batch ON weighings(batch_id)",
    "CREATE INDEX stock_balances_batch ON stock_balances(batch_id)",
    "CREATE INDEX stock_balances_cell ON stock_balances(cell_id)",
    "CREATE INDEX IF NOT EXISTS arm_outbox_v1_entity ON arm_outbox_v1(destination,entity_id)",
)

# Version 3 is an intentional, new-life schema. Existing v2 databases continue
# to work until the operator explicitly runs the one-time reset. New v3
# installations contain no unused warehouse/cell and legacy part tables.
LEGACY_TABLES = (
    "nomenclature_parts", "warehouses", "warehouse_cells",
    "stock_balances", "weighing_locations",
)
LEGACY_DDL_PREFIXES = tuple("CREATE TABLE " + name + " " for name in LEGACY_TABLES) + (
    "CREATE INDEX stock_balances_batch ",
    "CREATE INDEX stock_balances_cell ",
)
DDL_V3 = tuple(sql for sql in DDL if not sql.startswith(LEGACY_DDL_PREFIXES))


def lean_schema(db, today):
    """Create a clean empty v3 database, without demo seed or historic data.

    Caller must already have created arm_outbox_v1 with Outbox and be inside
    a transaction. Refuse to initialize over an existing/unknown database.
    """
    if db.execute("PRAGMA user_version").fetchone()[0] != 0:
        raise sqlite3.DatabaseError("Clean v3 schema requires an empty database.")
    existing = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if existing - {"arm_outbox_v1"}:
        raise sqlite3.DatabaseError("Target SQLite has existing tables; refusing to overwrite.")
    if "arm_outbox_v1" not in existing:
        raise sqlite3.DatabaseError("Missing arm_outbox_v1 on clean database.")
    for sql in DDL_V3:
        db.execute(sql)
    ensure_shared_batch_stock(db, today)
    ensure_product_marking(db)
    ensure_label_context(db)
    db.execute("PRAGMA user_version=3")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise sqlite3.IntegrityError("Clean schema failed foreign-key validation.")


def is_clean_schema(db):
    return db.execute("PRAGMA user_version").fetchone()[0] == 3


def has_legacy_table(db, name):
    if is_clean_schema(db):
        return False
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def nkg(value):
    d = Decimal(value).scaleb(9)
    if not d.is_finite() or d != d.to_integral_value() or not 0 <= d <= 10**18:
        raise ValueError('Weight cannot be represented exactly in nanokilograms')
    return int(d)


def kg(value):
    return format(Decimal(value).scaleb(-9).normalize(), 'f')


def key(kind, *values):
    return str(uuid5(NAMESPACE_URL, 'arm:local:' + kind + ':' + json.dumps(values, ensure_ascii=False)))


def raw_id(name):
    return 'raw:' + key('raw', name)


def ensure_nomenclature(db, item_id, name, kind, active=0):
    db.execute('''INSERT INTO nomenclature(id,name,kind,active,full_name,gtin)
               VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING''',
               (item_id,name,kind,active,name if kind=='product' else '', ''))
    return item_id


def ensure_batch(db, item_id, number, day=None):
    # GetMaterials supplies a real batch UID. Reuse it for weighing history;
    # creating a second synthetic ID violates UNIQUE(nomenclature_id,number).
    # Older/demo batches still receive their deterministic local IDs.
    existing=db.execute('SELECT id FROM batches WHERE nomenclature_id=? AND number=?',
                        (item_id,number)).fetchone()
    if existing is not None:
        return existing['id']
    bid=key('batch',item_id,number)
    db.execute('''INSERT INTO batches(id,nomenclature_id,number,batch_date)
               VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING''',(bid,item_id,number,day))
    return bid


def ensure_cell(db, warehouse, cell):
    wid=key('warehouse',warehouse); cid=key('cell',warehouse,cell)
    db.execute('INSERT INTO warehouses VALUES(?,?) ON CONFLICT(id) DO NOTHING',(wid,warehouse))
    db.execute('INSERT INTO warehouse_cells VALUES(?,?,?) ON CONFLICT(id) DO NOTHING',(cid,wid,cell))
    return cid


def seed_catalog(db, today):
    # Only once; sample balances and dates are never treated as 1C data.
    seed=json.loads(Path(__file__).with_name('arm_catalog.json').read_text(encoding='utf-8'))
    for i,s in enumerate(seed['stages'],1):
        db.execute('INSERT INTO production_stages(id,name,daily,position,active) VALUES(?,?,?,?,1)',(s['id'],s['name'],int(s['daily']),i))
    for r in seed['stock']:
        nid=ensure_nomenclature(db,raw_id(r['name']),r['name'],'raw',1)
        bid=ensure_batch(db,nid,r['party'],(today-timedelta(days=r['age_days'])).isoformat())
        cid=ensure_cell(db,r['warehouse'],r['cell'])
        db.execute('INSERT INTO stock_balances VALUES(?,?,?,?,?,?)',(r['id'],r['stage'],bid,cid,nkg(r['balance']),today.isoformat()))
    for stage,rows in seed['products'].items():
        for p in rows:
            ensure_nomenclature(db,p['id'],p['name'],'product',1)
            db.execute('INSERT INTO stage_products VALUES(?,?,?)',(stage,p['id'],p['priority']))
    for name,parts in seed['materialParts'].items():
        for i,part in enumerate(parts,1):
            db.execute('INSERT INTO nomenclature_parts VALUES(?,?,?)',(raw_id(name),i,part))


def ensure_product_marking(db):
    """Preserve the exact GS1 label for each output weighing, even if GTIN changes."""
    db.execute("""CREATE TABLE IF NOT EXISTS arm_product_marking_v1 (
        weighing_id TEXT PRIMARY KEY NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
        gtin TEXT NOT NULL, batch_number TEXT NOT NULL,
        barcode TEXT NOT NULL, barcode_data TEXT NOT NULL)""")


def ensure_label_context(db):
    """Immutable print-only snapshots; not part of the 1C outbox contract."""
    db.execute("""CREATE TABLE IF NOT EXISTS arm_label_context_v1 (
        weighing_id TEXT PRIMARY KEY NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
        stage_name TEXT NOT NULL, full_name TEXT NOT NULL)""")


def ensure_shared_batch_stock(db, today):
    """One current weight per batch UID and a day-bound snapshot.

    The old stage/cell ledger is imported only for pre-reset v2 databases.
    Clean v3 databases use arm_batch_stock_v1 and arm_batch_stage_v1 alone.
    """
    day = today.isoformat() if hasattr(today, 'isoformat') else str(today)
    ensure_stock_guard(db)
    db.execute("""CREATE TABLE IF NOT EXISTS arm_batch_stock_v1 (
        batch_id TEXT PRIMARY KEY NOT NULL REFERENCES batches(id),
        weight_nkg INTEGER NOT NULL CHECK(typeof(weight_nkg)='integer' AND weight_nkg>=0),
        fetched_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS arm_batch_stage_v1 (
        stage_id TEXT NOT NULL REFERENCES production_stages(id),
        batch_id TEXT NOT NULL REFERENCES batches(id),
        PRIMARY KEY(stage_id,batch_id))""")
    db.execute("""CREATE INDEX IF NOT EXISTS arm_batch_stage_by_batch_v1
        ON arm_batch_stage_v1(batch_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS arm_batch_day_v1 (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        production_day TEXT NOT NULL)""")
    state = db.execute("SELECT production_day FROM arm_batch_day_v1 WHERE singleton=1").fetchone()
    if state is None:
        # Legacy stock is split by stage and sometimes by warehouse cell.
        # Aggregate cells WITHIN a stage, never SUM the same UID across stages.
        # If differing old snapshots exist, prefer the latest fetch timestamp,
        # breaking timestamp ties by stable stage UID rather than summing.
        last_seen = None
        candidates = {}
        legacy_rows = db.execute("""SELECT stage_id,batch_id,SUM(weight_nkg) AS total,
                                        MAX(fetched_at) AS fetched_at
                FROM stock_balances GROUP BY stage_id,batch_id
                ORDER BY fetched_at,stage_id""") if has_legacy_table(db, "stock_balances") else ()
        for row in legacy_rows:
            db.execute("INSERT OR IGNORE INTO arm_batch_stage_v1 VALUES(?,?)",
                       (row['stage_id'], row['batch_id']))
            candidate = (row['fetched_at'], row['stage_id'], row['total'])
            if (row['batch_id'] not in candidates or
                    candidate[:2] > candidates[row['batch_id']][:2]):
                candidates[row['batch_id']] = candidate
            if last_seen is None or row['fetched_at'][:10] > last_seen:
                last_seen = row['fetched_at'][:10]
        for batch_uid, (fetched, _stage, weight) in candidates.items():
            db.execute("""INSERT OR IGNORE INTO arm_batch_stock_v1
                (batch_id,weight_nkg,fetched_at) VALUES(?,?,?)""",
                (batch_uid,weight,fetched))
        # At first deployment, do not resurrect yesterday's legacy stock.
        # Today's seeded demo and already-fetched 1C stocks remain available.
        first_day = min(day,last_seen or day)
        db.execute("INSERT INTO arm_batch_day_v1 VALUES(1,?)", (first_day,))
        state = {'production_day': first_day}
    if state['production_day'] != day:
        invalidate_stock_revision(db)
        db.execute("UPDATE arm_batch_stock_v1 SET weight_nkg=0, fetched_at=?", (day,))
        db.execute("DELETE FROM arm_batch_stage_v1")
        # A legacy table is retained for migration/history only; neutralize
        # yesterday's values so no other code treats them as current stock.
        if has_legacy_table(db, "stock_balances"):
            db.execute("UPDATE stock_balances SET weight_nkg=0, fetched_at=?", (day,))
        db.execute("UPDATE arm_batch_day_v1 SET production_day=? WHERE singleton=1", (day,))


def sync_scales(db, scales):
    active={s['id'] for s in scales}
    for row in db.execute('SELECT id FROM scales WHERE active=1').fetchall():
        if row['id'] not in active:
            db.execute('UPDATE scales SET active=0 WHERE id=?',(row['id'],))
    for s in scales:
        db.execute('''INSERT INTO scales VALUES(?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET
                      name=excluded.name,color=excluded.color,source=excluded.source,active=1
                      WHERE name!=excluded.name OR color!=excluded.color OR source!=excluded.source OR active!=1''',
                   (s['id'],s['name'],s['color'],s['source']))


def input_nomenclature_id(db, stage_id, name, selected_uid=None):
    """Resolve raw input by validated UID, not an ambiguous display name.

    Legacy/demo callers without UID still use the former name-based lookup;
    an ambiguous legacy name fails closed instead of silently choosing a UID.
    """
    table = db.execute("""SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='stage_materials'""").fetchone()
    if selected_uid is not None:
        if table and db.execute("""SELECT 1 FROM stage_materials m
            JOIN nomenclature n ON n.id=m.nomenclature_id
            WHERE m.stage_id=? AND n.id=? AND n.name=?
                  AND n.active=1 AND n.kind='raw'""",
                  (stage_id,selected_uid,name)).fetchone():
            return selected_uid, True
        if selected_uid == raw_id(name):
            # In demo mode an item is not listed in stage_materials.
            # Do not let a stale synthetic UID bypass a real 1C binding.
            bound = table and db.execute("""SELECT 1 FROM stage_materials m
                JOIN nomenclature n ON n.id=m.nomenclature_id
                WHERE m.stage_id=? AND n.name=? AND n.kind='raw'""",
                (stage_id,name)).fetchone()
            if not bound:
                return selected_uid, False
        raise ValueError('UID номенклатуры отсутствует в ассортименте выбранного этапа.')
    if table:
        rows = db.execute("""SELECT m.nomenclature_id FROM stage_materials m
            JOIN nomenclature n ON n.id=m.nomenclature_id
            WHERE m.stage_id=? AND n.name=? AND n.kind='raw'
            ORDER BY m.nomenclature_id""", (stage_id,name)).fetchall()
        if len(rows)>1:
            raise ValueError('Несколько UID сырья с одинаковым наименованием на этапе.')
        if rows:
            return rows[0]['nomenclature_id'], True
    return raw_id(name), False


def validate_reference(db, r):
    if not db.execute('SELECT 1 FROM production_stages WHERE id=? AND active=1',(r['stage'],)).fetchone():
        raise ValueError('Выбранный этап отсутствует в локальном справочнике.')
    if r['kind']=='out':
        if not db.execute("""SELECT 1 FROM stage_products p JOIN nomenclature n ON n.id=p.nomenclature_id
                             WHERE p.stage_id=? AND n.id=? AND n.name=? AND n.active=1 AND n.kind='product'""",
                          (r['stage'],r['item'],r['name'])).fetchone():
            raise ValueError('Продукция отсутствует в ассортименте выбранного этапа.')
        return
    nid,bound=input_nomenclature_id(db,r['stage'],r['name'],r.get('materialUID'))
    if r['item']!=r['party']:
        raise ValueError('Некорректный идентификатор партии сырья.')
    # Stock availability is scoped by production stage and batch, never by
    # the warehouse/cell filter removed from the operator interface.
    available=db.execute('''SELECT s.batch_id,s.weight_nkg FROM arm_batch_stock_v1 s
             JOIN arm_batch_stage_v1 m ON m.batch_id=s.batch_id
             JOIN batches b ON b.id=s.batch_id JOIN nomenclature n ON n.id=b.nomenclature_id
             WHERE n.id=? AND n.active=1 AND b.number=? AND m.stage_id=?
                   AND (? IS NULL OR b.id=?) AND s.weight_nkg>0
             LIMIT 1''',(nid,r['party'],r['stage'],
                         r.get('batchUID'),r.get('batchUID'))).fetchone()
    if not available:
        raise ValueError('Партия отсутствует в остатках выбранного этапа.')
    if stock_dirty(db, available['batch_id']):
        raise ValueError('Остаток партии не подтверждён 1С. Дождитесь обновления сырья.')
    # The same UID may be weighed by another stage on this production day.
    # Do not let a second stage overspend that shared balance.
    pending = db.execute("""SELECT COALESCE(SUM(w.weight_nkg),0) FROM weighings w
        JOIN arm_outbox_v1 o ON o.operation_id=w.id AND o.entity_id=w.id
             AND o.action='create'
        WHERE w.batch_id=? AND w.production_day=? AND w.kind='in' AND w.deleted=0
          AND COALESCE(o.error_code,'')!='apply_error'
          AND (o.state!='synced' OR o.synced_at IS NULL)""",
        (available['batch_id'],r['day'])).fetchone()[0]
    if nkg(r['weight_kg']) > available['weight_nkg'] - pending:
        raise ValueError('Вес превышает расчётный остаток партии с учётом неподтверждённых взвешиваний.')
    if r['locations'] and is_clean_schema(db):
        raise ValueError('Места хранения не поддерживаются в новой схеме; обновите клиента АРМ.')
    if r['locations']:
        # Old clients and stored operations may still carry historical locations.
        # Validate supplied legacy references without requiring them for new writes.
        cells={(row[0],row[1]) for row in db.execute('''SELECT w.name,c.name FROM stock_balances s
             JOIN batches b ON b.id=s.batch_id JOIN nomenclature n ON n.id=b.nomenclature_id
             JOIN warehouse_cells c ON c.id=s.cell_id JOIN warehouses w ON w.id=c.warehouse_id
             WHERE n.id=? AND n.active=1 AND b.number=? AND s.stage_id=?''',
             (nid,r['party'],r['stage']))}
        if not all((loc['warehouse'],loc['cell']) in cells for loc in r['locations']):
            raise ValueError('Места хранения отсутствуют в локальных остатках партии.')
    if bound:
        # PartOptions from 1C have stable IDs; only multiple choices require
        # an explicit part for each place. No guessing based on legacy names.
        options={row['part_id'] for row in db.execute("""SELECT part_id FROM arm_part_options_v1
                       WHERE nomenclature_id=?""",(nid,))}
    else:
        options={row['name'] for row in db.execute("""SELECT name FROM nomenclature_parts
                       WHERE nomenclature_id=?""",(nid,))} if has_legacy_table(db, "nomenclature_parts") else set()
    if len(options)>1:
        if len(r['parts'])!=r['places'] or not all(p in options for p in r['parts']):
            raise ValueError('Укажите допустимую часть для каждого места сырья.')
    elif r['parts']:
        raise ValueError('Для этого сырья части не используются.')


def insert_record(db, r, deleted=0, *, historical=False):
    # Preserve historical names even when a current catalog uses different labels.
    db.execute('INSERT INTO production_stages(id,name,daily,position,active) VALUES(?,?,0,0,0) ON CONFLICT(id) DO NOTHING',
               (r['stage'],r['stage']))
    uid = input_nomenclature_id(db,r['stage'],r['name'],r.get('materialUID'))[0] if r['kind']=='in' else r['item']
    nid=ensure_nomenclature(db,uid,r['name'],
                            'raw' if r['kind']=='in' else 'product')
    # The validated 1C UID must be the exact foreign-key target. Never
    # create a second batch just because a visible label matches.
    bid=r.get('batchUID') if r['kind']=='in' and r.get('batchUID') else ensure_batch(db,nid,r['party'])
    if historical:
        db.execute('INSERT INTO scales VALUES(?,?,?,?,0) ON CONFLICT(id) DO NOTHING',
                   (r['scale'],r['scale_name'],r['scale_color'],r['source']))
    else:
        db.execute('''INSERT INTO scales VALUES(?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET
                      name=excluded.name,color=excluded.color,source=excluded.source,active=1''',
                   (r['scale'],r['scale_name'],r['scale_color'],r['source']))
    db.execute('''INSERT INTO weighings(id,kind,stage_id,nomenclature_id,batch_id,item,name_snapshot,party_snapshot,
                   scale_id,scale_name,scale_color,source,weight_nkg,places,production_day,request_day,local_time,
                   created_at,observed_at,stable,overload,reference_origin,deleted)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
               (r['id'],r['kind'],r['stage'],nid,bid,r['item'],r['name'],r['party'],r['scale'],r['scale_name'],
                r['scale_color'],r['source'],nkg(r['weight_kg']),r['places'],r['production_day'],r['day'],r['time'],
                r['created_at'],r['observed_at'],r['stable'],r['overload'],r['reference_origin'],deleted))
    part_names=[]
    has_refs=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_weighing_part_uid_v1'").fetchone()
    for i,part in enumerate(r['parts'],1):
        option=db.execute("""SELECT name FROM arm_part_options_v1
            WHERE nomenclature_id=? AND part_id=?""",(nid,part)).fetchone() if has_refs else None
        label=option['name'] if option else part
        part_names.append(label)
        db.execute('INSERT INTO weighing_parts VALUES(?,?,?)',(r['id'],i,label))
        if option:
            db.execute("""INSERT INTO arm_weighing_part_uid_v1(weighing_id,place_no,part_id)
                VALUES(?,?,?)""",(r['id'],i,part))
    if part_names!=r['parts']:
        r['part_ids']=list(r['parts'])
        r['parts']=part_names
    if r['kind']=='out' and r.get('barcode'):
        ensure_product_marking(db)
        db.execute("""INSERT INTO arm_product_marking_v1
            (weighing_id,gtin,batch_number,barcode,barcode_data) VALUES(?,?,?,?,?)""",
            (r['id'],r['gtin'],r['party'],r['barcode'],r['barcodeData']))
    # Save the two optional label sources as of the weighing transaction.
    # Do NOT add these UI-specific attributes to the 1C JSON outbox payload.
    ensure_label_context(db)
    stage_name=db.execute("SELECT name FROM production_stages WHERE id=?",
                          (r["stage"],)).fetchone()
    full_name=db.execute("SELECT full_name FROM nomenclature WHERE id=?",
                         (nid,)).fetchone()
    db.execute("""INSERT INTO arm_label_context_v1
        (weighing_id,stage_name,full_name) VALUES(?,?,?)""",
        (r["id"], stage_name["name"] if stage_name else r["stage"],
         (full_name["full_name"] if full_name else "") or r["name"]))
    if r['locations'] and is_clean_schema(db):
        raise ValueError('Места хранения не поддерживаются после полного сброса.')
    for i,loc in enumerate(r['locations'],1):
        cid=ensure_cell(db,loc['warehouse'],loc['cell'])
        db.execute('INSERT INTO weighing_locations VALUES(?,?,?,?,?)',(r['id'],i,cid,loc['warehouse'],loc['cell']))


def record_from_row(db, row):
    r={k:row[k] for k in ('id','kind','item','places','production_day','created_at','observed_at','scale_name','scale_color','source','reference_origin')}
    r.update(stage=row['stage_id'],name=row['name_snapshot'],party=row['party_snapshot'],scale=row['scale_id'],
             weight_kg=kg(row['weight_nkg']),day=row['request_day'],time=row['local_time'],
             stable=None if row['stable'] is None else bool(row['stable']),
             overload=None if row['overload'] is None else bool(row['overload']))
    r['parts']=[p[0] for p in db.execute('SELECT part FROM weighing_parts WHERE weighing_id=? ORDER BY place_no',(row['id'],))]
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_weighing_part_uid_v1'").fetchone():
        refs=[p[0] for p in db.execute("""SELECT part_id FROM arm_weighing_part_uid_v1
            WHERE weighing_id=? ORDER BY place_no""",(row['id'],))]
        if refs:
            r['part_ids']=refs
    r['locations']=[{'warehouse':l[0],'cell':l[1]} for l in db.execute(
        'SELECT warehouse_snapshot,cell_snapshot FROM weighing_locations WHERE weighing_id=? ORDER BY position',
        (row['id'],))] if has_legacy_table(db, "weighing_locations") else []
    if row['kind']=='out' and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_product_marking_v1'").fetchone():
        marking=db.execute("""SELECT gtin,barcode,barcode_data
            FROM arm_product_marking_v1 WHERE weighing_id=?""",(row['id'],)).fetchone()
        if marking:
            r.update(gtin=marking['gtin'],barcode=marking['barcode'],
                     barcodeData=marking['barcode_data'])
    return r


def initialize(db,today):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version == 3:
        for name in LEGACY_TABLES:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
                raise sqlite3.DatabaseError("Legacy table in clean v3 database: " + name)
        ensure_shared_batch_stock(db,today)
        ensure_product_marking(db)
        ensure_label_context(db)
        return
    legacy=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_journal_v1'").fetchone()
    if version==2 and not legacy:
        # Older installations kept a presentation code in production_stages.
        # Remove it without changing stage IDs or weighing references.
        columns={row['name'] for row in db.execute('PRAGMA table_info(production_stages)')}
        if 'code' in columns:
            db.execute('ALTER TABLE production_stages DROP COLUMN code')
        batch_columns={row['name'] for row in db.execute('PRAGMA table_info(batches)')}
        if 'description' not in batch_columns:
            db.execute("ALTER TABLE batches ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        nomenclature_columns={row['name'] for row in db.execute('PRAGMA table_info(nomenclature)')}
        if 'full_name' not in nomenclature_columns:
            db.execute("ALTER TABLE nomenclature ADD COLUMN full_name TEXT NOT NULL DEFAULT ''")
            db.execute("UPDATE nomenclature SET full_name=name WHERE kind='product'")
        if 'gtin' not in nomenclature_columns:
            db.execute("ALTER TABLE nomenclature ADD COLUMN gtin TEXT NOT NULL DEFAULT ''")
        ensure_shared_batch_stock(db,today)
        ensure_product_marking(db)
        ensure_label_context(db)
        return
    if version!=0:
        raise sqlite3.DatabaseError('Unsupported schema version or legacy writer detected')
    for sql in DDL:
        db.execute(sql)
    seed_catalog(db,today)
    ensure_label_context(db)
    if legacy:
        try:
            for row in db.execute('SELECT * FROM arm_journal_v1 ORDER BY rowid'):
                r=json.loads(row['record_json'])
                if r['id']!=row['id'] or r['production_day']!=row['production_day']:
                    raise ValueError('Legacy row key mismatch')
                insert_record(db,r,row['deleted'],historical=True)
                actual=db.execute('SELECT * FROM weighings WHERE id=?',(r['id'],)).fetchone()
                if record_from_row(db,actual)!=r or actual['deleted']!=row['deleted']:
                    raise ValueError('Legacy record did not round-trip')
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
            raise sqlite3.DatabaseError('Legacy journal migration rejected') from exc
        if db.execute('SELECT COUNT(*) FROM arm_journal_v1').fetchone()[0]!=db.execute('SELECT COUNT(*) FROM weighings').fetchone()[0]:
            raise sqlite3.DatabaseError('Migration row count mismatch')
        db.execute('DROP TABLE arm_journal_v1')
    ensure_shared_batch_stock(db,today)
    ensure_product_marking(db)
    ensure_label_context(db)
    if db.execute('PRAGMA foreign_key_check').fetchone():
        raise sqlite3.IntegrityError('Relational migration foreign key check failed')
    db.execute('PRAGMA user_version=2')


def catalog(db):
    stages=[dict(r) for r in db.execute('SELECT id,name,daily FROM production_stages WHERE active=1 ORDER BY position,id')]
    for s in stages: s['daily']=bool(s['daily'])
    stock=[]
    # One row per (stage, batch UID) for the UI, one authoritative batch
    # balance shared by all stages. Never multiply weights by stage/cell count.
    for r in db.execute('''SELECT m.stage_id AS stage, b.id AS batchUID,
                                  n.id AS materialUID, n.name,b.number AS party,
                                  s.weight_nkg,b.batch_date AS partyDate,
                                  b.description AS partyDescription
                           FROM arm_batch_stage_v1 m
                           JOIN arm_batch_stock_v1 s ON s.batch_id=m.batch_id
                           JOIN batches b ON b.id=s.batch_id
                           JOIN nomenclature n ON n.id=b.nomenclature_id
                           JOIN production_stages p ON p.id=m.stage_id
                           WHERE n.active=1 AND p.active=1
                           ORDER BY m.stage_id,n.name,b.number,b.id'''):
        d=dict(r)
        d['id']=key('stage-stock',d['stage'],d['batchUID'])
        d['balance']=kg(d.pop('weight_nkg'))
        if stock_dirty(db, d['batchUID']):
            d['balance']='0'
            d['stock_unverified']=True
        stock.append(d)
    materials={s['id']:[] for s in stages}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage_materials'").fetchone():
        for r in db.execute("""SELECT m.stage_id,n.id,n.name FROM stage_materials m
                               JOIN nomenclature n ON n.id=m.nomenclature_id
                               JOIN production_stages s ON s.id=m.stage_id
                               WHERE n.active=1 AND s.active=1
                               ORDER BY m.stage_id,n.name,n.id"""):
            entry=dict(r)
            materials[entry.pop('stage_id')].append(entry)
    products={s['id']:[] for s in stages}
    for r in db.execute('''SELECT p.stage_id,n.id,n.name,p.priority,
                                  n.full_name AS fullName,n.gtin FROM stage_products p
                           JOIN nomenclature n ON n.id=p.nomenclature_id JOIN production_stages s ON s.id=p.stage_id
                           WHERE n.active=1 AND s.active=1 ORDER BY p.stage_id,p.priority,n.id'''):
        d=dict(r);products[d.pop('stage_id')].append(d)
    parts={}
    part_options_by_uid={}
    if has_legacy_table(db, "nomenclature_parts"):
        for r in db.execute('''SELECT n.name,p.name AS part FROM nomenclature_parts p
                               JOIN nomenclature n ON n.id=p.nomenclature_id WHERE n.active=1 ORDER BY n.id,p.position'''):
            by_name=parts.setdefault(r['name'],[])
            if r['part'] not in by_name:
                by_name.append(r['part'])
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_part_options_v1'").fetchone():
        for r in db.execute("""SELECT a.nomenclature_id,a.part_id,a.name,a.priority
            FROM arm_part_options_v1 a JOIN nomenclature n ON n.id=a.nomenclature_id
            WHERE n.active=1 ORDER BY a.nomenclature_id,a.priority,a.part_id"""):
            part_options_by_uid.setdefault(r['nomenclature_id'],[]).append({
                'id':r['part_id'],'name':r['name'],'priority':r['priority']})
    return {'stages':stages,'stock':stock,'materials':materials,
            'products':products,'materialParts':parts,
            'materialPartOptionsByUID':part_options_by_uid,'origin':'local_catalog'}
