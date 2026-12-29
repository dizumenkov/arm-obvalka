"""Conservative stock verification across asynchronous 1C requests.

A receipt can confirm delivery without confirming the remaining batch stock.
Dirty batches remain unavailable until a complete GetMaterials snapshot.
The empty batch key is a revision marker for a complete snapshot.
"""
from uuid import uuid4


def ensure_stock_guard(db):
    db.execute("""CREATE TABLE IF NOT EXISTS arm_stock_guard_v1 (
        batch_id TEXT PRIMARY KEY NOT NULL,
        token TEXT NOT NULL,
        needs_refresh INTEGER NOT NULL CHECK(needs_refresh IN (0,1)))""")


def stock_generation(db):
    ensure_stock_guard(db)
    return tuple(tuple(row) for row in db.execute(
        "SELECT batch_id,token FROM arm_stock_guard_v1 ORDER BY batch_id"))


def stock_dirty(db, batch_id):
    row = db.execute("SELECT needs_refresh FROM arm_stock_guard_v1 WHERE batch_id=?",
                     (batch_id,)).fetchone()
    return bool(row and row[0])


def record_stock_receipt(db, batch_id, verified):
    db.execute("""INSERT INTO arm_stock_guard_v1 VALUES(?,?,?)
        ON CONFLICT(batch_id) DO UPDATE SET token=excluded.token,
            needs_refresh=excluded.needs_refresh""",
        (batch_id, str(uuid4()), int(not verified)))


def invalidate_stock_revision(db):
    ensure_stock_guard(db)
    db.execute("""INSERT INTO arm_stock_guard_v1 VALUES('',?,0)
        ON CONFLICT(batch_id) DO UPDATE SET token=excluded.token""", (str(uuid4()),))


def complete_stock_snapshot(db):
    ensure_stock_guard(db)
    db.execute("DELETE FROM arm_stock_guard_v1")
    invalidate_stock_revision(db)
