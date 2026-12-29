"""Atomic GetMaterials snapshots with one global stock balance per batch UID.

Each stage response is complete for its own StageUID. A batch UID shared across
stages has one authoritative weight (never sum replicated stage balances).
All stages are validated before transaction commit. Absent batches get zero
weight, but all UID identities and historical weighings are preserved.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import UUID
import re
import sqlite3

from arm_identity import WorkstationIdentity
from arm_one_c import OneCClient, OneCError
from arm_outbox import Outbox
from arm_relational import ensure_shared_batch_stock, nkg
from arm_stock_guard import stock_generation, complete_stock_snapshot
from arm_stages import StageSynchronizer, StageSyncError, production_day


class MaterialsSyncError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _uid(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        uid = UUID(value)
        if uid.int == 0 or str(uid) != value.lower():
            raise ValueError
        return str(uid)
    except (ValueError, AttributeError, TypeError) as exc:
        raise MaterialsSyncError("invalid_material_uid") from exc


def _weight(value):
    if type(value) not in (int, float, str):
        raise MaterialsSyncError("invalid_material_weight")
    if isinstance(value, str) and not re.fullmatch(r"\d+(?:\.\d{1,9})?", value):
        raise MaterialsSyncError("invalid_material_weight")
    try:
        return nkg(str(value))
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise MaterialsSyncError("invalid_material_weight") from exc


def _date(value):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise MaterialsSyncError("invalid_batch_date") from exc


def validate_get_materials(response):
    """Parse Data.Items into (UID, [(batch UID,name,date,nkg,description)])."""
    if response.kind != "json" or not response.transport_ok or response.result != "OK":
        raise MaterialsSyncError("materials_not_ready")
    data = response.body.get("Data")
    if not isinstance(data, dict) or set(data) != {"Items"} or not isinstance(data["Items"], list):
        raise MaterialsSyncError("invalid_materials")
    if len(data["Items"]) > 10000:
        raise MaterialsSyncError("invalid_materials")
    materials, seen_materials, seen_batches = [], set(), set()
    total_batches = 0
    for item in data["Items"]:
        if not isinstance(item, dict) or set(item) != {"UID", "Batches"} or not isinstance(item["Batches"], list):
            raise MaterialsSyncError("invalid_materials")
        uid = _uid(item["UID"])
        if uid in seen_materials:
            raise MaterialsSyncError("duplicate_material")
        seen_materials.add(uid)
        lots, seen_names = [], set()
        total_batches += len(item["Batches"])
        if total_batches > 100000:
            raise MaterialsSyncError("invalid_materials")
        for batch in item["Batches"]:
            if not isinstance(batch, dict) or (not {"UID", "Name", "Date", "Weight"} <= set(batch) or set(batch) - {"UID", "Name", "Date", "Weight", "Description"}):
                raise MaterialsSyncError("invalid_batch")
            batch_uid = _uid(batch["UID"])
            if batch_uid in seen_batches:
                raise MaterialsSyncError("duplicate_batch")
            seen_batches.add(batch_uid)
            name = batch["Name"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 256:
                raise MaterialsSyncError("invalid_batch")
            name = name.strip()
            if name in seen_names:
                raise MaterialsSyncError("duplicate_batch_name")
            seen_names.add(name)
            description = batch.get("Description", "")
            if not isinstance(description, str) or len(description) > 65536:
                raise MaterialsSyncError("invalid_batch_description")
            description = description.replace("\r\n", "\n").replace("\r", "\n")
            lots.append((batch_uid, name, _date(batch["Date"]), _weight(batch["Weight"]), description))
        materials.append((uid, lots))
    return materials


class MaterialsSynchronizer:
    """Manual all-stage material snapshot sync, separate from daily GetStages."""

    def __init__(self, directory, *, clock=None, client_factory=OneCClient,
                 workstation_factory=WorkstationIdentity):
        self.directory = Path(directory)
        self.path = self.directory / "arm_outbox.sqlite3"
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.client_factory = client_factory
        self.workstation_factory = workstation_factory
        self._lock = Lock()

    def _outbox(self, config):
        if self.path.is_symlink():
            raise MaterialsSyncError("unsafe_sqlite_path")
        return Outbox(self.path, busy_timeout_ms=config["cache"]["busy_timeout_ms"])

    def needs_refresh(self):
        """Read durable stock reconciliation demand without a writer transaction."""
        if not self.path.is_file() or self.path.is_symlink():
            return False
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                             uri=True, timeout=0.1)
        try:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='arm_stock_guard_v1'").fetchone()
            return bool(exists and db.execute(
                "SELECT 1 FROM arm_stock_guard_v1 WHERE needs_refresh=1 LIMIT 1").fetchone())
        finally:
            db.close()

    @staticmethod
    def _snapshot(db, base_url, database_uid, workstation_uid, day):
        StageSynchronizer._tables(db)
        identity = StageSynchronizer._identity(db, base_url)
        if identity is None:
            raise MaterialsSyncError("identity_not_bound")
        if (identity["database_id"] != database_uid
                or identity["workstation_id"] != workstation_uid):
            raise MaterialsSyncError("database_binding_mismatch")
        completed = db.execute("""SELECT last_success FROM arm_stage_sync_v1
                                  WHERE production_day=?""", (day,)).fetchone()
        if not completed or not completed["last_success"]:
            raise MaterialsSyncError("stages_not_ready")
        stage_uids = [row["stage_id"] for row in db.execute(
            """SELECT stage_id FROM arm_stage_day_v1
               WHERE production_day=? AND mode='live' ORDER BY position,stage_id""",
            (day,))]
        allowed = {}
        for stage_uid in stage_uids:
            allowed[stage_uid] = frozenset(row["nomenclature_id"] for row in db.execute(
                "SELECT nomenclature_id FROM stage_materials WHERE stage_id=?",
                (stage_uid,)))
        return allowed, completed["last_success"]

    @staticmethod
    def _apply(db, day, now, parsed):
        """One atomic complete snapshot, with a single weight for each batch UID.

        The same UID may appear in multiple stages, but its source weight and
        identity MUST agree. Never SUM identical snapshots from two stages.
        Membership is per stage; the stock quantity is global per batch.
        """
        ensure_shared_batch_stock(db,day)
        shared = {}
        membership = {}
        for stage_uid, items in parsed.items():
            current = set()
            for material_uid, batches in items:
                for batch_uid, name, batch_day, weight, description in batches:
                    value = (material_uid,name,batch_day,weight,description)
                    if batch_uid in shared:
                        previous = shared[batch_uid]
                        if previous[0] != material_uid:
                            raise MaterialsSyncError("batch_identity_conflict")
                        if previous != value:
                            raise MaterialsSyncError("shared_batch_conflict")
                    shared[batch_uid] = value
                    current.add(batch_uid)
            membership[stage_uid] = current

        # Validate all UIDs and unique numbers before making any change. An
        # invalid stage cannot partially replace the shared stock ledger.
        for batch_uid,(material_uid,name,_batch_day,_weight,_description) in shared.items():
            existing = db.execute("SELECT nomenclature_id FROM batches WHERE id=?",
                                  (batch_uid,)).fetchone()
            if existing and existing["nomenclature_id"] != material_uid:
                raise MaterialsSyncError("batch_identity_conflict")
            duplicate = db.execute(
                "SELECT id FROM batches WHERE nomenclature_id=? AND number=?",
                (material_uid,name)).fetchone()
            if duplicate and duplicate["id"] != batch_uid:
                raise MaterialsSyncError("duplicate_batch_name")

        # GetMaterials covers every currently live stage. Omitted UID means 0
        # globally, and no longer appears as an active batch in that stage.
        db.execute("UPDATE arm_batch_stock_v1 SET weight_nkg=0,fetched_at=?", (now,))
        db.execute("DELETE FROM arm_batch_stage_v1")
        for batch_uid,(material_uid,name,batch_day,weight,description) in shared.items():
            db.execute("""INSERT INTO batches(id,nomenclature_id,number,batch_date,description)
                VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE
                SET number=excluded.number,batch_date=excluded.batch_date,
                    description=excluded.description""",
                (batch_uid,material_uid,name,batch_day,description))
            db.execute("""INSERT INTO arm_batch_stock_v1(batch_id,weight_nkg,fetched_at)
                VALUES(?,?,?) ON CONFLICT(batch_id) DO UPDATE
                SET weight_nkg=excluded.weight_nkg,fetched_at=excluded.fetched_at""",
                (batch_uid,weight,now))
        complete_stock_snapshot(db)
        for stage_uid, batch_uids in membership.items():
            for batch_uid in batch_uids:
                db.execute("INSERT INTO arm_batch_stage_v1 VALUES(?,?)",
                           (stage_uid,batch_uid))


    def refresh(self, config, *, wait=False):
        """Get current day's complete stage-scoped materials; never clear on error."""
        if not self._lock.acquire(blocking=wait):
            return {"ok": False, "code": "busy", "message": "Обновление сырья уже выполняется."}
        try:
            if not config["one_c"]["base_url"]:
                raise MaterialsSyncError("not_configured")
            workstation_uid = self.workstation_factory(self.directory).get()
            client = self.client_factory(config["one_c"])
            identity_response = client.call("GetIdentity", {"WorkstationUID": workstation_uid})
            try:
                database_uid, zone, start = StageSynchronizer._validated_identity(identity_response)
            except StageSyncError as exc:
                raise MaterialsSyncError(exc.code) from exc
            day = production_day(self.clock().astimezone(timezone.utc), start, zone).isoformat()
            with self._outbox(config)._transaction() as db:
                allowed, version = self._snapshot(
                    db, config["one_c"]["base_url"], database_uid, workstation_uid, day)

                generation = stock_generation(db)

            parsed = {}
            for stage_uid, expected in allowed.items():
                response = client.call("GetMaterials", {
                    "DatabaseUID": database_uid,
                    "WorkstationUID": workstation_uid,
                    "Date": day,
                    "StageUID": stage_uid,
                })
                items = validate_get_materials(response)
                if any(uid not in expected for uid, _ in items):
                    raise MaterialsSyncError("unknown_material")
                parsed[stage_uid] = items

            now = self.clock().astimezone(timezone.utc).isoformat()
            with self._outbox(config)._transaction() as db:
                current, current_version = self._snapshot(
                    db, config["one_c"]["base_url"], database_uid, workstation_uid, day)
                if current != allowed or version != current_version:
                    raise MaterialsSyncError("assortment_changed")
                if generation != stock_generation(db):
                    raise MaterialsSyncError("stock_changed_during_refresh")
                if production_day(self.clock().astimezone(timezone.utc), start, zone).isoformat() != day:
                    raise MaterialsSyncError("production_day_changed")
                self._apply(db, day, now, parsed)
            return {"ok": True, "day": day, "stages": len(parsed),
                    "materials": sum(len(items) for items in parsed.values()),
                    "message": "Остатки сырья обновлены из 1С."}
        except (MaterialsSyncError, StageSyncError, OneCError,
                sqlite3.Error, OSError, ValueError) as exc:
            code = getattr(exc, "code", "sync_unavailable")
            return {"ok": False, "code": code,
                    "message": "Остатки сырья не изменены: " + str(code)}
        finally:
            self._lock.release()
