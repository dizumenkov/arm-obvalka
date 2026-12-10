# src — карта фактического расположения кода

**Этот каталог — индекс исходников, а не вторая копия приложения.** По просьбе сохранить структуру `project/src/` сюда добавлена карта реализации. **Работающие модули находятся на два уровня выше — в корне Git-репозитория.** Не переносите файлы без отдельного рефакторинга: текущие импорты, `run.py`, тесты и запуск зависят от корневого расположения.

| Роль | Действующий путь от корня репозитория |
|---|---|
| Flask и начальные маршруты | [`app.py`](../../app.py) |
| Windows/Linux Waitress | [`run.py`](../../run.py) |
| Настройки, Flask API и проверки | [`arm_settings.py`](../../arm_settings.py) |
| Клиент 1С и JSON-конверт | [`arm_one_c.py`](../../arm_one_c.py) |
| Ежедневные этапы + номенклатура | [`arm_stages.py`](../../arm_stages.py) |
| UID установки | [`arm_identity.py`](../../arm_identity.py) |
| Взвешивания и безопасная очистка | [`arm_journal.py`](../../arm_journal.py) |
| Реляционная SQLite v2 | [`arm_relational.py`](../../arm_relational.py) |
| Очередь идемпотентных операций | [`arm_outbox.py`](../../arm_outbox.py) |
| Текущие показания и SSE | [`arm_scale_runtime.py`](../../arm_scale_runtime.py), [`arm_scale_stream.py`](../../arm_scale_stream.py) |
| Библиотека протоколов | [`scales_client/`](../../scales_client/) |
| JavaScript рабочего экрана | [`static/js/arm.js`](../../static/js/arm.js) |
| CSS рабочего экрана | [`static/css/arm.css`](../../static/css/arm.css), [`static/css/workstation.css`](../../static/css/workstation.css) |
| Настройки и UID в браузере | [`static/js/settings.js`](../../static/js/settings.js), [`static/js/workstation_identity.js`](../../static/js/workstation_identity.js) |
| HTML-шаблон | [`templates/index.html`](../../templates/index.html) |
| Демонстрационный исходный каталог | [`arm_catalog.json`](../../arm_catalog.json) |
| Тесты и CI | [`tests/`](../../tests/), [`.github/workflows/tests.yml`](../../.github/workflows/tests.yml) |

**Правило для новых задач:** изменения вносить в существующие исходники в корне; `project/` использовать для актуальной документации. Перемещение кода в `project/src/` — не утверждённая задача.
