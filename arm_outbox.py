"""Persistent ordered operation queue. Transport and UI are deliberately separate."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid4


class QueueConflict(ValueError):
    """The operation ID or state conflicts with the requested action."""


def uuid_text(value):
    return str(UUID(str(value)))


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Outbox:
    """One SQLite file; FIFO per destination, conservative recovery after a crash.

    No network I/O occurs inside a transaction. An attempt becomes uncertain
    BEFORE network I/O and stays so until explicitly reconciled. In particular,
    reopening this object never automatically repeats an uncertain operation.
    """

    def __init__(self, filename, *, busy_timeout_ms=5000):
        if type(busy_timeout_ms) is not int or not 100 <= busy_timeout_ms <= 60000:
            raise ValueError("invalid SQLite busy timeout")
        self.path = Path(filename)
        self.timeout = busy_timeout_ms / 1000
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file():
            # Existing schemas need no write lock just to open an Outbox.
            with self._transaction(readonly=True) as db:
                ready = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('arm_outbox_v1','arm_outbox_v1_order')").fetchone()[0] == 2
            if ready:
                return
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS arm_outbox_v1 (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL UNIQUE,
                destination TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('create','delete')),
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN ('pending','uncertain','synced','conflict')),
                attempts INTEGER NOT NULL DEFAULT 0,
                attempt_token TEXT,
                last_attempt_at TEXT,
                synced_at TEXT,
                error_code TEXT
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS arm_outbox_v1_order ON arm_outbox_v1(destination, seq)")

    @contextmanager
    def _transaction(self, *, readonly=False):
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro' if readonly else self.path,
                             uri=readonly, timeout=self.timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if readonly:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            else:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _row(row):
        if row is None:
            return None
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        return result

    @staticmethod
    def _head(db, destination):
        return db.execute("SELECT * FROM arm_outbox_v1 WHERE destination=? AND state!='synced' ORDER BY seq LIMIT 1",
                          (destination,)).fetchone()

    def enqueue(self, *, operation_id, destination, entity_id, action, payload):
        """Idempotent append. Caller supplies stable UUIDs and validated payload."""
        operation_id, entity_id = uuid_text(operation_id), uuid_text(entity_id)
        if not isinstance(destination, str) or not destination.strip():
            raise ValueError("destination required")
        if action not in ("create", "delete") or not isinstance(payload, dict):
            raise ValueError("invalid action or payload")
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        with self._transaction() as db:
            existing = db.execute("SELECT * FROM arm_outbox_v1 WHERE operation_id=?", (operation_id,)).fetchone()
            if existing:
                if (existing["destination"], existing["entity_id"], existing["action"], existing["payload_json"]) != (destination, entity_id, action, encoded):
                    raise QueueConflict("operation ID reused with different content")
                return self._row(existing)
            db.execute("""INSERT INTO arm_outbox_v1(operation_id,destination,entity_id,action,payload_json,created_at)
                        VALUES(?,?,?,?,?,?)""", (operation_id, destination, entity_id, action, encoded, utc_now()))
            return self._row(db.execute("SELECT * FROM arm_outbox_v1 WHERE operation_id=?", (operation_id,)).fetchone())

    def head(self, destination):
        with self._transaction() as db:
            return self._row(self._head(db, destination))

    def begin_attempt(self, destination):
        """Claim only the FIFO head, atomically, before sending anything."""
        with self._transaction() as db:
            row = self._head(db, destination)
            if row is None or row["state"] != "pending":
                return None
            db.execute("""UPDATE arm_outbox_v1 SET state='uncertain', attempts=attempts+1,
                       attempt_token=?, last_attempt_at=?, error_code=NULL WHERE seq=?""",
                       (str(uuid4()), utc_now(), row["seq"]))
            return self._row(db.execute("SELECT * FROM arm_outbox_v1 WHERE seq=?", (row["seq"],)).fetchone())

    def resolve(self, operation_id, attempt_token, *, outcome, error_code=None):
        """Only the owner of the attempt can settle it.

        synced: confirmed by 1C; conflict: rejected, operator action required;
        pending: proven NOT applied or replay is guaranteed idempotent by 1C.
        For unknown results leave the operation uncertain. A future reconciler
        must verify the remote status before calling this method.
        """
        if outcome not in ("synced", "conflict", "pending"):
            raise ValueError("invalid resolution")
        operation_id, attempt_token = uuid_text(operation_id), uuid_text(attempt_token)
        if error_code is not None and (not isinstance(error_code, str) or len(error_code) > 128):
            raise ValueError("invalid error code")
        with self._transaction() as db:
            updated = db.execute("""UPDATE arm_outbox_v1 SET state=?, attempt_token=NULL,
                synced_at=?, error_code=? WHERE operation_id=? AND state='uncertain' AND attempt_token=?""",
                (outcome, utc_now() if outcome == "synced" else None, error_code, operation_id, attempt_token))
            if updated.rowcount != 1:
                raise QueueConflict("unknown or superseded attempt")

    def counts(self, destination):
        with self._transaction() as db:
            result = dict.fromkeys(("pending", "uncertain", "synced", "conflict"), 0)
            for row in db.execute("SELECT state, count(*) AS n FROM arm_outbox_v1 WHERE destination=? GROUP BY state", (destination,)):
                result[row["state"]] = row["n"]
            return result
