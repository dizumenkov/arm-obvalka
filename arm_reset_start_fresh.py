"""ONE-TIME destructive reset to the lean SQLite v3 schema.

Read-only audit by default. Reset discards ALL local weighings, idempotency
receipts and outbox operations, older catalog snapshots, stocks and stages.
A verified SQLite backup is created first. Application settings and identity
files are not touched. Stop Flask/Waitress and other SQLite users before apply.

Example:
 python -m arm_reset_start_fresh --database instance/arm_outbox.sqlite3
 python -m arm_reset_start_fresh --database instance/arm_outbox.sqlite3 --apply --confirm RESET
 # ONLY when pending/uncertain operations should also be discarded:
 python -m arm_reset_start_fresh --database instance/arm_outbox.sqlite3 --apply --confirm RESET --discard-pending
"""
import argparse
from contextlib import closing
from datetime import date, datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from arm_outbox import Outbox
from arm_relational import LEGACY_TABLES, lean_schema
from arm_stages import StageSynchronizer


class ResetError(RuntimeError):
    pass


REQUIRED = ("weighings", "arm_outbox_v1", "production_stages",
            "nomenclature", "batches", "arm_batch_stock_v1",
            "arm_batch_stage_v1")


def _integrity(db):
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ResetError("Источник SQLite повреждён: PRAGMA quick_check != ok.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ResetError("Источник SQLite содержит нарушенные внешние ключи.")


def audit(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    tables = sorted(row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    if version not in (2, 3) or not set(REQUIRED) <= set(tables):
        raise ResetError("Ожидалась рабочая SQLite АРМ версии 2/3. Пустой или чужой файл запрещён.")
    _integrity(db)
    counts = {
        name: db.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
        for name in tables
    }
    pending = db.execute("""SELECT COUNT(*) FROM arm_outbox_v1
        WHERE state!='synced' OR synced_at IS NULL""").fetchone()[0]
    return {
        "version": version,
        "tables": counts,
        "legacy_tables": [name for name in
                          (*LEGACY_TABLES, "arm_materials_sync_v1", "arm_journal_v1")
                          if name in tables],
        "unsent_or_unconfirmed_1c_operations": pending,
        "weighings_to_delete": counts["weighings"],
        "outbox_receipts_to_delete": counts["arm_outbox_v1"],
    }


def _fresh_file(filename, today):
    # mkstemp already created an empty regular file. Outbox creates ONLY its
    # required queue, then lean_schema builds the v3 core with NO demo seed.
    Outbox(filename)
    with Outbox(filename)._transaction() as db:
        lean_schema(db, today)
        StageSynchronizer._tables(db)
    with closing(sqlite3.connect(filename)) as check:
        check.execute("PRAGMA foreign_keys=ON")
        _integrity(check)
        tables = {row[0] for row in check.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if set(LEGACY_TABLES) & tables:
            raise ResetError("Новая SQLite содержит устаревшие таблицы.")
        if check.execute("PRAGMA user_version").fetchone()[0] != 3:
            raise ResetError("Новая SQLite не получила версию 3.")
        if check.execute("SELECT COUNT(*) FROM weighings").fetchone()[0]:
            raise ResetError("Новая SQLite не пуста.")


def reset(path, *, apply=False, confirm=None, discard_pending=False, today=None):
    target = Path(path).absolute()
    if not target.is_file() or target.is_symlink():
        raise ResetError("Файл SQLite отсутствует или является ссылкой: " + str(target))
    if today is None:
        today = date.today()
    elif isinstance(today, str):
        try:
            today = date.fromisoformat(today)
        except ValueError as exc:
            raise ResetError("Дата должна иметь вид ГГГГ-ММ-ДД.") from exc
    if not isinstance(today, date):
        raise ResetError("Неверная дата для новой производственной базы.")

    # Audit with no write transaction: a normal preview NEVER alters the file.
    uri = target.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as reader:
        preview = audit(reader)
    result = {
        "mode": "dry-run", "file": str(target),
        "production_day": today.isoformat(), "before": preview,
        "settings_preserved": True,
        "new_database": "v3: no weighings, no outbox, no 1C catalog, no legacy tables",
    }
    if not apply:
        result["message"] = ("Изменений нет. Для безвозвратного логического сброса "
                             "нужны --apply --confirm RESET. Сначала завершите "
                             "отправку в 1С или явно укажите --discard-pending.")
        return result

    if confirm != "RESET":
        raise ResetError("Нужна явная команда --apply --confirm RESET.")
    if preview["version"] == 3:
        raise ResetError("База уже имеет новую схему v3. Повторный сброс заблокирован.")
    if preview["unsent_or_unconfirmed_1c_operations"] and not discard_pending:
        raise ResetError(
            f"В очереди {preview['unsent_or_unconfirmed_1c_operations']} "
            "неподтверждённых операций 1С. Сначала отправьте/сверьте их. "
            "Если сознательно удаляете и их — укажите --discard-pending.")

    backup_dir = target.parent / "backups"
    if backup_dir.is_symlink():
        raise ResetError("Каталог резервных копий не должен быть символической ссылкой.")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = backup_dir / (target.stem + ".before-fresh-reset-" + stamp + ".sqlite3")
    fd, temp_name = tempfile.mkstemp(
        prefix=".arm-v3-reset-", suffix=".sqlite3", dir=target.parent)
    os.close(fd)
    temp = Path(temp_name)
    committed = False
    try:
        # Fail on an active writer. SQLite backup incorporates committed WAL
        # pages into the backup file without a dangerous raw file copy.
        with closing(sqlite3.connect(target, timeout=1, isolation_level=None)) as source:
            source.execute("PRAGMA busy_timeout=1000")
            source.execute("BEGIN EXCLUSIVE")
            source.rollback()
            with closing(sqlite3.connect(backup)) as copy:
                source.backup(copy)
                _integrity(copy)
                copied = audit(copy)
                if copied != preview:
                    raise ResetError("Данные изменились во время резервного копирования. Остановите АРМ.")
        _fresh_file(temp, today)

        # Ensure old WAL data can never be replayed into the newly replaced
        # database. Only switch WAL journal mode AFTER successful backup and
        # successfully built fresh database.
        with closing(sqlite3.connect(target, timeout=1, isolation_level=None)) as source:
            source.execute("BEGIN EXCLUSIVE")
            source.rollback()
            if source.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                busy, _log, _checkpointed = source.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise ResetError("Не удалось завершить WAL; остановите все подключения.")
                if source.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ResetError("Не удалось закрыть WAL для сброса.")
        for suffix in ("-wal", "-shm"):
            if (target.parent / (target.name + suffix)).exists():
                raise ResetError("Остался файл SQLite " + suffix + "; закройте другие процессы.")

        # On Windows this fails if SQLite is still open by the ARM process.
        # The validated backup remains untouched even if replacing fails.
        os.replace(temp, target)
        committed = True
        with closing(sqlite3.connect(target)) as current:
            current.execute("PRAGMA foreign_keys=ON")
            _integrity(current)
            after = audit(current)
            if after["version"] != 3 or after["legacy_tables"]:
                raise ResetError("Неожиданное состояние базы после замены.")
        result.update(mode="applied", backup=str(backup), after=after,
                      message=("Старая БД сохранена в backup. Все операции, "
                               "очередь, каталоги и остатки сброшены. "
                               "Выполните GetStages/GetMaterials из 1С."))
        return result
    finally:
        if not committed:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(
        description="Однократный полный сброс базы АРМ со схемы v2 на компактную v3.")
    parser.add_argument("--database", default="instance/arm_outbox.sqlite3")
    parser.add_argument("--production-day", default=None, help="Новый день ГГГГ-ММ-ДД; по умолчанию сегодня.")
    parser.add_argument("--apply", action="store_true", help="Выполнить ПОЛНОЕ удаление старой базы после backup.")
    parser.add_argument("--confirm", default=None, help="Для выполнения точно укажите RESET.")
    parser.add_argument("--discard-pending", action="store_true",
                        help="Осознанно отбросить в том числе неподтверждённые операции 1С.")
    args = parser.parse_args()
    try:
        result = reset(args.database, apply=args.apply, confirm=args.confirm,
                       discard_pending=args.discard_pending, today=args.production_day)
    except (ResetError, sqlite3.Error, OSError, ValueError) as exc:
        parser.exit(1, "Ошибка однократного сброса: " + str(exc) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
