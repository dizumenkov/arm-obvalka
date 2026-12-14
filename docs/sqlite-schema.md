# SQLite: реляционная схема, версия 2

Постоянный файл: `instance/arm_outbox.sqlite3`. Версия схемы: `PRAGMA user_version = 2`. Кэш `arm_cache.sqlite3` (либо настроенное имя файла) и `settings.json` не мигрируются. Схема не является контрактом 1С.

## Сохранение партии и штрихкода выхода ГП (14.12.2026, PR #49)

Для `weighings` **аддитивно** добавлены два необязательных по смыслу текстовых столбца: `barcode TEXT NOT NULL DEFAULT ''` (HRI `(01)…(11)…(3103)…`) и `barcode_data TEXT NOT NULL DEFAULT ''` (та же GS1 AI последовательность без скобок; FNC1 не кодируется в тексте). На существующей SQLite v2 `initialize()` использует `ALTER TABLE` только если столбцы отсутствуют; `PRAGMA user_version=2` сохраняется. Обе строки записываются с выходным взвешиванием в той же транзакции, что `weighings` и outbox. Номер партии записывается в уже существующий `party_snapshot`, ключ `batches` не пересоздаётся для прежних операций. Исторические выходные записи остаются без маркировки (пустой текст) и не перекодируются задним числом.

В `nomenclature.gtin` уже хранится GTIN из `GetStages.Products[].GTIN`. Для ранее созданных **локальных демо-позиций** (`g1` и др., не UUID 1С) при обновлении заполняются синтетические валидные GTIN только если поле пустое; реальные UID/GTIN 1С не меняются. Генератор `arm_marking.make_marking` проверяет 14-значный GS1 GTIN, дату производства по производственному дню и 6 цифр веса в граммах; ошибки возвращают 409 до INSERT. Успешный `POST` остаётся идемпотентен по UUID с прежней хеш-схемой запроса.

## Канонические остатки общих партий и дневной сброс (11.12.2026, PR #45)

К схеме `PRAGMA user_version=2` добавлены **вспомогательные таблицы без перезаписи исторических** (создаются при первом открытии журнала):

| Таблица | Первичный ключ | Назначение |
|---|---|---|
| `arm_batch_stock_v1` | `batch_id` → `batches.id` | **Единственный активный вес партии** (нанокилограммы, время снимка). Не зависит от этапа/ячейки. |
| `arm_batch_stage_v1` | `(stage_id,batch_id)` | Доступность общего UID конкретному этапу по полному GetMaterials; это привязка без дублирующей массы. |
| `arm_batch_day_v1` | `singleton=1` | Производственный день, в который последний раз выполнялся сброс активных партий. |

Первичная совместимая миграция `stock_balances` суммирует **ячейки внутри одного этапа**, а при одинаковом UID на разных этапах выбирает самый свежий старый снимок (при одинаковой метке времени — детерминированный этап), **никогда не суммируя копии между этапами**. Оригинальные `stock_balances` и UID из `batches` остаются для исторических ссылок; при новых `GetMaterials` используются только канонические таблицы. Для точных исходных остатков после миграции необходимо запросить свежий полный `GetMaterials` из 1С. Если старый `fetched_at` относится к прошлому дню, уже при первом открытии мигрированные активные веса обнуляются.

При первой записи/чтении журнала нового производственного дня (учитывая Timezone и ProductionDayStart) выполняется **однократный сброс** в одной SQLite-транзакции: `arm_batch_stock_v1.weight_nkg=0`, `DELETE FROM arm_batch_stage_v1` и обнуление старых `stock_balances`. После обновления `arm_batch_day_v1.production_day` повторные запуски в тот же день новый снимок не очищают. **Нет `DELETE FROM batches`**, потому что `weighings.batch_id` на неё ссылается. Журнал и outbox не затрагиваются. Новый POST проверяет текущий доступный вес UID минус неподтверждённые входные операции **всех этапов** за день. Бэкап рабочего SQLite перед первым обновлением обязателен для эксплуатации.

## Исправление конфликта UID партии при записи взвешивания (11.12.2026, PR #44)

Схема SQLite v2 и её ограничения не меняются. В `batches` действуют `id PRIMARY KEY` и `UNIQUE(nomenclature_id,number)`. При успешном `GetMaterials` партия уже создана с **настоящим UID 1С**. До PR #44 `insert_record` всегда вычислял новый синтетический ID через `ensure_batch`, что приводило к `sqlite3.IntegrityError: UNIQUE constraint failed: batches.nomenclature_id, batches.number`, а HTTP POST взвешивания возвращал 503.

Новая `ensure_batch` сначала выбирает существующую строку по `nomenclature_id` и `number`, **повторно использует прежний UID партии** и только при отсутствии строки создаёт старый локальный ID. История, исходные номера партий, UID, журнал и outbox сохраняются. Миграция БД и удаление `instance/arm_outbox.sqlite3` **не требуются**. Проверка: после импорта `GetMaterials` POST взвешивания возвращает 201, записанная строка `weighings.batch_id` совпадает с UID из 1С, GET показывает запись, повтор с тем же UUID возвращает replay.

## Таблицы и ключи

| Таблица | Ключ | Основные поля и связи |
|---|---|---|
| production_stages | id (UID этапа) | name, daily, position, active; `code` удаляется при открытии старой базы |
| nomenclature | id | name, kind (raw/product), active, full_name (TEXT), gtin (TEXT) |
| nomenclature_parts | nomenclature_id, position | name; допустимые части, FK → nomenclature |
| warehouses | id | name (UNIQUE) |
| warehouse_cells | id | warehouse_id → warehouses, name; уникальная пара склад/ячейка |
| batches | id | nomenclature_id → nomenclature, number, batch_date; UNIQUE(nomenclature_id, number) |
| stock_balances | id | stage_id → production_stages, batch_id → batches, cell_id → warehouse_cells, weight_nkg, fetched_at; уникальная тройка этап/партия/ячейка |
| stage_products | stage_id, nomenclature_id | priority (Products.Position); FK на этап и номенклатуру |
| stage_materials | stage_id, nomenclature_id | parts_required вычисляется из количества Materials.PartOptions > 1; служебный флаг |
| arm_part_options_v1 | nomenclature_id, part_id | name, priority; перечень частей с постоянными ID, передаваемый в GetStages |
| arm_weighing_part_uid_v1 | weighing_id, place_no | part_id; выбранные части взвешивания по постоянным ID, снимок имени остаётся в weighing_parts |
| scales | id | name, color, source, active; зеркало метаданных настроек, без паролей и конфигурации транспорта |
| weighings | id (UUID) | kind, stage_id, nomenclature_id, batch_id, scale_id, weight_nkg, places, production_day, request_day, local_time, created_at, observed_at, stable, overload, reference_origin, deleted, item и исторические названия/цвет |
| weighing_parts | weighing_id, place_no | part; FK → weighings с ON DELETE CASCADE |
| weighing_locations | weighing_id, position | cell_id → warehouse_cells, warehouse_snapshot, cell_snapshot; FK → weighings с ON DELETE CASCADE |
| arm_outbox_v1 | seq; operation_id UNIQUE | destination, entity_id, action, payload_json, created_at, state, attempts, attempt_token, last_attempt_at, synced_at, error_code |

Точный DDL — в arm_relational.py и arm_outbox.py. Связь партии с номенклатурой проверяется составным FK в weighings. Индексы: по производственному дню/этапу/направлению/deleted/created_at, номенклатуре, партии, ячейке остатка и очереди destination/entity_id. В каждом соединении Outbox включены внешние ключи.

```mermaid
erDiagram
    PRODUCTION_STAGES ||--o{ STOCK_BALANCES : stage
    PRODUCTION_STAGES ||--o{ STAGE_PRODUCTS : assortment
    NOMENCLATURE ||--o{ STAGE_PRODUCTS : product
    NOMENCLATURE ||--o{ NOMENCLATURE_PARTS : options
    NOMENCLATURE ||--o{ BATCHES : item
    WAREHOUSES ||--o{ WAREHOUSE_CELLS : contains
    WAREHOUSE_CELLS ||--o{ STOCK_BALANCES : cell
    BATCHES ||--o{ STOCK_BALANCES : batch
    PRODUCTION_STAGES ||--o{ WEIGHINGS : stage
    NOMENCLATURE ||--o{ WEIGHINGS : item
    BATCHES ||--o{ WEIGHINGS : batch
    SCALES ||--o{ WEIGHINGS : scale
    WEIGHINGS ||--o{ WEIGHING_PARTS : parts
    WEIGHINGS ||--o{ WEIGHING_LOCATIONS : locations
    WAREHOUSE_CELLS ||--o{ WEIGHING_LOCATIONS : cell
    WEIGHINGS |o..o{ ARM_OUTBOX_V1 : logical_UUID
```

Связь outbox логическая, без FK: подтверждённую запись журнала можно очистить, сохранив историю и receipt UUID. JSON остаётся в payload очереди как неизменный снимок команды для сверки/повтора; основной журнал не хранит record_json. Поля snapshot сохраняют историю при переименованиях.

## Масса и запросы

weight_nkg — INTEGER, 1 кг = 1000000000 единиц. Например, 125.34 кг = 125340000000. Максимальная масса одной записи по прежнему API — 1000000000 кг. Конвертация в Python через Decimal; интерфейс и payload получают десятичную строку. SQL может суммировать целые значения без погрешности REAL в пределах 64-битного INTEGER; перевод для отчёта делается после суммы.

```sql
SELECT w.production_day, s.name, w.kind, w.name_snapshot,
       SUM(w.weight_nkg) AS total_nkg,
       SUM(w.places) AS places
FROM weighings w
JOIN production_stages s ON s.id = w.stage_id
WHERE w.deleted = 0
GROUP BY w.production_day, s.id, w.kind, w.nomenclature_id, w.name_snapshot;
```

## Миграция

1. Остановить старый Flask/Waitress и все экземпляры АРМ; создать резервную копию базы. Например, из корня проекта с использованием встроенного SQLite backup (введите отдельное, ещё не существующее имя копии):

   ```bash
   python -c "import sqlite3; from pathlib import Path; p=Path('instance/arm_outbox.sqlite3'); b=Path('instance/arm_outbox.before-v2.sqlite3'); assert p.is_file() and not b.exists(); s=sqlite3.connect(p); d=sqlite3.connect(b); s.backup(d); d.close(); s.close()"
   ```

2. Обновить код и запустить приложение. При первом обращении к журналу создаётся схема 2 и однократно заполняются локальные справочники из arm_catalog.json. Даты начальных партий фиксируются в момент инициализации, а не пересчитываются браузером при каждом открытии.
3. Если есть arm_journal_v1, в одной транзакции BEGIN IMMEDIATE переносятся все строки (включая deleted), сохраняются UUID, реквизиты, точность и порядок. Отсутствующие исторические справочные ссылки создаются как исторические, не как новые активные позиции. Каждая запись восстанавливается в прежний объект и сравнивается с исходной. Проверяются количество строк и foreign_key_check. Только после этого старая таблица удаляется и устанавливается user_version=2. При несовпадении/ошибке транзакция откатывается; очередь не переписывается.
4. Проверить текущий журнал и сохранение/удаление. Проверка схемы:

   ```bash
   python -c "import sqlite3; from pathlib import Path; p=Path('instance/arm_outbox.sqlite3'); assert p.is_file(); c=sqlite3.connect(p); print('version:',c.execute('PRAGMA user_version').fetchone()); print('foreign_key_check:',c.execute('PRAGMA foreign_key_check').fetchall()); print('weighings:',c.execute('SELECT COUNT(*) FROM weighings').fetchone()); print('outbox:',c.execute('SELECT COUNT(*) FROM arm_outbox_v1').fetchone()); c.close()"
   ```

Не откатывать код без восстановления совместимой резервной копии; иначе старый код может создать пустую legacy-таблицу, и новый код откажется смешивать схемы. При восстановлении учитывать записи, созданные после резервирования. Не удалять оригинальную базу или очередь.

## Границы реализации

- Справочники и остатки пока локальные, начальный набор перенесён из прежнего JavaScript. Никаких новых подтверждённых идентификаторов 1С не создаётся. ID сырья и ячеек детерминированы локальными ключами; ID продукции/этапов сохранены из прежнего набора. Новые записи проверяются относительно текущего локального каталога. Разрешённое снятие фильтра этапа для входа сохранено.
- GET /api/weighings включает catalog (stages, stock, products, materialParts, origin). UI загружает его с сервера. Справочники не пересоздаются при каждом запросе. Настройки весов остаются в settings.json, метаданные синхронизируются в scales при чтении журнала/записи.
- Обмен с 1С, проверка актуальности остатков и их резервирование/списание не реализованы; прежний статус local:unbound и безопасная очистка сохраняются. Реальные даты партий, ID 1С, правила распределения по ячейкам потребуют согласования.
- Локально проверены 22 теста журнала/миграции и регрессия JS на имитаторах DOM/API. Полный запуск Flask и реальная база/оборудование рабочей станции не проверены.

## Ежедневные этапы из 1С

Идемпотентные таблицы arm_stage_identity_v1, arm_stage_sync_v1, arm_stage_day_v1, arm_stage_seen_v1; версия основной схемы остаётся 2. См. [stages-sync.md](stages-sync.md).

GetStages теперь включает вложенные **Materials** и **Products**. Все данные
номенклатуры и связей записываются транзакционно в ту же SQLite. Флаг Parts
удалён: вместо него Materials содержит обязательный
`PartOptions:[{UID,Name,Priority}]` (1С; локально хранятся `part_id/name/priority`). Массив из 0 или 1 варианта
не требует выбора; 2+ вариантов означают выбор части каждого места.
`arm_part_options_v1` хранит ID и порядок вариантов, старый
`nomenclature_parts` сохранён для первоначальных локальных данных.
Запрос `GetNomenclature` больше не поддерживается; остатки,
партии и ячейки не синхронизируются этой функцией.

## Совместимость после удаления складских отборов (10.12.2026)

Экран и HTTP-контракт с 1С больше **не запрашивают** склады/ячейки (`GetWarehouses`, `GetWarehouseCells` удалены). Новый запрос записи взвешивания не содержит `locations`; каталог `/api/weighings` возвращает остатки без полей `warehouse`/`cell`, суммирование партий делается по выбранному этапу. Прежние таблицы `warehouses`, `warehouse_cells`, `weighing_locations` и FK из `stock_balances.cell_id` сохранены в версии 2 **ради истории и существующих данных**. Исторический payload с `locations` принимается для повторной отправки UUID; прежние снимки возвращаются по историческим записям. Для будущего импорта новых остатков из 1С без склада/ячейки необходимо отдельно спроектировать безопасную миграцию с резервной копией, сверкой FK, сохранением журнала и outbox.
