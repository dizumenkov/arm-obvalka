"""Single-workstation background delivery of verified 1C weighing references."""
import json
import logging
from datetime import datetime, timezone
from threading import Event, Thread
from uuid import UUID, uuid4
from arm_one_c import OneCClient, OneCError
from arm_operation_receipt import accept_receipt, next_request
from arm_relational import kg
from arm_outbox import utc_now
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

    def start(self):
        self.thread = Thread(target=self.run, name="arm-export", daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                log.warning("Weighing export failed; will retry", exc_info=True)
            self.stop.wait(1)

    def tick(self):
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
            op = db.execute("""SELECT * FROM arm_outbox_v1 WHERE destination='local:unbound'
                AND state IN ('pending','uncertain') ORDER BY seq LIMIT 1""").fetchone()
            if not op:
                return
            row = db.execute("SELECT * FROM arm_export_v1 WHERE operation_id=?", (op["operation_id"],)).fetchone()
            if not row:
                if op["state"] != "pending" or not bind(db, op, identity, c):
                    log.warning("Export blocked: weighing has no verified 1C references")
                    return
                row = db.execute("SELECT * FROM arm_export_v1 WHERE operation_id=?", (op["operation_id"],)).fetchone()
            wire = json.loads(row["wire"])
            if (row["base_url"] != c["base_url"] or wire["DatabaseUID"] != identity["database_id"]
                    or wire["WorkstationUID"] != identity["workstation_id"]):
                return
            if row["lease_until"] > now.timestamp():
                return
            kind = row["next_type"]
            interval = c["apply_retry_seconds"] if kind == "ApplyOperation" else c["status_retry_seconds"]
            if row["last_at"] and (now-datetime.fromisoformat(row["last_at"])).total_seconds() < interval:
                return
            token = str(uuid4())
            # Persist uncertain status before network I/O; crash recovery queries status.
            db.execute("""UPDATE arm_export_v1 SET next_type='GetOperationStatus',last_at=?,lease_until=?
                WHERE operation_id=?""", (utc_now(), now.timestamp()+180, op["operation_id"]))
            db.execute("""UPDATE arm_outbox_v1 SET state='uncertain',attempt_token=?,attempts=attempts+1,
                last_attempt_at=? WHERE operation_id=?""", (token,utc_now(),op["operation_id"]))
        response = None
        following = "GetOperationStatus"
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
            if kind == "ApplyOperation":
                response = client.call(kind, wire, request_id=wire["OperationUID"], user=row["user_code"])
            else:
                response = client.call(kind, {k:wire[k] for k in
                    ("DatabaseUID","WorkstationUID","OperationUID","EntityUID")}, user=row["user_code"])
            following = next_request(response)
            accept_receipt(q, response, wire, token, lambda: self.materials.refresh(config))
        except OneCError as exc:
            log.warning("1C export: %s", exc.code)
        finally:
            with q._transaction() as db:
                db.execute("""UPDATE arm_export_v1 SET next_type=?,last_at=?,lease_until=0
                    WHERE operation_id=? AND EXISTS (SELECT 1 FROM arm_outbox_v1
                    WHERE operation_id=? AND (attempt_token=? OR state='synced'))""",
                    (following,utc_now(),wire["OperationUID"],wire["OperationUID"],token))
