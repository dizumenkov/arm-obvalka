"""Durable local journal, in the same transaction/database as the outbox."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
from uuid import uuid4
from uuid import UUID, NAMESPACE_URL, uuid5

from arm_outbox import Outbox, utc_now
from arm_relational import initialize, insert_record, record_from_row, catalog, sync_scales, validate_reference, ensure_shared_batch_stock
from arm_stages import production_day
from arm_product_marking import make_marking, MarkingError

# Current catalog uses local identifiers, not verified 1C references.
# The future synchronizer MUST NOT dispatch this destination.
DESTINATION = 'local:unbound'


class JournalError(ValueError):
    pass


class JournalConflict(JournalError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def uuid_text(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise JournalError('Некорректный UUID операции.') from exc


def string(value, maximum=256):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise JournalError('Некорректные реквизиты взвешивания.')
    return value.strip()


def mass(value):
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        d = Decimal(value)
        if not d.is_finite() or not 0 < d <= Decimal('1000000000') or d.as_tuple().exponent < -9:
            raise ValueError
        return format(d.normalize(), 'f')
    except (InvalidOperation, ValueError) as exc:
        raise JournalError('Вес должен быть положительным десятичным числом.') from exc


def validate_request(value):
    required = {'id', 'kind', 'stage', 'item', 'name', 'party', 'scale', 'weight_kg', 'places', 'parts', 'day'}
    # locations is optional for new weighings. Preserve the legacy field when
    # replaying old UUIDs or migrating historical records, without changing hashes.
    # New 1C clients identify source material and batch by UID; legacy
    # requests without UIDs remain byte-for-byte compatible for UUID replay.
    allowed_optional = {'locations', 'materialUID', 'batchUID'}
    if (not isinstance(value, dict) or not required <= set(value)
            or set(value) - required - allowed_optional
            or ('materialUID' in value) != ('batchUID' in value)):
        raise JournalError('Неполные или неизвестные поля взвешивания.')
    r = {k: string(value[k]) for k in ('kind','stage','item','name','party','scale','day')}
    r['id'] = uuid_text(value['id'])
    r['weight_kg'] = mass(value['weight_kg'])
    if r['kind'] not in ('in','out'):
        raise JournalError('Некорректное направление взвешивания.')
    if 'materialUID' in value:
        if r['kind'] != 'in':
            raise JournalError('UID партии и сырья допустимы только для входного взвешивания.')
        r['materialUID'] = string(value['materialUID'],128)
        r['batchUID'] = string(value['batchUID'],128)
    locations, places, parts = value.get('locations', []), value['places'], value['parts']
    if not isinstance(locations, list) or len(locations) > 128 or not isinstance(parts, list) or len(parts) > 99:
        raise JournalError('Некорректные ячейки или части.')
    clean_locations = []
    for loc in locations:
        if not isinstance(loc, dict) or set(loc) != {'warehouse','cell'}:
            raise JournalError('Некорректная ячейка.')
        clean_locations.append({k:string(loc[k]) for k in ('warehouse','cell')})
    if len({(l['warehouse'],l['cell']) for l in clean_locations}) != len(clean_locations):
        raise JournalError('Повторяющиеся ячейки.')
    if r['kind'] == 'in':
        if type(places) is not int or not 1 <= places <= 99:
            raise JournalError('Укажите количество мест от 1 до 99.')
        if parts and len(parts) != places:
            raise JournalError('Укажите части для всех мест.')
        parts = [string(p,80) for p in parts]
    elif places is not None or parts or locations:
        raise JournalError('Выход ГП не содержит мест, частей и мест хранения сырья.')
    r.update(locations=clean_locations, places=places, parts=parts)
    return r


def capture_weight(request_data, scale, runtime):
    """Use server-side snapshot, never a browser-supplied physical mass alone."""
    expected = request_data['weight_kg']
    if scale['source'] == 'demo':
        if Decimal(expected).as_tuple().exponent < -3:
            raise JournalError('Ручной ввод: не более трёх знаков после запятой.')
        return {'weight_kg':expected, 'observed_at':None, 'stable':None, 'overload':None}
    sample = runtime.get(scale)
    if (sample.get('ok') is not True or sample.get('stable') is not True
            or sample.get('freshness') != 'current' or sample.get('overload') is True
            or not isinstance(sample.get('valid_for_ms'), (int,float)) or sample['valid_for_ms'] <= 0
            or not sample.get('observed_at')):
        raise JournalConflict('Нет актуального стабильного веса. Повторите взвешивание.')
    try:
        actual = mass(sample.get('weight_kg'))
    except JournalError as exc:
        raise JournalConflict('Вес должен быть положительным. Повторите взвешивание.') from exc
    stability = scale.get('stabilization') or {}
    tolerance = (Decimal(stability.get('tolerance_g', 0)) / 1000
                 if stability.get('mode') in ('software', 'combined') else Decimal(0))
    if abs(Decimal(actual) - Decimal(expected)) > tolerance:
        raise JournalConflict('Вес изменился. Проверьте показание и повторите взвешивание.')
    return {'weight_kg':actual, 'observed_at':sample['observed_at'], 'stable':True, 'overload':sample.get('overload')}


def error_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS arm_weighing_error_v1 (
        operation_id TEXT PRIMARY KEY REFERENCES arm_outbox_v1(operation_id),
        entity_id TEXT NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
        description TEXT NOT NULL, event_id TEXT NOT NULL, created_at TEXT NOT NULL)""")


def reject_operation(outbox, wire, token, description):
    with outbox._transaction() as db:
        error_table(db)
        row = db.execute("""SELECT w.* FROM weighings w JOIN arm_outbox_v1 o
            ON o.entity_id=w.id WHERE o.operation_id=? AND o.entity_id=? AND o.action=?
            AND o.state='uncertain' AND o.attempt_token=?""",
            (wire["OperationUID"], wire["EntityUID"], wire["Action"], token)).fetchone()
        if row is None:
            return False
        db.execute("""INSERT OR REPLACE INTO arm_weighing_error_v1 VALUES(?,?,?,?,?)""",
                   (wire["OperationUID"], row["id"], description, str(uuid4()), utc_now()))
        db.execute("""UPDATE arm_outbox_v1 SET state='conflict',error_code='apply_error',
            attempt_token=NULL WHERE operation_id=?""", (wire["OperationUID"],))
        db.execute("UPDATE arm_export_v1 SET lease_until=0,next_type='ApplyOperation',last_at=NULL WHERE operation_id=?",
                   (wire["OperationUID"],))
        logging.getLogger(__name__).warning("1C ERROR: %r | %s | %s | %s | %s kg",
            description, row["name_snapshot"], row["party_snapshot"], row["kind"],
            Decimal(row["weight_nkg"])/Decimal(1000000000))
        return True


class JournalStore:
    def __init__(self, path, *, busy_timeout_ms=5000, clock=None,
                 production_day_start="00:00:00", production_timezone=None):
        self.outbox = Outbox(path,busy_timeout_ms=busy_timeout_ms)
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.production_day_start = production_day_start
        self.production_timezone = production_timezone
        with self.outbox._transaction() as db:
            initialize(db,self._day())
            error_table(db)
            db.execute("""CREATE TABLE IF NOT EXISTS arm_capture_cancel_v1 (
                operation_id TEXT PRIMARY KEY NOT NULL, cancelled_at TEXT NOT NULL)""")

    def _day(self, now=None):
        return production_day(now or self.clock(), self.production_day_start,
                              self.production_timezone)

    def _operation(self, db, operation_id):
        return db.execute('SELECT * FROM arm_outbox_v1 WHERE operation_id=?',(operation_id,)).fetchone()

    def _append(self, db, op_id, entity_id, action, payload, created):
        db.execute('''INSERT INTO arm_outbox_v1(operation_id,destination,entity_id,action,payload_json,created_at)
                   VALUES(?,?,?,?,?,?)''',(op_id,DESTINATION,entity_id,action,canonical(payload),created))

    @staticmethod
    def _delivery(db, entity_id):
        rows = db.execute('SELECT state,synced_at FROM arm_outbox_v1 WHERE destination=? AND entity_id=?',(DESTINATION,entity_id)).fetchall()
        if rows and all(r['state']=='synced' and r['synced_at'] for r in rows):
            return 'synced'
        if any(r['state']=='conflict' for r in rows): return 'conflict'
        if any(r['state']=='uncertain' for r in rows): return 'uncertain'
        return 'pending'

    def _cleanup(self, db, today, enabled, days):
        if not enabled: return 0
        cutoff = (today-timedelta(days=days-1)).isoformat()
        result = db.execute('''DELETE FROM weighings WHERE production_day < ?
            AND EXISTS (SELECT 1 FROM arm_outbox_v1 o WHERE o.destination=? AND o.operation_id=weighings.id
                        AND o.entity_id=weighings.id AND o.action='create' AND o.state='synced' AND o.synced_at IS NOT NULL)
            AND NOT EXISTS (SELECT 1 FROM arm_outbox_v1 o WHERE o.destination=? AND o.entity_id=weighings.id
                            AND (o.state!='synced' OR o.synced_at IS NULL) AND COALESCE(o.error_code,'') NOT IN ('superseded_by_delete','discarded_apply_error'))''',(cutoff,DESTINATION,DESTINATION))
        return result.rowcount

    def create(self, value, scale_lookup, runtime, *, marking_rules=None):
        r = validate_request(value)
        digest = hashlib.sha256(canonical(r).encode('utf-8')).hexdigest()
        with self.outbox._transaction() as db:
            ensure_shared_batch_stock(db,self._day())
            existing = self._operation(db,r['id'])
            if existing:
                p = json.loads(existing['payload_json'])
                if existing['action']!='create' or existing['destination']!=DESTINATION or p.get('request_hash')!=digest:
                    raise JournalConflict('UUID уже использован с другими реквизитами.')
                return {'id':r['id'],'replayed':True,'record':p['record']}
            if db.execute("SELECT 1 FROM arm_capture_cancel_v1 WHERE operation_id=?", (r['id'],)).fetchone():
                raise JournalConflict('Операция была отменена. Выполните новое взвешивание.')
            scale = scale_lookup(r['scale'])
            if scale is None: raise JournalConflict('Выбранные весы не найдены.')
            sample = capture_weight(r,scale,runtime)
            # Check stock against the mass that will actually be committed, not
            # the earlier browser reading used for the idempotency hash.
            try:
                validate_reference(db, {**r, 'weight_kg': sample['weight_kg']})
            except ValueError as exc:
                raise JournalConflict(str(exc)) from exc
            now = self.clock()
            created = now.astimezone(timezone.utc).isoformat(timespec='microseconds')
            if r['day'] != self._day(now).isoformat():
                raise JournalConflict('Производственный день изменился. Обновите журнал и повторите взвешивание.')
            record = dict(r)
            record.update(sample, production_day=self._day(now).isoformat(),time=now.strftime('%H:%M:%S'),created_at=created,
                          scale_name=scale['name'],scale_color=scale['color'],source=scale['source'],reference_origin='local_catalog')
            if r['kind']=='out':
                # GTIN is from the current 1C GetStages product catalog, never
                # from browser POST. Legacy/demo products with no GTIN retain
                # the old fallback batch number but cannot produce a GS1 label.
                product=db.execute("""SELECT n.gtin FROM stage_products p
                    JOIN nomenclature n ON n.id=p.nomenclature_id
                    WHERE p.stage_id=? AND p.nomenclature_id=?""",
                    (r['stage'],r['item'])).fetchone()
                gtin=product['gtin'] if product else ''
                if gtin:
                    try:
                        marking=make_marking(gtin,record['production_day'],
                                            record['weight_kg'],marking_rules)
                    except MarkingError as exc:
                        raise JournalConflict(str(exc)) from exc
                    record.update(party=marking['batchNumber'],
                                  gtin=marking['gtin'],barcode=marking['barcode'],
                                  barcodeData=marking['barcodeData'])
            insert_record(db,record)
            self._append(db,r['id'],r['id'],'create',{'request_hash':digest,'record':record},created)
            return {'id':r['id'],'replayed':False,'record':record}

    def retry_error(self, entity_id):
        entity_id = uuid_text(entity_id)
        with self.outbox._transaction() as db:
            row = db.execute("""SELECT e.operation_id,o.action FROM arm_weighing_error_v1 e
                JOIN arm_outbox_v1 o ON o.operation_id=e.operation_id
                WHERE e.entity_id=? AND o.state='conflict' AND o.error_code='apply_error'""",
                (entity_id,)).fetchone()
            if row is None:
                raise JournalConflict('Нет операции с ошибкой для возврата в работу.')
            db.execute("""UPDATE arm_outbox_v1 SET state='pending',error_code=NULL,attempt_token=NULL
                WHERE operation_id=?""", (row["operation_id"],))
            db.execute("""UPDATE arm_export_v1 SET next_type='ApplyOperation',last_at=NULL,lease_until=0
                WHERE operation_id=?""", (row["operation_id"],))
            db.execute("DELETE FROM arm_weighing_error_v1 WHERE operation_id=?", (row["operation_id"],))
            return dict(id=entity_id, action=row["action"], operation_id=row["operation_id"])

    def delete(self, entity_id):
        entity_id=uuid_text(entity_id)
        op_id=str(uuid5(NAMESPACE_URL,'arm:delete:'+entity_id))
        with self.outbox._transaction() as db:
            error = db.execute("""SELECT e.operation_id,o.action FROM arm_weighing_error_v1 e
                JOIN arm_outbox_v1 o ON o.operation_id=e.operation_id
                WHERE e.entity_id=? AND o.state='conflict' AND o.error_code='apply_error'""",
                (entity_id,)).fetchone()
            if error:
                operation_id = error["operation_id"]
                if error["action"] == "create":
                    # 1C explicitly rejected creation: discard locally, never send a delete.
                    db.execute("""UPDATE arm_outbox_v1 SET error_code='discarded_apply_error'
                        WHERE operation_id=?""", (operation_id,))
                    db.execute("UPDATE weighings SET deleted=1 WHERE id=?", (entity_id,))
                else:
                    db.execute("""UPDATE arm_outbox_v1 SET state='pending',error_code=NULL,attempt_token=NULL
                        WHERE operation_id=?""", (operation_id,))
                    db.execute("""UPDATE arm_export_v1 SET next_type='ApplyOperation',last_at=NULL,lease_until=0
                        WHERE operation_id=?""", (operation_id,))
                db.execute("DELETE FROM arm_weighing_error_v1 WHERE operation_id=?", (operation_id,))
                return dict(id=entity_id, replayed=False, action=error["action"],
                            discarded=error["action"] == "create")
            if db.execute("""SELECT 1 FROM arm_outbox_v1 WHERE entity_id=?
                AND error_code='discarded_apply_error'""", (entity_id,)).fetchone():
                return dict(id=entity_id, replayed=True, discarded=True)
            prior=self._operation(db,op_id)
            if prior:
                if prior['destination']!=DESTINATION or prior['action']!='delete' or prior['entity_id']!=entity_id:
                    raise JournalConflict('Конфликт UUID удаления.')
                return {'id':entity_id,'replayed':True}
            row=db.execute('SELECT * FROM weighings WHERE id=?',(entity_id,)).fetchone()
            if not row: raise JournalError('Взвешивание не найдено.')
            if row['production_day']!=self._day().isoformat():
                raise JournalConflict('Удалять можно только записи текущего дня.')
            self._append(db,op_id,entity_id,'delete',{'id':entity_id},utc_now())
            db.execute('UPDATE weighings SET deleted=1 WHERE id=?',(entity_id,))
            # Supersede status polling atomically with the deletion. A late
            # receipt cannot settle the old operation after its token is revoked.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_export_v1'").fetchone():
                db.execute("""UPDATE arm_outbox_v1 SET state='conflict',
                    error_code='superseded_by_delete', attempt_token=NULL
                    WHERE destination=? AND entity_id=? AND action='create'
                    AND state IN ('pending','uncertain')
                    AND operation_id IN (SELECT operation_id FROM arm_export_v1
                        WHERE next_type='GetOperationStatus')""", (DESTINATION,entity_id))
            return {'id':entity_id,'replayed':False}

    def capture_status(self, entity_id):
        """Find original committed capture even after deletion/day rollover."""
        entity_id = uuid_text(entity_id)
        with self.outbox._transaction(readonly=True) as db:
            row = self._operation(db, entity_id)
            if row is None:
                return {"id": entity_id, "committed": False}
            if row["action"] != "create" or row["entity_id"] != entity_id or row["destination"] != DESTINATION:
                raise JournalConflict("UUID не принадлежит операции взвешивания.")
            return {"id": entity_id, "committed": True,
                    "record": json.loads(row["payload_json"])["record"]}

    def cancel_capture(self, entity_id):
        """Atomically settle a rejected UUID; a delayed POST cannot revive it."""
        entity_id = uuid_text(entity_id)
        with self.outbox._transaction() as db:
            row = self._operation(db, entity_id)
            if row is not None:
                if row["action"] != "create" or row["entity_id"] != entity_id or row["destination"] != DESTINATION:
                    raise JournalConflict("UUID не принадлежит операции взвешивания.")
                return {"id": entity_id, "committed": True,
                        "record": json.loads(row["payload_json"])["record"]}
            db.execute("INSERT OR IGNORE INTO arm_capture_cancel_v1 VALUES(?,?)",
                       (entity_id, utc_now()))
            return {"id": entity_id, "committed": False, "cancelled": True}

    def get_record(self, entity_id):
        """Read an immutable saved entry for explicit reprinting (never recalculate GS1)."""
        try:
            from uuid import UUID
            UUID(entity_id)
        except (ValueError, TypeError, AttributeError):
            return None
        with self.outbox._transaction(readonly=True) as db:
            row = db.execute("SELECT * FROM weighings WHERE id=? AND deleted=0",
                             (entity_id,)).fetchone()
            if row is None:
                return None
            record = record_from_row(db, row)
            context = db.execute("""SELECT stage_name,full_name
                FROM arm_label_context_v1 WHERE weighing_id=?""", (entity_id,)).fetchone()
            if context is not None:
                record["stageName"] = context["stage_name"]
                record["fullName"] = context["full_name"]
            else:
                # Earlier installations have no immutable print-name snapshot.
                # Preserve the historic Name; stage/FullName use current catalog
                # only for this backward-compatible fallback.
                stage = db.execute("SELECT name FROM production_stages WHERE id=?",
                                   (row["stage_id"],)).fetchone()
                product = db.execute("SELECT full_name FROM nomenclature WHERE id=?",
                                     (row["nomenclature_id"],)).fetchone()
                record["stageName"] = stage["name"] if stage else row["stage_id"]
                record["fullName"] = ((product["full_name"] if product else "") or record["name"])
            return record

    def list_today(self, *, cleanup_enabled=True, retention_days=1, scales=None):
        if type(cleanup_enabled) is not bool or type(retention_days) is not int or not 1<=retention_days<=365:
            raise JournalError('Некорректные параметры очистки.')
        today=self._day()
        with self.outbox._transaction() as db:
            ensure_shared_batch_stock(db,today)
            if scales is not None:
                sync_scales(db,scales)
            removed=self._cleanup(db,today,cleanup_enabled,retention_days)
            return self.read_snapshot(db, today, removed=removed)

    def maintain_today(self, *, cleanup_enabled=True, retention_days=1, scales=None):
        """Short writer transaction; never render the full journal under it."""
        today = self._day()
        with self.outbox._transaction() as db:
            ensure_shared_batch_stock(db, today)
            if scales is not None:
                sync_scales(db, scales)
            return self._cleanup(db, today, cleanup_enabled, retention_days)

    @staticmethod
    def read_snapshot(db, today, *, removed=0):
        """Read a consistent journal/catalog snapshot from an existing transaction."""
        records=[]
        # Existing label context is immutable. Old weighings have a
        # catalog fallback but keep the saved short Name if FullName is absent.
        for row in db.execute("""SELECT w.*,
                lc.full_name AS saved_full_name,
                n.full_name AS catalog_full_name
            FROM weighings AS w
            LEFT JOIN arm_label_context_v1 AS lc ON lc.weighing_id=w.id
            LEFT JOIN nomenclature AS n ON n.id=w.nomenclature_id
            WHERE (w.production_day=? AND w.deleted=0) OR EXISTS (SELECT 1 FROM arm_weighing_error_v1 e WHERE e.entity_id=w.id)
            ORDER BY w.rowid DESC""",(today.isoformat(),)):
            record=record_from_row(db,row)
            record['fullName']=(
                row['saved_full_name'] or row['catalog_full_name'] or record['name'])
            record['batchUID']=row['batch_id']
            record['materialUID']=row['nomenclature_id']
            record['delivery']=JournalStore._delivery(db,row['id'])
            error = db.execute("""SELECT e.*,o.action FROM arm_weighing_error_v1 e
                JOIN arm_outbox_v1 o ON o.operation_id=e.operation_id WHERE e.entity_id=?""",
                (row["id"],)).fetchone()
            if error:
                record.update(action="error", delivery="error", error_description=error["description"],
                              error_event=error["event_id"], original_action=error["action"])
            records.append(record)
        pending=db.execute("SELECT COUNT(*) FROM arm_outbox_v1 WHERE destination=? AND (state!='synced' OR synced_at IS NULL) AND COALESCE(error_code,'')!='superseded_by_delete'",(DESTINATION,)).fetchone()[0]
        old=db.execute('''SELECT COUNT(*) FROM weighings j WHERE j.production_day < ? AND EXISTS
            (SELECT 1 FROM arm_outbox_v1 o WHERE o.destination=? AND o.entity_id=j.id AND (o.state!='synced' OR o.synced_at IS NULL) AND COALESCE(o.error_code,'') NOT IN ('superseded_by_delete','discarded_apply_error'))''',(today.isoformat(),DESTINATION)).fetchone()[0]
        return {'day':today.isoformat(),'records':records,'pending_operations':pending,'previous_pending':old,'cleaned':removed,'catalog':catalog(db)}
