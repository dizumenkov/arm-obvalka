"""Single-workstation background delivery of verified 1C weighing references."""
import json
import logging
from datetime import datetime, timezone
from threading import Event, Thread, Lock
from uuid import UUID, uuid4
from arm_one_c import OneCClient, OneCError
from arm_operation_receipt import accept_receipt, next_request
from arm_relational import kg
from arm_stock_guard import stock_generation
from arm_outbox import utc_now, QueueConflict
from arm_identity import WorkstationIdentity

log = logging.getLogger(__name__)


def table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS arm_export_v1 (
        operation_id TEXT PRIMARY KEY REFERENCES arm_outbox_v1(operation_id),
        base_url TEXT NOT NULL, wire TEXT NOT NULL, user_code TEXT NOT NULL,
        next_type TEXT NOT NULL DEFAULT 'ApplyOperation',
        last_at TEXT, lease_until REAL NOT NULL DEFAULT 0)""")


def uid(value):
    u = UUID(value)
    if not u.int or str(u) != value.lower():
        raise ValueError("invalid UID")
    return str(u)


def bind(db, op, identity, config):
    """Only use records whose references belong to a verified live stage."""
    w = db.execute("SELECT * FROM weighings WHERE id=?", (op["entity_id"],)).fetchone()
    if not w:
        return False
    live = db.execute("""SELECT 1 FROM arm_stage_day_v1 d JOIN arm_stage_sync_v1 s
        ON s.production_day=d.production_day WHERE d.production_day=? AND d.stage_id=?
        AND d.mode='live' AND s.last_success IS NOT NULL""",
        (w["production_day"], w["stage_id"])).fetchone()
    if not live:
        return False
    if w["kind"] == "in":
        record = json.loads(db.execute("SELECT payload_json FROM arm_outbox_v1 WHERE operation_id=?",
                                      (w["id"],)).fetchone()[0]).get("record", {})
        if record.get("batchUID") != w["batch_id"] or record.get("materialUID") != w["nomenclature_id"]:
            return False
    if op["action"] == "delete":
        prior = db.execute("SELECT wire FROM arm_export_v1 WHERE operation_id=?", (w["id"],)).fetchone()
        if not prior or json.loads(prior["wire"])["DatabaseUID"] != identity["database_id"]:
            return False
        payload = {}
    else:
        record = json.loads(op["payload_json"])["record"]
        parts = record.get("part_ids", [])
        if record.get("parts") and len(parts) != len(record["parts"]):
            return False
        payload = dict(Kind=w["kind"], Date=w["production_day"], CreatedAt=w["created_at"],
                       StageUID=uid(w["stage_id"]), NomenclatureUID=uid(w["nomenclature_id"]),
                       BatchUID=uid(w["batch_id"]), BatchNumber=w["party_snapshot"],
                       Weight=kg(w["weight_nkg"]), Places=w["places"],
                       Parts=[dict(Place=i, UID=uid(p)) for i,p in enumerate(parts,1)],
                       GTIN=record.get("gtin",""), Barcode=record.get("barcode",""))
    wire = dict(DatabaseUID=uid(identity["database_id"]), WorkstationUID=uid(identity["workstation_id"]),
                OperationUID=uid(op["operation_id"]), EntityUID=uid(op["entity_id"]),
                Action=op["action"], Payload=payload)
    db.execute("INSERT INTO arm_export_v1(operation_id,base_url,wire,user_code) VALUES(?,?,?,?)",
               (op["operation_id"], identity["base_url"], json.dumps(wire), config["user_code"]))
    return True


class ExportWorker:
    def __init__(self, store, journal_factory, materials, *, client_factory=OneCClient):
        self.store, self.journal_factory, self.materials = store, journal_factory, materials
        self.client_factory = client_factory
        self.stop = Event()
        self.tick_locks = {kind: Lock() for kind in ('ApplyOperation', 'GetOperationStatus')}

    def start(self):
        self.threads = [Thread(target=self.run, args=(kind,), name="arm-export-"+kind, daemon=True)
                        for kind in ("ApplyOperation", "GetOperationStatus")]
        for thread in self.threads:
            thread.start()

    def run(self, kind):
        while not self.stop.is_set():
            try:
                self.tick(kind)
            except Exception:
                log.warning("Weighing export failed; will retry", exc_info=True)
            self.stop.wait(1)

    def tick(self, request_kind="ApplyOperation"):
        with self.tick_locks[request_kind]:
            return self._tick(request_kind)

    def _tick(self, request_kind):
        config = self.store.load()
        c = config["one_c"]
        if not c["export_enabled"] or not c["base_url"]:
            return
        q = self.journal_factory(config).outbox
        now = datetime.now(timezone.utc)
        with q._transaction() as db:
            table(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='arm_stage_identity_v1'").fetchone():
                return
            identity = db.execute("SELECT * FROM arm_stage_identity_v1 WHERE singleton=1").fetchone()
            if not identity or identity["base_url"] != c["base_url"]:
                return
            # Also recover deletions queued before this version, or during an
            # in-flight ApplyOperation that subsequently moved to status polling.
            db.execute("""UPDATE arm_outbox_v1 AS o SET state='conflict',
                error_code='superseded_by_delete', attempt_token=NULL
                WHERE o.destination='local:unbound' AND o.action='create'
                AND o.state IN ('pending','uncertain')
                AND EXISTS (SELECT 1 FROM arm_export_v1 e WHERE e.operation_id=o.operation_id
                    AND e.next_type='GetOperationStatus')
                AND EXISTS (SELECT 1 FROM arm_outbox_v1 d WHERE d.destination=o.destination
                    AND d.entity_id=o.entity_id AND d.action='delete' AND d.seq>o.seq)""")
            candidates = db.execute("""SELECT o.* FROM arm_outbox_v1 o
                LEFT JOIN arm_export_v1 e ON e.operation_id=o.operation_id
                WHERE o.destination='local:unbound' AND o.state IN ('pending','uncertain')
                AND COALESCE(e.next_type,'ApplyOperation')=?
                AND COALESCE(e.lease_until,0)<=?
                AND NOT EXISTS (SELECT 1 FROM arm_outbox_v1 p
                    WHERE p.destination=o.destination AND p.entity_id=o.entity_id
                    AND p.seq<o.seq AND p.state!='synced'
                    AND COALESCE(p.error_code,'')!='superseded_by_delete')
                ORDER BY CASE WHEN e.last_at IS NULL THEN 0 ELSE 1 END,
                         e.last_at, o.seq""", (request_kind, now.timestamp())).fetchall()
            for op in candidates:
                row = db.execute("SELECT * FROM arm_export_v1 WHERE operation_id=?", (op["operation_id"],)).fetchone()
                if not row:
                    if op["state"] != "pending" or not bind(db, op, identity, c):
                        continue
                    row = db.execute("SELECT * FROM arm_export_v1 WHERE operation_id=?", (op["operation_id"],)).fetchone()
                wire = json.loads(row["wire"])
                if (row["base_url"] != c["base_url"] or wire["DatabaseUID"] != identity["database_id"]
                        or wire["WorkstationUID"] != identity["workstation_id"]):
                    continue
                kind = row["next_type"]
                interval = c["apply_retry_seconds"] if kind == "ApplyOperation" else c["status_retry_seconds"]
                if row["last_at"] and (now-datetime.fromisoformat(row["last_at"])).total_seconds() < interval:
                    continue
                break
            else:
                return
            token = str(uuid4())
            # Reserve the operation without changing its delivery state during GetIdentity.
            db.execute("""UPDATE arm_export_v1 SET last_at=?,lease_until=?
                WHERE operation_id=?""", (utc_now(), now.timestamp()+180, op["operation_id"]))
            db.execute("""UPDATE arm_outbox_v1 SET attempt_token=? WHERE operation_id=?""", (token,op["operation_id"]))
        response = None
        following = kind
        try:
            client = self.client_factory(c)
            station = WorkstationIdentity(self.store.directory).get()
            identity_reply = client.call("GetIdentity", {"WorkstationUID": station})
            if (station != wire["WorkstationUID"] or not identity_reply.transport_ok
                    or identity_reply.result != "OK"
                    or identity_reply.body["Data"]["DatabaseUID"] != wire["DatabaseUID"]):
                following = kind
                return
            if not self.store.load()["one_c"]["export_enabled"]:
                following = kind
                return
            with q._transaction() as db:
                # Persist uncertainty only immediately before operation I/O.
                if not db.execute("""UPDATE arm_outbox_v1 SET state='uncertain',
                    attempts=attempts+1,last_attempt_at=? WHERE operation_id=?
                    AND attempt_token=? AND state IN ('pending','uncertain')""",
                    (utc_now(),wire["OperationUID"],token)).rowcount:
                    return
                generation = stock_generation(db)
            if kind == "ApplyOperation":
                response = client.call(kind, wire, request_id=wire["OperationUID"], user=row["user_code"])
            else:
                response = client.call(kind, {k:wire[k] for k in
                    ("DatabaseUID","WorkstationUID","OperationUID","EntityUID")}, user=row["user_code"])
            if kind == "ApplyOperation" and response.kind == "json" and response.result == "ERROR":
                from arm_journal import reject_operation
                reject_operation(q, wire, token, response.body["Description"])
                return
            if kind == "ApplyOperation":
                following = next_request(response) if response.kind == "json" else kind
            elif (response.kind == "json" and isinstance(response.body.get("Data"), dict)
                  and response.body["Data"].get("OperationStatus") == "not_found"):
                following = "ApplyOperation"
            accept_receipt(q, response, wire, token, lambda: self.materials.refresh(config),
                           expected_generation=generation,
                           trust_batch=kind == "ApplyOperation" and op["attempts"] == 0,
                           database_timezone=identity_reply.body["Data"].get("Timezone") or
                           (identity["timezone"] if "timezone" in identity.keys() else None))
        except QueueConflict:
            # A delete may have revoked the token while status was in flight.
            with q._transaction() as db:
                cancelled = db.execute("SELECT 1 FROM arm_outbox_v1 WHERE operation_id=? AND error_code='superseded_by_delete'",
                                       (wire["OperationUID"],)).fetchone()
            if not cancelled:
                raise
        except OneCError as exc:
            if exc.code == "transport":
                log.debug("1C export: %s", exc.code)
            else:
                log.warning("1C export: %s", exc.code)
        finally:
            with q._transaction() as db:
                db.execute("""UPDATE arm_export_v1 SET next_type=?,last_at=?,lease_until=0
                    WHERE operation_id=? AND EXISTS (SELECT 1 FROM arm_outbox_v1
                    WHERE operation_id=? AND (attempt_token=? OR state='synced'))""",
                    (following, None if following != kind else utc_now(),wire["OperationUID"],wire["OperationUID"],token))
