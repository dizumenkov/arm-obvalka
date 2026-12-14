# ARCHITECTURE — действующая архитектура и интерфейсы

**Проверено:** 10.12.2026 по `main` @ `8875582795509b516a92df7565d39aa9d6c15671`. **Важно:** описывается **реально существующий Python/JS-код**; внешние методы 1С могут отсутствовать. Сведения в старом `docs/architecture.md` о «предлагаемых API» не переопределяют существующие маршруты.

## 1. Схема компонентов

```mermaid
flowchart TD
    U["Оператор / браузер\nHTML, JS, CSS"] -->|"same-origin HTTP JSON"| F["Flask: app.py + arm_settings.py"]
    U <-->|"EventSource SSE ~500 мс"| SSE["arm_scale_stream.py"]
    SSE --> RT["arm_scale_runtime.py"]
    F --> RT
    RT --> SC["scales_client\nserial A0/C2; MassaGateway WS; Controller 5 OLE; demo"]
    F --> J["arm_journal.py\nвалидация и запись"]
    J --> DB[("SQLite arm_outbox.sqlite3\nжурнал + каталоги + очередь")]
    F --> ST["arm_stages.py\nдневные снимки и fallback"]
    ST --> DB
    ST --> C["arm_one_c.py\nPOST JSON + HTTP Basic UTF‑8"]
    C -. "GetIdentity/GetStages: при наличии рабочих BSL" .-> ONE["1С:УНФ HTTP-сервис\n/hs/arm/work/obvalka"]
    J --> Q["arm_outbox.py"]
    Q --> DB
    Q -. "не реализован worker отправки" .-> ONE
    F --> CFG[("instance/settings.json")]
    F --> IDENT[("instance/workstation.json")]
```

- Браузер **не** общается с 1С и не содержит её пароль/сетевую конфигурацию.
- Flask контролирует серверное показание, проверяет реквизиты и транзакционно сохраняет взвешивание вместе с outbox.
- `arm_stages.py` — отдельный клиент **чтения** этапов 1С и их вложенного ассортимента; он **не** пересылает взвешивания.
- `ScaleRuntime` — процессный менеджер текущих показаний. Реализованы ограниченные аппаратные профили, но не подтверждены на целевом оборудовании.

## 2. Фактическая файловая структура

**Рабочие модули в корне репозитория:**

```text
app.py                      Flask app и /api/health
run.py                      Waitress, 127.0.0.1:8000 по умолчанию
arm_settings.py             Flask API, settings, guard, проверки
arm_identity.py             постоянный workstation_id
arm_one_c.py                POST-клиент 1С и валидатор конверта
arm_stages.py               GetIdentity/GetStages, дневные снимки, retry
arm_materials.py            GetMaterials, UID партий, нулевой остаток при пропуске
arm_journal.py              журнал, запись/удаление, очистка
arm_relational.py           SQLite v2, справочники, миграция
arm_outbox.py               очередь с идемпотентностью и неопределённым исходом
arm_scale_runtime.py        опрос / свежесть показаний
arm_scale_stream.py         SSE-события
arm_catalog.json            однократное демо-заполнение новой БД
scales_client/              драйверы, модель показания, протоколы
templates/index.html        страница АРМ и диалоги
static/js/arm.js            выборы, кнопки, журнал, SSE
static/js/settings.js       настройки и клавиатура
static/js/workstation_identity.js  UUID и копирование
static/css/                 интерфейс и режим станции
tests/                      pytest и Node UI-тесты
docs/                       историческая / предметная документация
project/                    актуальный рабочий контекст, НЕ runtime
instance/                   локальные данные, исключены из Git
```

`project/src/` — [карта существующих модулей](../src/README.md), не перемещённый пакет.

## 3. Файлы и идентификаторы

| Объект | Где живёт | Назначение |
|---|---|---|
| `instance/settings.json` | файл сервера | настройки весов, URL/логин/пароль 1С, настройки SQLite; пароль без шифрования |
| `instance/workstation.json` | файл сервера | постоянный UUID4 этой установки; нельзя копировать на другую |
| `instance/arm_outbox.sqlite3` | долговечная SQLite | схема v2, справочники, снимки этапов, взвешивания, операции очереди |
| `instance/arm_cache.sqlite3` | отдельная опциональная SQLite | пока проверка открытия/структуры, не действующий импорт справочников 1С |
| `database_id` | `GetIdentity` / `arm_stage_identity_v1` | идентификатор конкретной информационной базы 1С |
| `workstation_id` | `arm_identity.py` | идентификатор установки АРМ, не сотрудника |
| `Data.Items[].UID` ↔ локальный `stage.id` | 1С ↔ SQLite | единственный ключ этапа (UID); **stage.code отсутствует** |
| `Materials[].UID` / `Products[].UID` | 1С/SQLite | постоянные идентификаторы номенклатуры |
| `Data.Items[].Materials[].PartOptions[].UID` | 1С/SQLite | стабильный строковый идентификатор части; во внутренней модели имя `id`, в текущем валидаторе **не обязан быть UUID** |
| `Request_ID` | один HTTP-запрос к 1С | корреляция, ответ должен содержать то же значение |
| `operation_id` | локальная операция outbox | постоянный UUID, **не** создавать новый при подтверждаемом повторе |

`production_stages` содержит `id,name,daily,position,active`. Старую колонку `code` код схемы v2 удаляет при открытии, без изменения ссылок. Для новых этапов `GetStages` требует UUID в `id`; исторические демо-ID вида `g` остаются для сохранения старой истории.

## 4. HTTP API браузер ↔ Flask

Все пути относительно того же origin, с которого открыт АРМ.

| Метод | Маршрут | Фактическая роль |
|---|---|---|
| GET | `/` | HTML рабочего места |
| GET | `/api/health` | статический ответ `status=ok, mode=local_sqlite`; флаги подключения не измеряются |
| GET | `/api/workstation/identity` | постоянный UUID установки, `no-store`, локальный доступ |
| GET | `/api/workstation/scales` | безопасные поля устройств (`id,name,color,source`) и настройки выбора вход/выход |
| GET | `/api/workstation/scales/{id}/reading` | единичное диагностическое показание |
| GET | `/api/workstation/scales/stream?id=s1&id=s2` | SSE для 1–2 **разных** ID; запросы идут одной сессией, только физические весы |
| GET | `/api/weighings` | текущий производственный день: `records`, `catalog`, счётчики очереди, `stage_sync`; запускает монитор этапов |
| POST | `/api/weighings` | новое взвешивание → проверка, серверный вес и запись в журнал + outbox |
| DELETE | `/api/weighings/{uuid}` | логическое удаление и операция очереди; тело JSON `{}` |
| GET | `/api/settings` | настройки без пароля; `password_set` |
| PUT | `/api/settings` | полный объект настроек, проверка и атомарная замена файла |
| POST | `/api/settings/test/one-c` | **POST Ping**, не простой GET сайта; диагностика по переданной конфигурации |
| POST | `/api/settings/test/scale` | проверка конфигурации весов |
| POST | `/api/settings/test/cache` | проверка базы кэша и постоянного журнала |
| POST | `/api/settings/refresh-stages` | принудительный `GetIdentity` → `GetStages` с сохранёнными реквизитами |
| POST | `/api/settings/refresh-materials` | ручной импорт полного снимка `GetMaterials` по активным этапам, атомарное обновление партий и остатков |

**Граница доступа:** всё, кроме выдачи безопасных метаданных `/api/workstation/scales`, защищено проверкой loopback `remote_addr` и локального `Host` в `arm_settings.py` / `arm_identity.py`. Для модифицирующих настроечных/журнальных запросов нужен JSON и `X-ARM-Settings: 1`, с проверкой `Origin` при его наличии. Это **не заменяет аутентификацию**. Типичный запуск Waitress — `127.0.0.1:8000`. Размещение через прокси или в общей сети без отдельной защиты не принято.

### Тело сохранения взвешивания

```json
{
  "id": "1f724838-2cae-4b95-9cb9-d8af500d9998",
  "day": "2026-12-09",
  "kind": "in",
  "stage": "c38f617c-3e35-4326-bfc5-0bd44f37b104",
  "item": "PARTY-001",
  "name": "Полутуша говяжья",
  "party": "PARTY-001",
  "scale": "s1",
  "weight_kg": "125.340",
  "places": 2,
  "parts": [
    "564a4ab3-21b9-4ce8-b77a-3fe360f2a291",
    "a2c9011b-1b26-44d3-805d-a5a102596eb4"
  ]
}
```

Это **пример структуры**, не доказательство существования показанных партии, остатка и UID в 1С. Для `kind=out`: `places=null`, `parts=[]`; `item` — UID продукции. Значение `parts` у привязанной к 1С номенклатуры — **ID частей**, а не названия. Для старых локальных демоданных возможны имена частей (историческая совместимость). При 0–1 варианте частей передаётся пустой массив. Физическую массу Flask берёт из текущего серверного показания и сверяет с полученной строкой, а не доверяет браузеру.

При сохранении проверяются стадия, каталог, партия на выбранном этапе, количество мест, части и день. Для новых записей `locations` не требуется и не передаётся UI. Старые payload с `locations` принимаются для совместимости и прежних UUID. Ответ содержит `id`, `record`, признак `replayed`; новая запись — HTTP 201, идемпотентный повтор — 200; конфликт — 409. При потере ответа клиент может повторить **исходный UUID и payload**.

## 5. Обмен Flask → 1С: единственный рабочий POST-маршрут

**Утверждённый клиентский контракт; не подтверждено исполнение на стороне 1С.** Настраивается корневой `base_url = https://server/base/hs/arm`; `OneCClient` вызывает `POST {base_url}/work/obvalka`. Не добавлять `/work/obvalka` в настройку дважды.

Заголовки: `Content-Type: application/json; charset=utf-8`, `Accept: application/json, text/plain, text/html, application/xml`; HTTP Basic технического пользователя, UTF‑8 перед Base64; HTTPS с проверкой сертификата, **редиректы отклоняются**. Верхний `User` — необязательный код сотрудника, **не** Basic username.

### Сначала GetIdentity

```json
{
  "Type": "GetIdentity",
  "User": "",
  "Request_ID": "6f0372ce-3eba-4df1-a42f-a35c35b84f45",
  "Data": {
    "WorkstationUID": "997af637-c3b6-42ed-8dc1-37c76e0312fb"
  }
}
```

Успешный JSON `Data` должен содержать `DatabaseUID` (UUID), `Timezone` (IANA) и `ProductionDayStart` (HH:mm:ss). При несовпадении ранее связанной базы запрос отклоняется, без тихой перепривязки.

### Затем GetStages — **один полный список, без пагинации**

```json
{
  "Type": "GetStages",
  "User": "",
  "Request_ID": "fd43da46-c9a5-4456-9ee3-e010ad349a62",
  "Data": {
    "DatabaseUID": "88cbf629-5727-413c-bd1f-209ff4500a9c",
    "WorkstationUID": "997af637-c3b6-42ed-8dc1-37c76e0312fb",
    "Date": "2026-12-10"
  }
}
```

Пример успешного ответа (`Request_ID` тот же):

```json
{
  "Result": "OK",
  "Request_ID": "fd43da46-c9a5-4456-9ee3-e010ad349a62",
  "Data": {
    "Items": [
      {
        "UID": "c38f617c-3e35-4326-bfc5-0bd44f37b104",
        "Name": "Обвалка говядины",
        "Daily": true,
        "Position": 1,
        "Active": true,
        "Materials": [
          {
            "UID": "4a1ea061-432c-4088-a0c2-e1b622cb51aa",
            "Name": "Полутуша говяжья",
            "PartOptions": [
              {"UID": "a2c9011b-1b26-44d3-805d-a5a102596eb4", "Name": "Зад", "Priority": 2},
              {"UID": "564a4ab3-21b9-4ce8-b77a-3fe360f2a291", "Name": "Перед", "Priority": 1}
            ]
          },
          {
            "UID": "e19f04f4-48f8-493d-9b88-cb5fd01c8478",
            "Name": "Грудинка говяжья",
            "PartOptions": []
          }
        ],
        "Products": [
          {"UID": "5327ef87-09ef-4a7d-8d2d-96d2b8ee5e0e",
           "Name": "Лопатка говяжья б/к",
            "FullName": "Лопатка говяжья бескостная охлаждённая",
            "GTIN": "04601234567893", "Position": 1}
        ]
      }
    ]
  },
  "Description": ""
}
```

**Обязательные поля:** `Data.Items` — массив; каждый этап — `UID` UUID, `Name`, `Daily` boolean, `Position` positive int, `Materials` и `Products` массивы; `Active` опционален (по умолчанию true). Материал — `UID` UUID, `Name`, **обязательный** `PartOptions` (0–99 объектов `{UID,Name,Priority}`). `PartOptions.UID` — стабильная непустая строка; `Priority` — положительное целое, сортировка по нему и далее по `UID`. Продукт — `UID` UUID, `Name`, обязательные строки `FullName` и `GTIN` и `Position` positive int. Пустое FullName заменяется на Name; GTIN не нормализуется. Последнее вхождение UID в порядке Data.Items определяет FullName/GTIN, в том числе при Active=false; связи неактивного этапа не импортируются. Одинаковый UID не может в одном ответе иметь противоречивое имя/тип/набор частей; дубли в одном массиве запрещены.

**Устаревшие поля запрещены:** `stage.code`, старые `items/id/name/daily/position/active`, `Materials[].Parts`, строковый `PartOptions`, старые поля `PartOptions[].id/name/priority`, запрос `GetNomenclature`, `cursor`/`limit` и `next_cursor`/`complete` для `GetStages`. `Data` полного успешного ответа содержит только `Items`. Пустой `Items=[]` — успешная полная выборка без этапов. Недостоверные/незавершённые ответы не заменяют локальный список.

`GetStages` определяет **ассортимент**, но не остаток, партии, склады или права учёта. Разрешённые типы в `OneCClient.REQUEST_TYPES` помимо `GetStages` включают `Ping`, `GetIdentity`, `GetBatches`, `GetMaterials`, `GetProducts`, `GetWeighings`, `ApplyOperation`, `GetOperationStatus`, `GetReport`, `GetExport`; **наличие имени в allowlist не означает реализованный автоматический workflow**.

### Паскаль-регистр всего Data

В запросах и ответах весь блок `Data` для 1С использует **PascalCase**, включая вложенные
объекты. Идентификаторы: `DatabaseUID`, `WorkstationUID`,
`OperationUID`, `EntityUID`, `UID`. Запрос этапов:
`DatabaseUID`, `WorkstationUID`, `Date`; запрос идентичности:
`WorkstationUID`; ответ идентичности:
`DatabaseUID`, `Timezone`, `ProductionDayStart`.
`Ping` при успехе возвращает `Data.Ready`.
Непосредственно для будущих `ApplyOperation` и `GetOperationStatus`
клиент проверяет `OperationUID`, `Action`, `Payload`,
`ReferenceOrigin`, `OperationStatus`, `AppliedAt` вместе с
идентификаторами. Для остальных типов запросов схема полей ещё
не определена, но правило PascalCase обязательно.

Внешний конверт `Type/User/Request_ID/Data/Result/Description` остаётся
без изменений. Новое правило проверяется рекурсивно в клиенте при
отправке и чтении JSON-ответов. Серверный BSL подлежит отдельному
обновлению. Локальные JSON `/api/weighings`, настройки, SQLite и
внутренние Python-модели остаются в прежнем формате.

### Ответы и ограничения транспорта

JSON-конверт: `Result = OK|ERROR|WAIT`, `Request_ID`, `Data`, `Description`. `OneCClient` сверяет Request_ID, HTTP-статус, MIME/UTF‑8, предел тела запроса 1 MiB и ответа 8 MiB. `ERROR`, `WAIT` и транспортные ошибки не подтверждают загрузку справочника или применение операции. `text/html` доступен для изолированного просмотра, не для подтверждения учётной операции. `Ping` может сообщать `ready=false` даже при HTTP 200; это лишь доступность каркаса.

## 6. SSE и весы

- `GET /api/workstation/scales/stream`: один `EventSource` на 1–2 уникальных физических ID, показания каждые приблизительно 500 мс (включая неизменённое значение).
- Контент `text/event-stream`; клиент получает `sent_ms` и словарь `readings` по ID. Событие `settings` требует переоткрытия потока.
- TTL актуальности, стабильность, перегруз и ошибки проверяются и в браузере, и на сервере при `POST`; истечение TTL обнуляет показание для сохранения, не заменяется последним весом.
- При обрыве соединения переподключение ориентировочно через 1 с; поток ограничен 120 с, одновременно не больше двух сессий на процесс. Waitress — 8 потоков.
- `demo` — **ручной ввод**, не случайный вес. `controller5` — только Windows, `pywin32` отдельно.

## 7. SQLite — долговечные связи и границы транзакции

`PRAGMA user_version = 2`, принудительно проверяются FK. В `instance/arm_outbox.sqlite3` живут:

- Основные: `production_stages`, `nomenclature`, `batches`, `warehouses`, `warehouse_cells`, `stock_balances`, `stage_products`, `stage_materials`, `nomenclature_parts` (старый локальный вид).
- Учёт: `weighings`, `weighing_parts` (исторические имена), `weighing_locations`, `arm_weighing_part_uid_v1` (стабильные ID частей).
- Этапы: `arm_stage_identity_v1`, `arm_stage_sync_v1`, `arm_stage_day_v1` (live/fallback/retained), `arm_stage_seen_v1` и `arm_part_options_v1`.
- Очередь: `arm_outbox_v1` с `pending/uncertain/synced/conflict`, `operation_id` и неизменной историей/квитанциями.

Сервер хранит массу как **целые нанокилограммы (1 кг = 10⁹ nkg)**, API — десятичная строка, интерфейс показывает один знак после точки. Выбор этапов и их связанных `Materials/Products` записывается единой транзакцией. Создание взвешивания и операция outbox — тоже одной транзакцией, но **отдельной** от синхронизации этапов.

Для `GetStages` действует сохранение вчерашнего списка на ошибке, повтор через 300 с и удержание уже использованного сегодня этапа в конце выбора. Через 30 дней без появления этап может удаляться только при отсутствии ссылок из журнала и необходимых снимков.

**Миграция `code`:** для старой версии SQLite 2 выполняется `ALTER TABLE production_stages DROP COLUMN code`. Поэтому резервная копия и проверка SQLite версии на целевой ОС обязательны. Нормальная работа и совместимость проверены тестами, **не производственной базой заказчика**.

## 8. Безопасность и незавершённая интеграция

- Нет логина и ролей оператора: локальный guard — временное ограничение, а не авторизация.
- Пароль 1С хранится без шифрования на диске (не возвращается браузеру), HTTP Basic предполагает HTTPS и строгую проверку сертификата.
- Внешняя обработка и общий модуль 1С из доступного архива `arm_1c_integration_v2` имеют старый контракт (код этапа, пагинация, `GetNomenclature`); `GetIdentity` / `GetStages` в нём заглушки. Актуальной реализации BSL в репозитории **нет**.
- Доставка outbox / квитанции, актуальные остатки и партии, межпостовые конфликты, права и наблюдаемость **не реализованы/не подтверждены**.
- Новую архитектуру реального обмена описывает [`NEXT_STEPS.md`](NEXT_STEPS.md); старые альтернативные маршруты `/operations` из исторических заметок — **не действующий контракт клиента**.

**Исходники:** [`arm_settings.py`](../../arm_settings.py), [`arm_one_c.py`](../../arm_one_c.py), [`arm_stages.py`](../../arm_stages.py), [`arm_relational.py`](../../arm_relational.py), [`arm_journal.py`](../../arm_journal.py), [`arm_scale_stream.py`](../../arm_scale_stream.py).


### Уточнение GetStages от 10.12.2026

Уточнение от 10.12.2026: запрос GetStages теперь `Data={DatabaseUID,WorkstationUID,Date}` в едином PascalCase. Это заменяет кратковременное правило PR #30 с `database_id/workstation_id/date`. По последнему указанию пользователя успешный ответ теперь `Data={Items:[...]}` (PascalCase); ранее принятое `items` устарело. Вложенные этапы, Materials, Products, PartOptions и `Priority` — PascalCase. Остальные методы не меняются. Реальная проверка 1С ещё требуется.

### Проверка JSON-контракта на 1С

Для диагностики есть `check_getstages.py`. Он выполняет `GetIdentity` → `GetStages`, печатает фактический JSON-запрос и ответ, проверяет валидность структуры; при необходимости дата задаётся `--date YYYY-MM-DD`. Локальная база SQLite не обновляется.

### Актуальная форма GetStages (окончательная унификация 10.12.2026)

- **Запрос:** `Data={DatabaseUID,WorkstationUID,Date}`.
- **Успешный ответ:** `Data={Items:[...]}`; все поля вложенных этапов, сырья, продуктов и вариантов частей — PascalCase.
- **Устаревший ответ:** `Data.items` теперь считается нарушением контракта, даже если массив непуст. Успешный пустой список — `Data.Items=[]`.
- Диагностика: `python check_getstages.py --date YYYY-MM-DD`. Внутренние SQLite и Flask API не переименовываются.

### Решение об исключении складов/ячеек (10.12.2026)

`GetWarehouses` и `GetWarehouseCells` удалены из `OneCClient.REQUEST_TYPES`. На экране отсутствуют кнопка/диалог настройки складов и ячеек, переключатель отбора по этапу и подписи мест хранения партий. Контекст этапа задаётся текущей выбранной кнопкой этапа, а суммарный остаток по партии вычисляется из всех локальных строк `stock_balances` данного этапа. JSON каталога больше не содержит полей `warehouse` и `cell`; новые POST взвешиваний не содержат `locations`.

**Совместимость:** версия SQLite остаётся 2. Внутренние таблицы `warehouses`, `warehouse_cells` и `weighing_locations` не удаляются, чтобы сохранить существующие остатки и исторические записи. Для будущего импорта остатков из 1С *без складов и ячеек* потребуется отдельное безопасное изменение схемы/загрузчика с бэкапом и тестами.

### GetMaterials — отдельный обмен партиями и остатками (10.12.2026)

После успешного `GetStages` оператор может вручную вызвать `GetMaterials` кнопкой «Обновить сырьё» в настройках 1С. Клиент отправляет по каждому активному этапу `{DatabaseUID,WorkstationUID,Date,StageUID}` и ожидает `Result="OK"`, `Data.Items=[{UID,Batches:[{UID,Name,Date,Weight}]}]`. Это **полный снимок по этапу**, не часть `GetStages`; только известные UID сырья, точные UID партий и весы в кг, дата партии `YYYY-MM-DD`.

После проверки всех ответов единая SQLite-транзакция **обнуляет остатки отсутствующих UID номенклатуры и партий для соответствующего этапа**, затем обновляет все полученные партии. UID/история/outbox сохраняются. HTTP/JSON/вес/дата/несоответствие UID/ошибка или WAIT прекращают импорт **до** изменений локальных остатков. Технический ключ cell_id в исторической SQLite v2 заполняется фиксированной невидимой записью без реального склада/ячейки; UI и HTTP-методы складов не возвращены. Реальное BSL и политика TTL/резервирования по нескольким АРМ всё ещё не подтверждены. См. [docs/materials-sync.md](../../docs/materials-sync.md).

### GetMaterials.Batches[].Description (11.12.2026)

В ответе `GetMaterials.Data.Items[].Batches[]` принимается `Description` — дополнительное многострочное описание (строка до 65536 символов, для старого API допускается отсутствие = пустая строка). При валидном полном снимке описание сохраняется **по UID партии** в `batches.description` (добавление столбца к существующей SQLite v2 без потери данных), доступно в `/api/weighings` по пути `catalog.stock[].partyDescription`. UI в таблице партий выводит под названием/датой меньшим шрифтом с `white-space:pre-wrap` и HTML-экранированием. Исторический UID/описание отсутствующей партии не удаляется при обнулении остатков. Неверный тип `Description` — отказ снимка без обновления локального каталога.
