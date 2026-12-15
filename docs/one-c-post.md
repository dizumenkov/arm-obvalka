# Обмен с 1С: POST-конверт 2.0

## Имена объектов 1С

Общий модуль: **АРМHTTPСервер**. Во всех BSL-файлах и дальнейших изменениях использовать это имя. Файл обновлённого комплекта: `ARMHTTPServer_CommonModule.bsl`. Сам HTTP-сервис остаётся `АРМОбвалка`, корневой URL — `arm`. Переименование общего модуля в конфигурации/расширении 1С выполняется отдельно от обновления Python.

Шаблоны: `/info/*`, HTTP GET, обработчик `URLGetInfoGetInfo`; `/work/*`, HTTP POST, обработчик `URLRunProcessing`. Рабочий сегмент — `/work/obvalka`. Прикладная логика находится во внешней обработке, зарегистрированной в БСП; её функции пока являются заготовками.

## Настройка приложения

В разделе «Сервер 1С» указать корневой адрес `https://server/base/hs/arm` (без `/v1` и `/work/obvalka`). HTTP Basic — технический пользователь и пароль. Поле «Код сотрудника» отдельно передаётся как `User`; при отсутствии используется пустая строка. Старые настройки без `user_code` читаются без ручной миграции. При смене адреса или технического пользователя сохранённый пароль нужно указать заново либо удалить.

Кнопка «Проверить связь» вызывает `OneCClient.probe()`, который выполняет POST `/work/obvalka` с полями `Type="Ping"`, `User`, новым `Request_ID` и `Data={}`.

Рабочие типы клиента: Ping, GetIdentity, GetStages, GetBatches, GetMaterials, GetProducts, GetWeighings, ApplyOperation, GetOperationStatus, GetReport, GetExport. **GetWarehouses и GetWarehouseCells удалены** из контракта и отклоняются клиентом.

## Ответы

JSON имеет поля `Result` (OK / ERROR / WAIT), `Request_ID`, `Data`, `Description`. Клиент проверяет совпадение Request_ID, HTTP-статус, формат, UTF-8 и ограничение размера. WAIT не означает завершения операции. OK с `Data.Ready=false` означает доступность каркаса, а не готовый учётный обмен.

`text/plain` и `application/xml` показываются как текст; `text/html` открывается в изолированном iframe без разрешения скриптов. Проверка сертификата включена, перенаправления отключены. Сохранённый пароль не возвращается в ответах API настроек. Общий предел ответа — 8 MiB, запроса — 1 MiB.

## Программный вызов

```python
from arm_one_c import OneCClient

client = OneCClient(config['one_c'])
response = client.call('GetStages', {
    'DatabaseUID': database_id,
    'WorkstationUID': workstation_id,
    'Date': production_day,
})
```

Для ApplyOperation передавать сохранённый `request_id`, совпадающий с `Data.OperationUID`. Не формировать новый UUID при повторе. Клиент отклоняет явно непривязанные операции `local:unbound` и локальные справочники `Data.Payload.ReferenceOrigin=local_catalog`. Автоматических повторов изменяющих операций нет. `acknowledges_operation()` выполняет необходимые проверки квитанции, но не заменяет синхронизатор и не меняет состояние SQLite.

## Границы изменения

Подключены транспорт, проверка Ping, поле кода сотрудника и просмотр разных форматов ответа. Схема SQLite, весы, SSE и очередь не изменены. Автоматическая отправка очереди, импорт справочников 1С и callback API приложения этим изменением не включаются. Существующие записи не объявляются доставленными.

Обновление: остановить приложение, выполнить `git pull --ff-only origin main`, перезапустить Flask/Waitress и обновить браузер. Установка дополнительных зависимостей не требуется. Проверка транспорта: `python -m pytest tests/test_one_c.py`. Полный тест проекта: `python -m pytest` при установленном окружении проекта.

Проверено: 50 тестов транспорта из комплекта, 3 теста его скрипта обновления, синтаксис изменённого JavaScript, совместимость новых функций настроек с прежним сохранением пароля. Полный Flask, реальный сервер 1С и компиляция BSL в этом сеансе не проверялись.

## Этапы производства

Реализован ежедневный GetStages с предварительным GetIdentity и резервным списком предыдущего дня. Правила см. в [документации](stages-sync.md).

`GetStages` возвращает полный `Data.Items` одним ответом; `Cursor`/`Limit` и старые `cursor`/`limit`, `next_cursor`/`complete` не используются. Все поля в `Data` для остальных типов 1С тоже переведены на PascalCase; внешние поля конверта остались без изменений.

## Номенклатура по этапам в GetStages

Каждый элемент `Data.Items` обязан содержать массивы `Materials`
(`UID`, `Name`, обязательный `PartOptions:[{UID,Name,Priority}]`) и
`Products` (`UID`, `Name`, `FullName`, `GTIN`, `Position`). Тип `GetNomenclature`
удалён из Python-клиента: все позиции для этапов приходят в `GetStages`.
Массив `PartOptions` из 0–1 элементов не требует выбора частей,
из 2 и более — требует выбора для каждого места. ID и приоритет
частей сохраняются в `arm_part_options_v1`, выбранные ID — в
`arm_weighing_part_uid_v1`, а исторические названия — в
`weighing_parts`. Остатки и партии по-прежнему не поступают в GetStages. Полный формат в [stages-sync.md](stages-sync.md).

В `GetStages` каждый этап передаёт `UID`, `Name`, `Daily`, `Position`, `Active`, `Materials`, `Products`; поле `code` более не принимается.

## Паскаль-регистр внутри Data (актуальный контракт)

Используется **PascalCase** (`UID`, `Name`, `PartOptions`), а не старые
`snake_case`/нижний регистр. Применяется **рекурсивно**, в том числе к
вложенному `Payload` у `ApplyOperation` и к `Data` любого ответа 1С.
Суффиксы `Id`, `ID`, `Uid` не допускаются: только `UID`.
Внешние поля `Type`, `User`, `Request_ID`, `Data`, `Result`,
`Description` остаются прежними.

| Тип | Поля в Data |
|---|---|
| Ping (ответ) | `Ready`; для ожидания допустимо `RetryAfterSeconds` |
| GetIdentity (запрос) | `WorkstationUID` |
| GetIdentity (ответ) | `DatabaseUID`, `Timezone`, `ProductionDayStart` |
| GetStages (запрос) | `DatabaseUID`, `WorkstationUID`, `Date` |
| GetStages (ответ) | `Items`, затем `UID`, `Name`, `Daily`, `Position`, `Active`, `Materials`, `Products` |
| Materials | `UID`, `Name`, `PartOptions` |
| PartOptions | `UID`, `Name`, `Priority` |
| Products | `UID`, `Name`, `FullName`, `GTIN`, `Position` |
| ApplyOperation (запрос, клиент/валидатор) | `DatabaseUID`, `WorkstationUID`, `OperationUID`, `EntityUID`, `Action`, `Payload`; в Payload, в частности, `ReferenceOrigin` |
| GetOperationStatus (запрос, валидатор) | `DatabaseUID`, `WorkstationUID`, `OperationUID`, `EntityUID` (все обязательны) |
| Квитанция ApplyOperation / GetOperationStatus (валидатор) | `DatabaseUID`, `WorkstationUID`, `OperationUID`, `EntityUID`, `Action`, `OperationStatus`, `AppliedAt` |

`GetOperationStatus` и `ApplyOperation` **не** означают, что очередь уже
отправляется в реальную 1С. Их имена полей применяются к существующему
клиентскому валидатору и будущему серверному контракту, но серверные BSL
для учётной записи и worker доставки пока не подтверждены. Для прочих
типов (`GetBatches`, `GetProducts` и т. п.) действует обязательное
правило PascalCase, **их предметная схема не установлена**. HTTP-клиент
отклоняет любой нижний регистр/подчёркивание в ключах `Data`, включая
вложенные объекты. Перевода старых имён автоматически нет.

`instance/settings.json`, SQLite, Flask API и локальные журналы сохраняют
прежние ключи. Python нормализует данные полученного `Data` во внутренние
модели. На стороне 1С необходимо отдельно изменить BSL; до этого ответ
старого формата не обновит каталог и включится fallback/повтор 5 минут.


## Единый регистр GetStages (10.12.2026)

По актуальному контракту запрос GetStages содержит строго
`Data.DatabaseUID`, `Data.WorkstationUID`, `Data.Date`.
Успешный ответ содержит `Data.Items` (массив), без исключений из
общего правила PascalCase. Содержимое каждого элемента
`Items` также использует PascalCase: `UID`, `Name`, `Daily`, `Position`,
`Active`, `Materials`, `Products`, вложенные `PartOptions` с
обязательным `Priority`. Правила остальных операций 1С не меняются.

## Подтверждённые пользователем вызовы — 10.12.2026

- `Ping` — **рабочий** (по сообщению пользователя).
- `GetIdentity` — **рабочий** (по сообщению пользователя).
- `GetStages` — **ожидает реального интеграционного теста**. Его вызов выполняется по кнопке «Обновить этапы» после `GetIdentity`.

Реальные HTTP-логи и установленный BSL пока не версионированы; это не независимая приёмка.

## Проверка GetStages на реальном сервере 1С

В корне проекта выполнить `python check_getstages.py` или
`python check_getstages.py --date 2026-12-10`. Скрипт загружает
`instance/settings.json`, читает постоянный UID АРМ из
`instance/workstation.json`, отправляет `GetIdentity` и `GetStages`
с актуальными именами полей, выводит тело JSON-ответа и проверяет
`Data.Items`, `PartOptions.Priority` и остальную структуру
существующим валидатором. SQLite не изменяется; HTTP Basic пароль
не выводится. Файл UID может быть создан, если он отсутствует.

## Склады и ячейки — исключены из обмена

По решению 10.12.2026 АРМ не выполняет запросов `GetWarehouses` и `GetWarehouseCells` к 1С. На операторском экране нет выбора складов/ячеек и отдельного включаемого отбора по этапу. Партии и остатки показываются суммарно **в пределах выбранного этапа**, без фильтрации по местам хранения. Новый `POST /api/weighings` не содержит `locations`. Сервер может принять историческое поле `locations` от старого клиента при повторе его UUID; старые записи и таблицы SQLite не удаляются. Импорт реальных партий/остатков из 1С ещё не реализован; для него без мест хранения потребуется отдельное изменение схемы.

## GetMaterials — партии и остатки сырья (10.12.2026)

**Утверждённый формат ответа**: `Data.Items=[{UID,Batches:[{UID,Name,Date,Weight}]}]`. `UID` верхнего элемента — UID сырья, `Batches[].UID` — UID партии, `Weight` — остаток в килограммах. По успешному полному ответу отсутствующий UID номенклатуры (или партии) **обнуляется в остатках указанного этапа**, но сами UID/история сохраняются. `ERROR`/`WAIT`/невалидный JSON не обнуляют остатки. Вложенные ключи строго PascalCase.

Новый ручной вызов: настройки 1С → **«Обновить сырьё»**; локальный `POST /api/settings/refresh-materials` с `{}`. Требуется предварительно успешный `GetStages` за текущий день. Клиент выполняет `GetIdentity` и `GetMaterials` по каждому этапу, отправляя `DatabaseUID`, `WorkstationUID`, `Date`, `StageUID`. Все ответы применяются атомарно. Нет фонового автоматического обновления или подтверждённой серверной реализации BSL. Полный контракт и правила: [materials-sync.md](materials-sync.md).

### GetMaterials: описание партии (11.12.2026)

В ответе `GetMaterials.Data.Items[].Batches[]` добавлено поле `Description` — дополнительное многострочное описание партии. Оно сохраняется по UID партии и выводится в таблице партий на экране «Вход сырья» под номером и датой мелким шрифтом, с переносами строк. Для совместимости поле может отсутствовать: клиент использует пустую строку. Неверный тип приводит к отклонению полного снимка без обнуления остатков. Полный пример: [materials-sync.md](materials-sync.md).


## GetOperationStatus — сверка операции

Запрос АРМ → 1С (POST /hs/arm/work/obvalka). В Data обязательны ровно четыре поля: DatabaseUID, WorkstationUID, OperationUID, EntityUID. Все четыре — ненулевые UUID в стандартной строковой форме (36 символов). EntityUID — UID взвешивания; OperationUID — UID исходной операции create/delete. Для удаления они различаются. Request_ID проверки — новый идентификатор запроса, не UID исходной операции.

```json
{
  "Type": "GetOperationStatus",
  "User": "000123",
  "Request_ID": "a173afe1-0231-4de1-9305-a5c509143bc0",
  "Data": {
    "DatabaseUID": "88cbf629-5727-513c-bd1f-209ff4500a9c",
    "WorkstationUID": "1c2c50a3-ea0a-404f-b32d-8d5b617545bf",
    "OperationUID": "f320b274-36d4-4a80-9833-cf108abc8914",
    "EntityUID": "f120b274-36d4-4a80-9833-cf108abc8912"
  }
}
```

Пример подтверждения удаления:

```json
{
  "Result": "OK",
  "Request_ID": "a173afe1-0231-4de1-9305-a5c509143bc0",
  "Data": {
    "DatabaseUID": "88cbf629-5727-513c-bd1f-209ff4500a9c",
    "WorkstationUID": "1c2c50a3-ea0a-404f-b32d-8d5b617545bf",
    "OperationUID": "f320b274-36d4-4a80-9833-cf108abc8914",
    "EntityUID": "f120b274-36d4-4a80-9833-cf108abc8912",
    "Action": "delete",
    "OperationStatus": "applied",
    "AppliedAt": "2026-12-15T15:35:01+05:00"
  },
  "Description": ""
}
```

1С ищет исходную операцию по OperationUID и сверяет EntityUID, DatabaseUID и WorkstationUID. При отсутствии операции предусмотрен ответ OK/not_found, при несовпадении идентификаторов — ERROR/conflict, при незавершённой обработке — WAIT/processing. Только корректная квитанция OK/applied с HTTP 200/201, Request_ID текущего запроса, всеми четырьмя идентификаторами, Action исходной операции и AppliedAt с часовым поясом подтверждает доставку. Проверка квитанции выполняется относительно исходного Data ApplyOperation, а не только четырёх полей запроса сверки. При неопределённом результате ApplyOperation сверка должна выполняться до безопасного повтора. Повтор использует прежний OperationUID и неизменное содержимое при гарантии идемпотентности 1С.

В клиенте реализованы строгая проверка полей GetOperationStatus перед HTTP-запросом и проверка положительной квитанции. Worker автоматической отправки, обработка отрицательных статусов и серверный BSL остаются задачами интеграции.
