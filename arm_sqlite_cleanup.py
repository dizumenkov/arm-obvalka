"""Conservative OFFLINE cleanup of the workstation SQLite database.

Never touches weighings, outbox records, marking snapshots, or live 1C catalogs.
Dry-run is the default. --apply requires an automatic SQLite backup.
Run only after stopping all Flask/Waitress and other SQLite writers.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from arm_relational import key, raw_id


class CleanupError(RuntimeError):
    pass


ESSENTIAL = ("weighings", "arm_outbox_v1", "batches", "nomenclature",
             "production_stages", "arm_batch_stock_v1", "arm_batch_stage_v1")


def has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def count(db, table):
    """Table name is taken only from our internal constant list, never the CLI."""
    return db.execute('SELECT COUNT(*) FROM "' + table + '"').fetchone()[0]


def check_integrity(db):
    result = db.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        raise CleanupError("Ошибка целостности SQLite: " + str(result))
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise CleanupError("Нарушены внешние ключи SQLite; очистка заблокирована.")


def report(db):
    tables = sorted(row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    return {
        "tables": {table: count(db, table) for table in tables},
        "obsolete_tables": [x for x in ("arm_materials_sync_v1",)
                            if x in tables],
        "live_1c_confirmed": has_table(db, "arm_stage_sync_v1") and
              bool(db.execute("SELECT 1 FROM arm_stage_sync_v1 "
                              "WHERE last_success IS NOT NULL LIMIT 1").fetchone()),
    }


def cleanup(db):
    """Remove only definitively unused records and a dead write-only table."""
    for name in ESSENTIAL:
        if not has_table(db, name):
            raise CleanupError("Не найдена обязательная таблица " + name)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (2, 3):
        raise CleanupError("Поддерживается схема SQLite версии 2 или 3.")
    check_integrity(db)
    actions = {}
    if version == 3:
        # The one-time reset builds a lean database with no seeded demos or
        # historical references. This older conservative cleanup is a no-op.
        actions["clean_schema"] = "v3: no historical cleanup needed"
        return actions

    if has_table(db, "arm_materials_sync_v1"):
        actions["obsolete_materials_sync_rows"] = count(db, "arm_materials_sync_v1")
        db.execute("DROP TABLE arm_materials_sync_v1")
        actions["obsolete_tables_removed"] = 1

    # Legacy demo records cannot be distinguished from actual operations by name.
    # Only remove known seed IDs after a confirmed GetStages response from 1C.
    synced = has_table(db, "arm_stage_sync_v1") and db.execute(
        "SELECT 1 FROM arm_stage_sync_v1 WHERE last_success IS NOT NULL LIMIT 1"
    ).fetchone()
    if not synced:
        actions["demo_catalog"] = "untouched: no successful GetStages from 1C"
        check_integrity(db)
        return actions

    manifest = json.loads(Path(__file__).with_name("arm_catalog.json").read_text(encoding="utf-8"))
    removed_stages = 0
    for stage in manifest["stages"]:
        sid = stage["id"]
        row = db.execute("SELECT active FROM production_stages WHERE id=?", (sid,)).fetchone()
        if row is None or row["active"]:
            continue
        if db.execute("SELECT 1 FROM weighings WHERE stage_id=? LIMIT 1", (sid,)).fetchone():
            continue
        # These rows are strictly old local demo stage IDs (g/p/...), with no
        # weighing operations; active 1C stage UUIDs and their history are safe.
        for table in ("arm_stage_day_v1", "arm_stage_seen_v1", "stage_materials",
                      "stage_products", "arm_batch_stage_v1", "stock_balances"):
            if has_table(db, table):
                db.execute("DELETE FROM " + table +
                           " WHERE " + ("stage_id" if table != "arm_stage_seen_v1" else "stage_id") + "=?", (sid,))
        db.execute("DELETE FROM production_stages WHERE id=?", (sid,))
        removed_stages += 1
    actions["demo_stages_removed"] = removed_stages

    # Delete only deterministic demo batches which have NO historic weighings,
    # no current stage membership, and zero active stock.
    demo_raw_ids = {raw_id(row["name"]) for row in manifest["stock"]}
    removed_batches = 0
    for item in manifest["stock"]:
        nid = raw_id(item["name"])
        bid = key("batch", nid, item["party"])
        row = db.execute("SELECT id FROM batches WHERE id=? AND nomenclature_id=?", (bid,nid)).fetchone()
        if row is None:
            continue
        if db.execute("SELECT 1 FROM weighings WHERE batch_id=? LIMIT 1", (bid,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM arm_batch_stage_v1 WHERE batch_id=? LIMIT 1", (bid,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM stock_balances WHERE batch_id=? LIMIT 1", (bid,)).fetchone():
            continue
        active = db.execute(
            "SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?", (bid,)).fetchone()
        if active and active[0]:
            continue
        db.execute("DELETE FROM arm_batch_stock_v1 WHERE batch_id=?", (bid,))
        db.execute("DELETE FROM batches WHERE id=?", (bid,))
        removed_batches += 1
    actions["unused_demo_batches_removed"] = removed_batches

    products = {p["id"] for rows in manifest["products"].values() for p in rows}
    removed_names = 0
    for nid in demo_raw_ids | products:
        if db.execute("SELECT 1 FROM weighings WHERE nomenclature_id=? LIMIT 1", (nid,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM batches WHERE nomenclature_id=? LIMIT 1", (nid,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM stage_products WHERE nomenclature_id=? LIMIT 1", (nid,)).fetchone():
            continue
        if has_table(db, "stage_materials") and db.execute(
                "SELECT 1 FROM stage_materials WHERE nomenclature_id=? LIMIT 1", (nid,)).fetchone():
            continue
        if has_table(db, "arm_part_options_v1"):
            db.execute("DELETE FROM arm_part_options_v1 WHERE nomenclature_id=?", (nid,))
        db.execute("DELETE FROM nomenclature_parts WHERE nomenclature_id=?", (nid,))
        removed_names += db.execute("DELETE FROM nomenclature WHERE id=?", (nid,)).rowcount
    actions["unused_demo_nomenclature_removed"] = removed_names

    # Leave warehouses/cells used by legacy weighing_locations, but drop
    # completely unreferenced lookup rows once seeded demo stock is gone.
    if has_table(db, "warehouse_cells"):
        before = count(db, "warehouse_cells")
        db.execute("""DELETE FROM warehouse_cells
            WHERE NOT EXISTS(SELECT 1 FROM stock_balances s WHERE s.cell_id=warehouse_cells.id)
              AND NOT EXISTS(SELECT 1 FROM weighing_locations w WHERE w.cell_id=warehouse_cells.id)""")
        actions["orphan_cells_removed"] = before - count(db, "warehouse_cells")
    if has_table(db, "warehouses"):
        before = count(db, "warehouses")
        db.execute("""DELETE FROM warehouses WHERE NOT EXISTS(
            SELECT 1 FROM warehouse_cells c WHERE c.warehouse_id=warehouses.id)""")
        actions["orphan_warehouses_removed"] = before - count(db, "warehouses")

    check_integrity(db)
    return actions


def maintain(path, *, apply=False):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise CleanupError("Файл SQLite не существует или является символической ссылкой: " + str(path))
    with sqlite3.connect(path, timeout=1, isolation_level=None) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=1000")
        before = report(db)
        for name in ESSENTIAL:
            if not has_table(db, name):
                raise CleanupError("Не найдена обязательная таблица " + name)
        check_integrity(db)
        if not apply:
            return {"mode": "dry-run", "file": str(path),
                    "database": before, "message": "Изменений нет. Для очистки нужен --apply."}
        # Fail before touching anything if another process holds a write lock.
        db.execute("BEGIN EXCLUSIVE")
        db.rollback()
        backup_dir = path.parent / "backups"
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        suffix = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = backup_dir / (path.stem + ".before-cleanup-" + suffix + ".sqlite3")
        try:
            with sqlite3.connect(backup) as copy:
                db.backup(copy)
                if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise CleanupError("Ошибка целостности резервной копии.")
            db.execute("BEGIN EXCLUSIVE")
            try:
                actions = cleanup(db)
                db.commit()
            except BaseException:
                db.rollback()
                raise
            db.execute("PRAGMA optimize")
            db.execute("VACUUM")
            check_integrity(db)
            return {"mode": "applied", "file": str(path), "backup": str(backup),
                    "changes": actions, "before": before, "after": report(db)}
        except BaseException:
            # Keep the backup for diagnostics/recovery even if an operation fails.
            raise


def main():
    parser = argparse.ArgumentParser(description="Аудит и безопасная очистка локальной SQLite АРМ.")
    parser.add_argument("--database", default="instance/arm_outbox.sqlite3",
                        help="Путь к SQLite журнала (файл должен существовать).")
    parser.add_argument("--apply", action="store_true",
                        help="Создать резервную копию и применить удаление подтверждённого мусора.")
    args = parser.parse_args()
    try:
        result = maintain(args.database, apply=args.apply)
    except (CleanupError, sqlite3.Error, OSError) as exc:
        parser.exit(1, "Ошибка очистки SQLite: " + str(exc) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
