"""Daily 1C production stages: durable fallback, bounded retry and safe retirement.

No outbound calls from imports or SQLite transactions. This is independent of
weighing delivery: local:unbound records are never sent to 1C here.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import logging
import sqlite3
import re

from arm_identity import WorkstationIdentity
from arm_one_c import OneCClient, OneCError
from arm_outbox import Outbox

RETRY_SECONDS = 300
RETIRE_DAYS = 30


class StageSyncError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code = code
        self.detail = detail


_STAGE_ERROR_REASONS = {
    "stages_not_ready": "1С не вернула успешный ответ GetStages.",
    "identity_not_ready": "1С не подтвердила GetIdentity.",
    "invalid_identity": "Некорректный идентификатор UUID.",
    "invalid_day_start": "Некорректное начало производственного дня.",
    "invalid_timezone_or_start": "Некорректный часовой пояс или начало дня.",
    "database_binding_mismatch": "Требуется ручная сверка идентификаторов базы и АРМ.",
    "invalid_stages": "Некорректная структура списка этапов.",
    "duplicate_stage": "Повтор UID этапа.",
    "invalid_nomenclature": "Некорректные реквизиты номенклатуры.",
    "nomenclature_identity_conflict": "Один UID используется для сырья и продукции.",
    "nomenclature_kind_conflict": "Вид номенклатуры не совпадает с сохранённым.",
    "duplicate_nomenclature": "Повтор UID номенклатуры внутри этапа.",
    "invalid_parts_options": "Некорректный список частей сырья.",
    "duplicate_part_option": "Повтор идентификатора или имени части.",
    "parts_options_conflict": "Различаются списки частей одного UID сырья.",
    "invalid_product_position": "Некорректная позиция продукции.",
    "invalid_product_metadata": "FullName или GTIN не является строкой.",
    "unsafe_sqlite_path": "Недопустимый путь к локальной базе.",
    "sync_unavailable": "Ошибка доступа к 1С или локальной базе данных.",
}


def _stage_error_reason(code):
    return _STAGE_ERROR_REASONS.get(code, "Ошибка обмена с 1С.")


def _uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value.lower() or UUID(value).int == 0:
            raise ValueError
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise StageSyncError("invalid_identity") from exc


def _boundary(start, zone):
    if not isinstance(start, str) or not re.fullmatch(r"\d{2}:\d{2}:\d{2}", start):
        raise StageSyncError("invalid_day_start")
    try:
        clock = time.fromisoformat(start)
        if clock.isoformat() != start:
            raise ValueError
        if zone:
            ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError, TypeError, KeyError) as exc:
        raise StageSyncError("invalid_timezone_or_start") from exc
    return clock


def production_day(now, start="00:00:00", zone=None):
    if now.tzinfo is None or now.utcoffset() is None:
        raise StageSyncError("naive_clock")
    boundary = _boundary(start, zone)
    local = now.astimezone(ZoneInfo(zone)) if zone else now.astimezone()
    return local.date() - timedelta(days=local.time().replace(tzinfo=None) < boundary)


def _age_seconds(value, now):
    if not value:
        return None
    try:
        earlier = datetime.fromisoformat(value)
        if earlier.utcoffset() is None:
            return None
        return max(0.0, (now - earlier).total_seconds())
    except (ValueError, TypeError, AttributeError):
        return None


class StageSynchronizer:
    """One coordinator per Flask instance; SQLite coordinates concurrent workers."""

    def __init__(self, directory, *, clock=None, client_factory=OneCClient,
                 workstation_factory=WorkstationIdentity, after_refresh=None):
        self.directory = Path(directory)
        self.path = self.directory / "arm_outbox.sqlite3"
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.client_factory = client_factory
        self.workstation_factory = workstation_factory
        self.after_refresh = after_refresh
        self._lock = Lock()
        self._worker_lock = Lock()
        self._worker_started = False
        self._stop = Event()

    def _outbox(self, config):
        if self.path.is_symlink():
            raise StageSyncError("unsafe_sqlite_path")
        return Outbox(self.path, busy_timeout_ms=config["cache"]["busy_timeout_ms"])

    @staticmethod
    def _tables(db):
        db.execute("""CREATE TABLE IF NOT EXISTS arm_stage_identity_v1 (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            base_url TEXT NOT NULL, database_id TEXT NOT NULL,
            workstation_id TEXT NOT NULL, timezone TEXT NOT NULL,
            production_day_start TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS arm_stage_sync_v1 (
            production_day TEXT PRIMARY KEY, source_day TEXT,
            last_attempt TEXT, last_success TEXT, error_code TEXT,
            attempt_token TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS arm_stage_day_v1 (
            production_day TEXT NOT NULL,
            stage_id TEXT NOT NULL REFERENCES production_stages(id),
            position INTEGER NOT NULL, daily INTEGER NOT NULL CHECK(daily IN (0,1)),
            mode TEXT NOT NULL CHECK(mode IN ('live','fallback','retained')),
            PRIMARY KEY(production_day,stage_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS arm_stage_seen_v1 (
            stage_id TEXT PRIMARY KEY REFERENCES production_stages(id),
            last_seen_day TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS stage_day_order ON arm_stage_day_v1(production_day,position)")
        db.execute("""CREATE TABLE IF NOT EXISTS stage_materials (
            stage_id TEXT NOT NULL REFERENCES production_stages(id),
            nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id),
            parts_required INTEGER NOT NULL CHECK(parts_required IN (0,1)),
            PRIMARY KEY(stage_id,nomenclature_id))""")
        # 1C part IDs replace the old demo-only nomenclature_parts table;
        # historic v2 databases retain that table until explicit reset.
        db.execute("""CREATE TABLE IF NOT EXISTS arm_part_options_v1 (
            nomenclature_id TEXT NOT NULL REFERENCES nomenclature(id),
            part_id TEXT NOT NULL, name TEXT NOT NULL,
            priority INTEGER NOT NULL CHECK(priority > 0),
            PRIMARY KEY(nomenclature_id,part_id),
            UNIQUE(nomenclature_id,name))""")
        # Snapshot part IDs separately; weighing_parts.part stays human-readable.
        db.execute("""CREATE TABLE IF NOT EXISTS arm_weighing_part_uid_v1 (
            weighing_id TEXT NOT NULL REFERENCES weighings(id) ON DELETE CASCADE,
            place_no INTEGER NOT NULL CHECK(place_no BETWEEN 1 AND 99),
            part_id TEXT NOT NULL,
            PRIMARY KEY(weighing_id,place_no))""")

    @staticmethod
    def _identity(db, base_url, *, strict=True):
        row = db.execute("SELECT * FROM arm_stage_identity_v1 WHERE singleton=1").fetchone()
        if row is None:
            return None
        if row["base_url"] != base_url:
            # Show the old local snapshot, but never bind it to a new 1C base.
            if strict:
                raise StageSyncError("database_binding_mismatch")
            return None
        return dict(row)

    def options(self, config):
        """Read the last verified 1C boundary; fallback is local configured start."""
        start = config["one_c"].get("production_day_start", "00:00:00")
        zone = None
        if self.path.exists():
            if self.path.is_symlink():
                raise StageSyncError("unsafe_sqlite_path")
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True,
                                 timeout=config["cache"]["busy_timeout_ms"]/1000)
            db.row_factory = sqlite3.Row
            try:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='arm_stage_identity_v1'").fetchone()
                identity = self._identity(db, config["one_c"]["base_url"], strict=False) if exists and config["one_c"]["base_url"] else None
                if identity is not None:
                    start, zone = identity["production_day_start"], identity["timezone"]
            finally:
                db.close()
        _boundary(start, zone)
        return {"production_day_start": start, "production_timezone": zone}

    def day(self, config, now=None):
        opts = self.options(config)
        return production_day(now or self.clock(), opts["production_day_start"],
                              opts["production_timezone"])

    @staticmethod
    def _activate(db, day):
        db.execute("""UPDATE production_stages
            SET active=CASE WHEN EXISTS(
                SELECT 1 FROM arm_stage_day_v1 d
                WHERE d.production_day=? AND d.stage_id=production_stages.id
            ) THEN 1 ELSE 0 END""", (day,))
        db.execute("""UPDATE production_stages SET
            position=(SELECT d.position FROM arm_stage_day_v1 d
                      WHERE d.production_day=? AND d.stage_id=production_stages.id),
            daily=(SELECT d.daily FROM arm_stage_day_v1 d
                   WHERE d.production_day=? AND d.stage_id=production_stages.id)
            WHERE active=1""", (day, day))

    @classmethod
    def _ensure_day(cls, db, day):
        row = db.execute("SELECT source_day,last_success FROM arm_stage_sync_v1 WHERE production_day=?", (day,)).fetchone()
        if row:
            # On first identity acquisition the timezone may move the current day
            # backwards. Rebase any pre-created future fallback on the latest
            # *successful* preceding day, without losing today's worked stages.
            if not row["last_success"]:
                recent=db.execute("""SELECT production_day,source_day FROM arm_stage_sync_v1
                    WHERE production_day<? AND last_success IS NOT NULL
                    ORDER BY production_day DESC LIMIT 1""", (day,)).fetchone()
                if recent and (row["source_day"] is None or
                               row["source_day"] < recent["production_day"]):
                    rows=db.execute("""SELECT stage_id,position,daily FROM arm_stage_day_v1
                        WHERE production_day=? ORDER BY position,stage_id""",
                        (recent["production_day"],)).fetchall()
                    used={r["stage_id"] for r in db.execute(
                        "SELECT DISTINCT stage_id FROM weighings WHERE production_day=?", (day,))}
                    db.execute("DELETE FROM arm_stage_day_v1 WHERE production_day=?", (day,))
                    seen=set()
                    pos=0
                    for item in rows:
                        seen.add(item["stage_id"])
                        pos=max(pos,item["position"])
                        db.execute("INSERT INTO arm_stage_day_v1 VALUES(?,?,?,?,?)",
                            (day,item["stage_id"],item["position"],item["daily"],"fallback"))
                    for sid in sorted(used-seen):
                        pos+=1
                        db.execute("INSERT INTO arm_stage_day_v1 VALUES(?,?,?,?,?)",
                            (day,sid,pos,0,"retained"))
                    db.execute("UPDATE arm_stage_sync_v1 SET source_day=? WHERE production_day=?",
                        (recent["source_day"] or recent["production_day"],day))
                    cls._activate(db,day)
            return
        prior = db.execute("""SELECT production_day FROM arm_stage_sync_v1
                              WHERE production_day<? ORDER BY production_day DESC LIMIT 1""", (day,)).fetchone()
        source = None
        if prior:
            source = db.execute("SELECT source_day FROM arm_stage_sync_v1 WHERE production_day=?",
                                (prior["production_day"],)).fetchone()["source_day"]
            old = db.execute("""SELECT stage_id,position,daily FROM arm_stage_day_v1
                                WHERE production_day=? ORDER BY position,stage_id""",
                             (prior["production_day"],)).fetchall()
        else:
            old = db.execute("""SELECT id AS stage_id,position,daily FROM production_stages
                                WHERE active=1 ORDER BY position,id""").fetchall()
        db.execute("INSERT INTO arm_stage_sync_v1(production_day,source_day) VALUES(?,?)", (day, source))
        for row in old:
            db.execute("""INSERT INTO arm_stage_day_v1 VALUES(?,?,?,?,?)""",
                       (day, row["stage_id"], row["position"], row["daily"], "fallback"))
        cls._activate(db, day)

    @staticmethod
    def _validated_identity(response):
        if response.kind != "json" or not response.transport_ok or response.result != "OK":
            raise StageSyncError("identity_not_ready")
        data = response.body.get("Data")
        if not isinstance(data, dict) or set(data) != {"DatabaseUID", "Timezone", "ProductionDayStart"}:
            raise StageSyncError("invalid_identity")
        database_id = _uuid(data.get("DatabaseUID"))
        start = data.get("ProductionDayStart")
        zone = data.get("Timezone")
        if not isinstance(zone, str) or len(zone) > 120 or not zone:
            raise StageSyncError("invalid_timezone_or_start")
        _boundary(start, zone)
        return database_id, zone, start

    @staticmethod
    def _validated_items(response):
        if response.kind != "json" or not response.transport_ok or response.result != "OK":
            description = response.body.get("Description", "") if isinstance(response.body, dict) else ""
            raise StageSyncError("stages_not_ready",
                                 f"HTTP={getattr(response, 'status', '?')} kind={response.kind!r} "
                                 f"Result={response.result!r} Description={str(description)[:1000]!r}")
        data = response.body.get("Data")
        # GetStages returns the complete list in one response. Reject legacy
        # paging metadata: accepting a partial page could wrongly retire stages.
        if not isinstance(data, dict) or set(data) != {"Items"} or not isinstance(data["Items"], list):
            raise StageSyncError("invalid_stages")
        rows, seen = [], set()
        nomenclature_identity = {}
        nomenclature_names = {}
        option_sets = {}
        option_sources = {}
        product_metadata = {}
        for item in data["Items"]:
            if not isinstance(item, dict):
                raise StageSyncError("invalid_stages")
            if not {"UID","Name","Daily","Position","Materials","Products"} <= set(item) or (
                    set(item) - {"UID","Name","Daily","Position","Active","Materials","Products"}):
                raise StageSyncError("invalid_stages")
            sid = _uuid(item.get("UID"))
            if sid in seen:
                raise StageSyncError("duplicate_stage")
            seen.add(sid)
            name = item.get("Name")
            daily, position, active = item.get("Daily"), item.get("Position"), item.get("Active", True)
            if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 256
                    or type(daily) is not bool or type(position) is not int
                    or not 1 <= position <= 1000000 or type(active) is not bool
                    or not isinstance(item.get("Materials"), list)
                    or not isinstance(item.get("Products"), list)):
                raise StageSyncError("invalid_stages")
            materials, products = [], []
            seen_materials, seen_products = set(), set()
            for kind, entries, dest in (("raw", item["Materials"], materials),
                                        ("product", item["Products"], products)):
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise StageSyncError("invalid_nomenclature")
                    expected = {"UID","Name","PartOptions"} if kind == "raw" else {"UID","Name","FullName","GTIN","Position"}
                    if set(entry) != expected:
                        raise StageSyncError("invalid_nomenclature")
                    uid = _uuid(entry.get("UID"))
                    label = entry.get("Name")
                    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 256:
                        raise StageSyncError("invalid_nomenclature")
                    label = label.strip()
                    context = f"stage={sid} name={name!r} nomenclature={uid} kind={kind} label={label!r}"
                    previous = nomenclature_identity.get(uid)
                    if previous and previous[0] != kind:
                        raise StageSyncError("nomenclature_identity_conflict",
                                             f"{context}; previous={previous!r}")
                    if uid in nomenclature_names and nomenclature_names[uid] != label:
                        logging.getLogger(__name__).info(
                            "GetStages name changed: %s; previous=%r; last Name wins",
                            context, previous)
                    nomenclature_identity[uid] = (kind, sid, name, label)
                    nomenclature_names[uid] = label
                    dest_seen = seen_materials if kind == "raw" else seen_products
                    if uid in dest_seen:
                        raise StageSyncError("duplicate_nomenclature", context)
                    dest_seen.add(uid)
                    parsed = {"id":uid, "name":label.strip()}
                    if kind == "raw":
                        # PartOptions fully replaces the old Parts flag.
                        options = entry.get("PartOptions")
                        if not isinstance(options, list) or len(options) > 99:
                            raise StageSyncError("invalid_parts_options", context)
                        normalized, ids, names = [], set(), set()
                        for option in options:
                            if not isinstance(option, dict) or set(option) != {"UID", "Name", "Priority"}:
                                raise StageSyncError("invalid_parts_options", context)
                            part_id, part_name, priority = (
                                option["UID"], option["Name"], option["Priority"])
                            if (not isinstance(part_id, str) or
                                    not 1 <= len(part_id.strip()) <= 128 or
                                    any(ord(ch) < 32 for ch in part_id) or
                                    not isinstance(part_name, str) or
                                    not 1 <= len(part_name.strip()) <= 80 or
                                    type(priority) is not int or
                                    not 1 <= priority <= 1000000):
                                raise StageSyncError("invalid_parts_options", context)
                            part_id, part_name = part_id.strip(), part_name.strip()
                            if part_id in ids or part_name in names:
                                raise StageSyncError("duplicate_part_option", context)
                            ids.add(part_id)
                            names.add(part_name)
                            normalized.append({"id": part_id, "name": part_name,
                                               "priority": priority})
                        normalized.sort(key=lambda p: (p["priority"], p["id"]))
                        if uid in option_sets and option_sets[uid] != normalized:
                            raise StageSyncError("parts_options_conflict",
                                                 f"{context}; previous={option_sources[uid]!r}; "
                                                 f"previous options={option_sets[uid]!r}; options={normalized!r}")
                        option_sets[uid] = normalized
                        option_sources[uid] = context
                        parsed["part_options"] = normalized
                    else:
                        order = entry.get("Position")
                        if type(order) is not int or not 1 <= order <= 1000000:
                            raise StageSyncError("invalid_product_position", context)
                        full_name, gtin = entry["FullName"], entry["GTIN"]
                        if not isinstance(full_name, str) or not isinstance(gtin, str):
                            raise StageSyncError("invalid_product_metadata", context)
                        # Last occurrence in the wire array wins, not stage Position.
                        product_metadata[uid] = (full_name if full_name.strip() else label.strip(), gtin)
                        parsed["position"] = order
                    dest.append(parsed)
            if active:
                rows.append({"id":sid, "name":name.strip(),
                             "daily":daily, "position":position,
                             "materials":materials, "products":products})
        # Last supplied Name (including inactive stages) wins in wire order.
        # Inactive stage membership remains excluded.
        for row in rows:
            for entry in row["materials"] + row["products"]:
                entry["name"] = nomenclature_names[entry["id"]]
            for product in row["products"]:
                product["full_name"], product["gtin"] = product_metadata[product["id"]]
        return rows

    def _download(self, config, now):
        client = self.client_factory(config["one_c"])
        workstation_id = self.workstation_factory(self.directory).get()
        identity_response = client.call("GetIdentity", {"WorkstationUID": workstation_id})
        database_id, zone, start = self._validated_identity(identity_response)
        with self._outbox(config)._transaction() as db:
            self._tables(db)
            old = self._identity(db, config["one_c"]["base_url"])
            if old and (old["database_id"] != database_id or
                        old["workstation_id"] != workstation_id):
                raise StageSyncError("database_binding_mismatch")
            db.execute("""INSERT INTO arm_stage_identity_v1
                (singleton,base_url,database_id,workstation_id,timezone,production_day_start)
                VALUES(1,?,?,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET
                timezone=excluded.timezone,production_day_start=excluded.production_day_start""",
                (config["one_c"]["base_url"],database_id,workstation_id,zone,start))
        day = production_day(now, start, zone)
        response = client.call("GetStages", {
            "DatabaseUID": database_id,
            "WorkstationUID": workstation_id,
            "Date": day.isoformat(),
        })
        return day, self._validated_items(response)

    @classmethod
    def _apply(cls, db, day, stages, now):
        daytext = day.isoformat()
        cls._ensure_day(db, daytext)
        previous = {r["stage_id"]:r["position"] for r in db.execute("""SELECT stage_id,position FROM arm_stage_day_v1
                                        WHERE production_day=?""", (daytext,))}
        worked = {r["stage_id"] for r in db.execute(
            "SELECT DISTINCT stage_id FROM weighings WHERE production_day=?", (daytext,))}
        received = {s["id"] for s in stages}
        # All preexisting rows get a baseline on the first successful 1C sync.
        if db.execute("SELECT 1 FROM arm_stage_seen_v1 LIMIT 1").fetchone() is None:
            db.execute("INSERT OR IGNORE INTO arm_stage_seen_v1 SELECT id,? FROM production_stages", (daytext,))
        db.execute("DELETE FROM arm_stage_day_v1 WHERE production_day=?", (daytext,))
        for stage in stages:
            db.execute("""INSERT INTO production_stages (id,name,daily,position,active)
                VALUES(?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET
                name=excluded.name, daily=excluded.daily,
                position=excluded.position, active=1""",
                (stage["id"],stage["name"],int(stage["daily"]),stage["position"]))
            db.execute("INSERT INTO arm_stage_day_v1 VALUES(?,?,?,?,?)",
                       (daytext,stage["id"],stage["position"],int(stage["daily"]),"live"))
            db.execute("""INSERT INTO arm_stage_seen_v1(stage_id,last_seen_day)
                          VALUES(?,?) ON CONFLICT(stage_id) DO UPDATE SET
                          last_seen_day=excluded.last_seen_day""", (stage["id"],daytext))
            # One full response replaces each returned stage's assortment atomically.
            # Other stages and worked-but-retained stages keep their prior links.
            db.execute("DELETE FROM stage_materials WHERE stage_id=?", (stage["id"],))
            db.execute("DELETE FROM stage_products WHERE stage_id=?", (stage["id"],))
            for kind, entries in (("raw", stage["materials"]), ("product", stage["products"])):
                for product in entries:
                    existing = db.execute("SELECT kind FROM nomenclature WHERE id=?",
                                          (product["id"],)).fetchone()
                    if existing and existing["kind"] != kind:
                        raise StageSyncError("nomenclature_kind_conflict")
                    db.execute("""INSERT INTO nomenclature(id,name,kind,active)
                        VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name,active=1""",
                        (product["id"],product["name"],kind))
                    if kind == "raw":
                        options = product["part_options"]
                        db.execute("""INSERT INTO stage_materials(stage_id,nomenclature_id,parts_required)
                            VALUES(?,?,?)""",
                            (stage["id"],product["id"],int(len(options)>1)))
                        db.execute("DELETE FROM arm_part_options_v1 WHERE nomenclature_id=?",
                                   (product["id"],))
                        for option in options:
                            db.execute("""INSERT INTO arm_part_options_v1
                                (nomenclature_id,part_id,name,priority)
                                VALUES(?,?,?,?)""",
                                (product["id"],option["id"],option["name"],
                                 option["priority"]))
                    else:
                        db.execute("UPDATE nomenclature SET full_name=?,gtin=? WHERE id=?",
                                   (product["full_name"],product["gtin"],product["id"]))
                        db.execute("""INSERT INTO stage_products(stage_id,nomenclature_id,priority)
                            VALUES(?,?,?)""",
                            (stage["id"],product["id"],product["position"]))
        last = max((s["position"] for s in stages),default=0)
        for sid in sorted(worked-received, key=lambda s:(previous.get(s,10**9),s)):
            # A stage used in today's weighing remains selectable until day rollover.
            if db.execute("SELECT 1 FROM production_stages WHERE id=?", (sid,)).fetchone():
                last += 1
                db.execute("INSERT INTO arm_stage_day_v1 VALUES(?,?,?,?,?)",
                           (daytext,sid,last,0,"retained"))
        cls._activate(db, daytext)
        db.execute("""UPDATE arm_stage_sync_v1
                      SET source_day=?,last_success=?,error_code=NULL,attempt_token=NULL
                      WHERE production_day=?""",
                   (daytext, now.isoformat(), daytext))
        # Retain yesterday for fallback and today's snapshot. Prune old snapshots
        # only after receiving a validated full-list response from 1C.
        db.execute("DELETE FROM arm_stage_day_v1 WHERE production_day<?",
                   ((day-timedelta(days=2)).isoformat(),))
        db.execute("DELETE FROM arm_stage_sync_v1 WHERE production_day<?",
                   ((day-timedelta(days=40)).isoformat(),))
        cutoff = (day-timedelta(days=RETIRE_DAYS)).isoformat()
        stale = [r["id"] for r in db.execute("""SELECT s.id FROM production_stages s
            JOIN arm_stage_seen_v1 v ON v.stage_id=s.id
            WHERE v.last_seen_day<=? AND s.active=0
              AND NOT EXISTS(SELECT 1 FROM weighings w WHERE w.stage_id=s.id)
              AND NOT EXISTS(SELECT 1 FROM arm_stage_day_v1 d WHERE d.stage_id=s.id)""", (cutoff,))]
        for sid in stale:
            # Remove dependent catalog links; never remove weighings or the outbox.
            db.execute("DELETE FROM stage_products WHERE stage_id=?", (sid,))
            db.execute("DELETE FROM stage_materials WHERE stage_id=?", (sid,))
            # Shared stock identities are global; only retire the stage link.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='arm_batch_stage_v1'").fetchone():
                db.execute("DELETE FROM arm_batch_stage_v1 WHERE stage_id=?", (sid,))
            if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                db.execute("DELETE FROM stock_balances WHERE stage_id=?", (sid,))
            db.execute("DELETE FROM arm_stage_seen_v1 WHERE stage_id=?", (sid,))
            db.execute("DELETE FROM production_stages WHERE id=?", (sid,))
        return len(stale), len(worked-received)

    def status(self, config):
        now = self.clock()
        with self._outbox(config)._transaction() as db:
            self._tables(db)
            opts = self._opts_db(db, config)
            day = production_day(now,opts[0],opts[1]).isoformat()
            self._ensure_day(db,day)
            row = db.execute("SELECT * FROM arm_stage_sync_v1 WHERE production_day=?", (day,)).fetchone()
            existing = db.execute("SELECT base_url FROM arm_stage_identity_v1 WHERE singleton=1").fetchone()
            bound = not existing or existing["base_url"] == config["one_c"]["base_url"]
            return self._status(row, day, now, bool(config["one_c"]["base_url"]), bound)

    @classmethod
    def _status(cls, row, day, now, configured, bound=True):
        done=bool(row["last_success"]) and bound
        source=row["source_day"]
        age=_age_seconds(row["last_attempt"],now)
        retry=max(0, int(RETRY_SECONDS-age)) if age is not None and not done else 0
        return {"day":day, "state":("current" if done else "not_configured" if not configured else "fallback"),
                "source_day":source, "last_success":row["last_success"],
                "last_attempt":row["last_attempt"], "retry_after_seconds":retry,
                 "error_code":row["error_code"],
                 "error_reason":_stage_error_reason(row["error_code"]) if row["error_code"] else None}

    @staticmethod
    def _opts_db(db, config):
        row = StageSynchronizer._identity(db, config["one_c"]["base_url"], strict=False) if config["one_c"]["base_url"] else None
        return (row["production_day_start"],row["timezone"]) if row else (
            config["one_c"].get("production_day_start","00:00:00"),None)

    def refresh(self, config, *, force=False):
        """One attempt per day, retry every 5 min on error; force bypasses success."""
        if not self._lock.acquire(blocking=False):
            return {"ok":False, "message":"Обновление этапов уже выполняется.", "code":"busy"}
        try:
            now=self.clock().astimezone(timezone.utc)
            with self._outbox(config)._transaction() as db:
                self._tables(db)
                opts=self._opts_db(db,config)
                day=production_day(now,*opts).isoformat()
                self._ensure_day(db,day)
                row=db.execute("SELECT * FROM arm_stage_sync_v1 WHERE production_day=?", (day,)).fetchone()
                if not config["one_c"]["base_url"]:
                    return {"ok":False,"message":"Не настроено подключение к 1С.","code":"not_configured"}
                binding=db.execute("SELECT base_url FROM arm_stage_identity_v1 WHERE singleton=1").fetchone()
                if binding and binding["base_url"] != config["one_c"]["base_url"]:
                    return {"ok":False,"message":"Подключение к другой базе 1С требует ручной сверки идентификаторов.",
                            "code":"database_binding_mismatch"}
                age=_age_seconds(row["last_attempt"],now)
                if row["attempt_token"] and age is not None and age < RETRY_SECONDS:
                    return {"ok":False,"message":"Получение этапов уже выполняется.","code":"busy"}
                if not force and (row["last_success"] or
                                  (age is not None and age < RETRY_SECONDS)):
                    return {"ok":bool(row["last_success"]),"message":"Список этапов не требует обновления.",
                            "code":"already_current" if row["last_success"] else "retry_later"}
                token=str(uuid4())
                db.execute("""UPDATE arm_stage_sync_v1 SET last_attempt=?,attempt_token=?,error_code=NULL
                              WHERE production_day=?""", (now.isoformat(),token,day))
            try:
                target, stages=self._download(config,now)
                with self._outbox(config)._transaction() as db:
                    self._tables(db)
                    target_day=target.isoformat()
                    self._ensure_day(db,target_day)
                    removed,retained=self._apply(db,target,stages,now)
                result = {"ok":True,"day":target_day,"count":len(stages),"retained":retained,
                          "removed":removed,"message":f"Этапы 1С обновлены: {len(stages)}."}
                if self.after_refresh is not None:
                    try:
                        result["materials_sync"] = self.after_refresh(config)
                        if not result["materials_sync"]["ok"]:
                            logging.getLogger(__name__).warning("GetMaterials after GetStages: %s", result["materials_sync"])
                    except Exception:
                        logging.getLogger(__name__).exception("GetMaterials after GetStages failed")
                        result["materials_sync"] = {"ok":False,"code":"sync_unavailable"}
                return result
            except (OneCError,StageSyncError,sqlite3.Error, OSError, ValueError) as exc:
                code=exc.code if isinstance(exc,(OneCError,StageSyncError)) else "sync_unavailable"
                reason = str(exc) if isinstance(exc, OneCError) else _stage_error_reason(code)
                detail = exc.detail if isinstance(exc, StageSyncError) else str(exc)
                logging.getLogger(__name__).warning(
                    "GetStages refresh failed: day=%s code=%s reason=%s detail=%r",
                    day, code, reason, detail[:4000])
                with self._outbox(config)._transaction() as db:
                    self._tables(db)
                    opts = self._opts_db(db,config)
                    failure_day = production_day(now,*opts).isoformat()
                    self._ensure_day(db,failure_day)
                    db.execute("""UPDATE arm_stage_sync_v1 SET
                        last_attempt=?, error_code=?, attempt_token=NULL
                        WHERE production_day=?""", (now.isoformat(),code,failure_day))
                    if failure_day != day:
                        db.execute("""UPDATE arm_stage_sync_v1 SET attempt_token=NULL
                            WHERE production_day=? AND attempt_token=?""", (day,token))
                    successful_today = db.execute(
                        "SELECT last_success FROM arm_stage_sync_v1 WHERE production_day=?",
                        (failure_day,)).fetchone()["last_success"]
                message = ("Не удалось получить этапы из 1С. Используется предыдущий список."
                           if successful_today else
                           "Не удалось получить этапы из 1С. Используется предыдущий список; повтор через 5 минут.")
                return {"ok":False,"day":failure_day,"code":code,"reason":reason,
                        "message":f"{message} Причина: {reason} Код: {code}."}
        finally:
            self._lock.release()

    def start_monitor(self, app, settings_store, *, materials=None):
        """Begin on first workstation access; keep retrying after browser closes."""
        with self._worker_lock:
            if self._worker_started or app.config.get("TESTING"):
                return
            self._worker_started=True

        def run():
            # First attempt immediately; checks every 30 seconds while running.
            # The persisted 300-second throttle prevents excessive 1C requests.
            while not self._stop.is_set():
                try:
                    config=settings_store.load()
                    if config["one_c"]["base_url"]:
                        result = self.refresh(config)
                        if (materials is not None and result.get("ok")
                                and result.get("code") == "already_current"
                                and materials.needs_refresh()):
                            materials.refresh(config)
                except (OSError,sqlite3.Error,ValueError):
                    app.logger.warning("Stage monitor: local configuration unavailable")
                if self._stop.wait(30):
                    break

        Thread(target=run,name="arm-stage-monitor",daemon=True).start()
