"""Clear weighing history, or all working data with --full.

Dry-run is the default. Applying creates and verifies a full SQLite backup.
Stop Flask/Waitress and all other SQLite users before applying.
"""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3


class ClearJournalError(RuntimeError):
    pass


REQUIRED = ("weighings", "arm_outbox_v1", "production_stages",
            "nomenclature", "batches", "arm_batch_stock_v1",
            "arm_batch_stage_v1")
JOURNAL_TABLES = (
    "weighing_parts", "weighing_locations", "arm_weighing_part_uid_v1",
    "arm_product_marking_v1", "arm_label_context_v1", "arm_journal_v1",
    "arm_weighing_error_v1", "arm_export_v1", "arm_outbox_v1", "weighings",
)


WORK_TABLES = JOURNAL_TABLES + (
    "arm_capture_cancel_v1", "arm_stock_guard_v1", "arm_batch_stage_v1", "arm_batch_stock_v1", "arm_batch_day_v1",
    "stock_balances", "stage_products", "stage_materials",
    "arm_stage_day_v1", "arm_stage_seen_v1", "arm_stage_sync_v1",
    "arm_stage_identity_v1", "arm_part_options_v1", "nomenclature_parts",
    "warehouse_cells", "warehouses", "batches", "nomenclature",
    "production_stages", "scales",
)


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _check_integrity(db):
    result = db.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        raise ClearJournalError("Ошибка целостности SQLite: " + str(result))
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ClearJournalError("Нарушены внешние ключи SQLite; очистка заблокирована.")


def audit(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    tables = sorted(row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    if version not in (2, 3) or not set(REQUIRED) <= set(tables):
        raise ClearJournalError("Ожидалась рабочая SQLite АРМ версии 2 или 3.")
    _check_integrity(db)
    counts = {
        table: db.execute("SELECT COUNT(*) FROM " + _quote(table)).fetchone()[0]
        for table in tables
    }
    return {
        "version": version,
        "tables": counts,
        "unconfirmed_operations": db.execute(
            "SELECT COUNT(*) FROM arm_outbox_v1 "
            "WHERE state!='synced' OR synced_at IS NULL").fetchone()[0],
    }


def _read_audit(path):
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        return audit(db)


def clear_journal(path, *, apply=False, confirm=None, discard_pending=False, full=False):
    target = Path(path).absolute()
    if not target.is_file() or target.is_symlink():
        raise ClearJournalError(
            "Файл SQLite не существует или является символической ссылкой: " + str(target))

    before = _read_audit(target)
    tables = WORK_TABLES if full else JOURNAL_TABLES
    token = "CLEAR-ALL" if full else "CLEAR-JOURNAL"
    if full and set(before["tables"]) - set(tables):
        raise ClearJournalError("Неизвестные таблицы: " + ", ".join(sorted(set(before["tables"]) - set(tables))))
    result = {
        "mode": "dry-run",
        "file": str(target),
        "before": before,
        "rows_to_clear": {
            table: before["tables"].get(table, 0)
            for table in tables if table in before["tables"]
        },
        "catalog_and_stock_preserved": not full,
        "historical_labels": "backup-only",
    }
    if not apply:
        result["message"] = (
            f"Изменений нет. Для очистки нужны --apply --confirm {token}.")
        return result
    if confirm != token:
        raise ClearJournalError(f"Для очистки укажите --confirm {token}.")
    if before["unconfirmed_operations"] and not discard_pending:
        raise ClearJournalError(
            f"В очереди {before['unconfirmed_operations']} неподтверждённых операций. "
            "Для их удаления явно укажите --discard-pending.")

    backup_dir = target.parent / "backups"
    if backup_dir.is_symlink():
        raise ClearJournalError("Каталог резервных копий не должен быть символической ссылкой.")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = backup_dir / (target.stem + (".before-full-clear-" if full else ".before-journal-clear-") + stamp + ".sqlite3")

    with closing(sqlite3.connect(target, timeout=1, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=1000")
        db.execute("BEGIN EXCLUSIVE")
        db.rollback()
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
            copied = audit(copy)
            if copied != before:
                raise ClearJournalError(
                    "Данные изменились во время резервного копирования. Остановите АРМ.")
        with closing(sqlite3.connect(backup)) as check:
            if audit(check) != before:
                raise ClearJournalError("Резервная копия не совпала с исходной базой.")

        db.execute("BEGIN EXCLUSIVE")
        try:
            current = audit(db)
            if current != before:
                raise ClearJournalError(
                    "Данные изменились после проверки. Повторите очистку.")
            removed = {}
            for table in tables:
                if _has_table(db, table):
                    removed[table] = db.execute(
                        "DELETE FROM " + _quote(table)).rowcount
            _check_integrity(db)
            after = audit(db)
            for table in tables:
                if after["tables"].get(table, 0):
                    raise ClearJournalError(
                        "После очистки остались записи в таблице " + table + ".")
            for table, count in before["tables"].items():
                if table not in tables and after["tables"].get(table) != count:
                    raise ClearJournalError(
                        "Неожиданно изменились данные таблицы " + table + ".")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        db.execute("PRAGMA optimize")
        db.execute("VACUUM")
        _check_integrity(db)
        after = audit(db)

    result.update(mode="applied", backup=str(backup), removed=removed, after=after)
    result["message"] = (
        "Рабочие данные очищены. Настройки не изменены. Исторические этикетки в резервной копии." if full else
        "Журнал и очередь очищены. Справочники и остатки сохранены. "
        "Удалённые данные можно восстановить из резервной копии.")
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Предварительный просмотр и очистка журнала взвешиваний АРМ.")
    parser.add_argument("--database", default="instance/arm_outbox.sqlite3",
                        help="Путь к SQLite журнала.")
    parser.add_argument("--full", action="store_true", help="Очистить все рабочие таблицы; настройки и шаблоны не изменяются.")
    parser.add_argument("--apply", action="store_true",
                        help="Создать резервную копию и очистить журнал и очередь.")
    parser.add_argument("--confirm", default=None,
                        help="Подтверждение: CLEAR-JOURNAL или CLEAR-ALL для --full.")
    parser.add_argument("--discard-pending", action="store_true",
                        help="Разрешить удаление неподтверждённых операций 1С.")
    args = parser.parse_args()
    try:
        result = clear_journal(args.database, apply=args.apply,
                               confirm=args.confirm,
                               discard_pending=args.discard_pending, full=args.full)
    except (ClearJournalError, sqlite3.Error, OSError) as exc:
        parser.exit(1, "Ошибка очистки журнала: " + str(exc) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
