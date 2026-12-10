# CHANGELOG — подтверждённая история проекта

**Срез:** 10.12.2026. Источник хронологии — закрытые/объединённые GitHub Pull Requests репозитория `dizumenkov/arm-obvalka` и последние решения текущего обсуждения. **История не доказывает, что 1С/оборудование уже введены в эксплуатацию**.

## 2026-12-10 — отказ от складов и ячеек (PR #35)

- Удалены `GetWarehouses` и `GetWarehouseCells` из разрешённых типов клиента 1С.
- С экрана убраны кнопка и диалог «Склады / ячейки», переключатель дополнительного отбора по этапу и отображение мест хранения партий.
- Остаток партии теперь суммируется по всем прежним ячейкам, но только для выбранного этапа. `/api/weighings` не отдаёт места хранения в каталоге.
- Новый POST взвешивания не отправляет `locations`; прежние payload, сохранённые записи и UUID/outbox остаются совместимы.
- Физические таблицы складов/ячеек SQLite v2 сохранены во избежание потери истории. Последующая загрузка остатков 1С без ячеек потребует отдельной безопасной миграции.
- Добавлены API-, SQLite-, UI- и транспортные тесты. Сквозной обмен остатков с 1С не объявлен готовым.

## 2026-12-10 — единый PascalCase полей Data (PR #29)

- Переименованы поля всех используемых Data в POST-обмене с 1С: GetIdentity/ GetStages / Ping / клиентские ApplyOperation и проверка квитанции. Весь вложенный Data, включая PartOptions, требует PascalCase.
- Внешние поля `Type/User/Request_ID/Data/Result/Description`, локальные SQLite и Flask JSON остались без изменений.
- На стороне 1С необходимо обновить BSL отдельно: совместимость с реальной публикацией **не проверена**.

## 2026-12-10 — актуализация рабочего контекста

- Сверены обсуждение, `main` после PR #27, существующие Python/JS-модули, тесты и исторические документы.
- Создана каноническая документационная структура `project/README.md`, `project/docs/{PROJECT_STATE,ARCHITECTURE,REQUIREMENTS,DECISIONS,NEXT_STEPS,CHANGELOG}.md` и карта кода `project/src/README.md`.
- Явно разделены **реализованный код Python**, **неподтверждённая сторона 1С**, **не проверенные реальные весы** и **согласованные, но незавершённые учётные операции**.
- Реальные исходники **не перемещались** и логика приложения этим обновлением не изменялась.

## 2026-12-09 — окончательный на данный момент контракт этапов и UI

| PR | Подтверждённое изменение | Результат |
|---|---|---|
| [#17](https://github.com/dizumenkov/arm-obvalka/pull/17) | POST-клиент 1С, конверт `Type/User/Request_ID/Data`, имя общего модуля `АРМHTTPСервер` | Есть транспорт/каркас, **не** готовые BSL-прикладные операции |
| [#18](https://github.com/dizumenkov/arm-obvalka/pull/18) | Корректный UTF‑8 для кириллицы в HTTP Basic | Клиент без редиректов, с обработкой JSON/текста/HTML/XML |
| [#19](https://github.com/dizumenkov/arm-obvalka/pull/19) | Постоянный `workstation_id` в `instance/workstation.json`, поле/копирование | ID установки, без изменения существующих UUID |
| [#20](https://github.com/dizumenkov/arm-obvalka/pull/20) | Компактное расположение UID между кнопками «Клавиатура» и «Отмена» | UI |
| [#21](https://github.com/dizumenkov/arm-obvalka/pull/21) | Ежедневные `GetIdentity`/`GetStages`, fallback вчера, retry 5 минут, ручная кнопка, удержание отработанного этапа, удаление после 30 дней без ссылок | Реализовано **на стороне Python** |
| [#22](https://github.com/dizumenkov/arm-obvalka/pull/22) | Удалена пагинация `GetStages` | Только полный массив этапов (имя ключа впоследствии унифицировано до `Data.Items`) |
| [#23](https://github.com/dizumenkov/arm-obvalka/pull/23) | `Materials`/`Products` в каждом этапе, связи с UID и приоритет кнопок | Импорт в SQLite транзакцией |
| [#24](https://github.com/dizumenkov/arm-obvalka/pull/24) | Удалён `GetNomenclature`, `Parts` заменён `PartOptions:[{id,name,priority}]` | Части выбираются при **2+** вариантах, ID и исторические имена сохранены |
| [#25](https://github.com/dizumenkov/arm-obvalka/pull/25) | Причины блокировки на кнопках «Взвесить» по порядку выбора | Вход: этап/номенклатура/партия/части/весы; выход: этап/продукция/весы |
| [#26](https://github.com/dizumenkov/arm-obvalka/pull/26) | Disabled «Взвесить» — **серый**, активный — жёлтый | Подпись причины сохранена |
| [#27](https://github.com/dizumenkov/arm-obvalka/pull/27) | Полностью исключён код этапа | Только **UID и имя** в GetStages, SQLite и UI; сохранена история, номер партии ГП использует фрагмент UID |

**Последний merge в этом историческом разделе (PR #17–27):** [`8875582795509b516a92df7565d39aa9d6c15671`](https://github.com/dizumenkov/arm-obvalka/commit/8875582795509b516a92df7565d39aa9d6c15671).  
**Ранее подтверждённая проверка исходного приложения:** [CI PR #27](https://github.com/dizumenkov/arm-obvalka/actions/runs/48297259186) — **185 Python-тестов, 9 JavaScript-тестов**, синтаксические проверки JS успешны. Эти проверки **не являются** тестами реальной 1С или физических весов.

## 2026-12-08 — локальный АРМ, весы, журналы

| PR | Изменение |
|---|---|
| [#2](https://github.com/dizumenkov/arm-obvalka/pull/2) | Полноэкранная компоновка 1920×1080 |
| [#3](https://github.com/dizumenkov/arm-obvalka/pull/3) | Локальные настройки рабочего места |
| [#4](https://github.com/dizumenkov/arm-obvalka/pull/4) | Начальная реализация автономной SQLite-очереди и `scales_client` |
| [#5](https://github.com/dizumenkov/arm-obvalka/pull/5) | Revert первоначальной интеграции (историческое промежуточное изменение, **не финальное состояние**) |
| [#6](https://github.com/dizumenkov/arm-obvalka/pull/6) | Перенос основы `scales_client` / SQLite в `main` |
| [#7](https://github.com/dizumenkov/arm-obvalka/pull/7) | `ScaleClient`, Масса-К COM/USB, диагностика |
| [#8](https://github.com/dizumenkov/arm-obvalka/pull/8) | MassaGateway WebSocket |
| [#9](https://github.com/dizumenkov/arm-obvalka/pull/9) | Тензо-М/C2, Controller 5, ручной ввод, показания весов |
| [#10](https://github.com/dizumenkov/arm-obvalka/pull/10) | Корректная доступность кнопки взвешивания для физических весов |
| [#11](https://github.com/dizumenkov/arm-obvalka/pull/11) | Постоянные журналы SQLite, очистка подтверждённых операций, одинаковая высота журналов |
| [#12](https://github.com/dizumenkov/arm-obvalka/pull/12) | Раскладка блока взвешивания, формат массы, сохранение мест |
| [#13](https://github.com/dizumenkov/arm-obvalka/pull/13) | Счётчик мест, колонка «Мест», удаление легенды |
| [#14](https://github.com/dizumenkov/arm-obvalka/pull/14) | Удаление нижней общей строки SQLite |
| [#15](https://github.com/dizumenkov/arm-obvalka/pull/15) | Реляционная SQLite v2 и миграция журналов |
| [#16](https://github.com/dizumenkov/arm-obvalka/pull/16) | Единый SSE-поток показаний двух панелей |

Примечание: хронология PR #4/#5/#6 включает перенос и отмену промежуточных изменений; **не интерпретировать каждое закрытие PR как сохранение всех его строк в текущем HEAD**. Каноническим доказательством реализации является текущий `main`.

## 2026-12-04 — стартовые исправления

- [PR #1](https://github.com/dizumenkov/arm-obvalka/pull/1): порт разработки Flask исправлен на 8080.

## Правила ведения журнала

- Добавлять новую запись **после** подтверждённого merge/доставленного артефакта, указывать PR/CI и ограничения проверки.
- Для изменения контракта 1С обновлять [`ARCHITECTURE.md`](ARCHITECTURE.md), [`REQUIREMENTS.md`](REQUIREMENTS.md) и таблицу отменённых вариантов в [`DECISIONS.md`](DECISIONS.md).
- Для исправления багов добавлять **критерий проверки** и не списывать риск внешней интеграции только потому, что unit-тест успешен.
- Длинные архитектурные гипотезы не дублировать здесь: выносить в [`NEXT_STEPS.md`](NEXT_STEPS.md) и `DECISIONS.md`.

## 2026-12-10 — рабочие Ping и GetIdentity (подтверждение пользователя)

- Пользователь подтвердил, что обмены `Ping` и `GetIdentity` работают в текущем проекте.
- Статус помечен как **«рабочий, по подтверждению пользователя»**, не как независимый интеграционный тест: реальные трассы HTTP и код опубликованной обработки BSL пока не вложены в репозиторий.
- `GetStages` ещё не подтверждён рабочим с реальной 1С; исторический контракт PR #30: запрос `Data.database_id/workstation_id/date`, ответ `Data.items`, элементы и `Priority` в PascalCase. Оба имени исправлены последующими решениями.
- Кода Python или 1С этим документальным обновлением не меняли.

## 2026-12-10 — унификация полей запроса GetStages (текущее решение)

- По новой инструкции пользователя `GetStages` отправляет `Data.DatabaseUID`, `Data.WorkstationUID`, `Data.Date` — как прочие запросы 1С. Исключение с `database_id/workstation_id/date`, введённое PR #30, отменено.
- На том этапе формат ответа **не менялся**: использовался `Data.items`. По следующему указанию пользователя ключ массива переименован в `Data.Items`; вложенные поля не менялись.
- Обновлены `arm_one_c.py`, `arm_stages.py`, тесты и документация. Добавлен `check_getstages.py` для живой проверки JSON-запросов/ответов и валидации без изменения SQLite.
- `Ping` и `GetIdentity` остаются рабочими по подтверждению пользователя; `GetStages` ещё ожидает теста с реальной 1С.

## 2026-12-10 — единый PascalCase в ответе GetStages (актуальный контракт)

- По запросу пользователя `Data.items` в успешном ответе `GetStages` заменено на **`Data.Items`** (PascalCase).
- Исправлены `decode_response` в `arm_one_c.py`, синхронизация в `arm_stages.py`, живой проверочный скрипт `check_getstages.py`, unit-/HTTP-тесты и документация.
- При `Result=OK` `Data` должен иметь ровно ключ `Items` с массивом (в том числе пустым). Старое поле `items` и смешанная нотация отклоняются; ошибки `Result=ERROR` не менялись.
- Запрос остаётся `Data.DatabaseUID/WorkstationUID/Date`; вложенные `UID/Name/PartOptions/Priority` в PascalCase. Внутренние SQLite, Flask JSON и рабочие вызовы `Ping`/`GetIdentity` не менялись.
- Сообщение пользователя о работе `Ping`/`GetIdentity` сохраняется; работа реального `GetStages` ещё не заявлена без запуска проверочного скрипта с 1С.
