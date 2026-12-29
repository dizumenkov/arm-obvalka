"""Local workstation configuration; no physical connections at import time."""
import asyncio
import copy
import ipaddress
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
from time import monotonic
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
from datetime import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, jsonify, request, g

from arm_scale_runtime import ScaleRuntime
from arm_scale_stream import MAX_STREAMS, scale_events, settings_stamp
from arm_clear_journal import clear_journal, ClearJournalError
from arm_journal import JournalStore, JournalError, JournalConflict, validate_request
from arm_stages import StageSynchronizer, StageSyncError, production_day
from arm_remote_journal import RemoteJournalCache
from arm_maintenance import MaintenanceGate
from arm_materials import MaterialsSynchronizer, MaterialsSyncError
from arm_product_marking import default_rules, validate_rules, MarkingError
from arm_label_printing import default_label_settings, default_layout, default_fixed_text, validate_date_pattern, list_printers, print_weighing, render_preview_png, LabelPrintError


class SettingsError(ValueError):
    pass


def fail(message):
    raise SettingsError(message)


def obj(value, required, optional=(), title="Настройки"):
    if not isinstance(value, dict):
        fail(f"{title}: ожидается объект.")
    if set(required) - value.keys() or value.keys() - set(required) - set(optional):
        fail(f"{title}: отсутствуют обязательные или присутствуют неизвестные поля.")
    return value


def text(value, title, *, empty=False, maximum=256):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        fail(f"{title}: недопустимое текстовое значение.")
    return value.strip()


def flag(value, title):
    if type(value) is not bool:
        fail(f"{title}: ожидается логическое значение.")
    return value


def integer(value, title, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        fail(f"{title}: целое число от {lo} до {hi}.")
    return value


def number(value, title, lo, hi):
    if type(value) not in (int, float) or not lo <= value <= hi or not math.isfinite(value):
        fail(f"{title}: число от {lo} до {hi}.")
    return value


def decimal_text(value, title):
    value = text(value, title, maximum=32)
    try:
        parsed = Decimal(value)
        if not parsed.is_finite() or not Decimal(0) < parsed <= Decimal("1000000000"):
            fail(f"{title}: требуется положительное конечное число.")
    except InvalidOperation:
        fail(f"{title}: требуется десятичное число.")
    return value


def choice(value, choices, title):
    if not isinstance(value, str) or value not in choices:
        fail(f"{title}: недопустимый вариант.")
    return value


def url(value, title, schemes, *, empty=False):
    value = text(value, title, empty=empty, maximum=2048)
    if empty and not value:
        return value
    try:
        u = urlsplit(value)
        port = u.port
        if (u.scheme not in schemes or not u.hostname or u.username is not None
                or u.password is not None or u.query or u.fragment
                or any(c.isspace() or ord(c) < 32 for c in value)
                or "\\" in value or port == 0):
            fail(f"{title}: укажите URL без логина, пароля, параметров и фрагмента.")
    except ValueError:
        fail(f"{title}: недопустимый URL.")
    return value.rstrip("/")


def defaults():
    return {
        "version": 1,
        "scales": [
            {"id": "s1", "name": "Вход-01", "color": "#1b629b", "source": "demo"},
            {"id": "s2", "name": "Выход-01", "color": "#23734f", "source": "demo"},
            {"id": "s3", "name": "Резерв-01", "color": "#7751a3", "source": "demo"},
        ],
        "default_scales": {"in": "s1", "out": "s2"},
        "product_marking": default_rules(),
        "label_printing": default_label_settings(),
        "system": {"os": "auto"},
        "one_c": {"base_url": "", "username": "", "password": "", "timeout": 5, "user_code": "", "production_day_start": "00:00:00", "materials_refresh_interval_seconds": 0, "min_stock_kg": 20, "export_enabled": False, "apply_retry_seconds": 30, "status_retry_seconds": 30},
        "cache": {
            "busy_timeout_ms": 5000,
            "journal_cleanup_enabled": True, "journal_retention_days": 1,
        },
    }


def validate_scale(value):
    if not isinstance(value, dict):
        fail("Весы: ожидается объект.")
    source = choice(value.get("source"), ("demo", "serial", "controller5", "massagateway"), "Источник весов")
    required = ["id", "name", "color", "source"]
    if source != "demo":
        required.append("manufacturer")
        required.extend({"serial": ["serial", "protocol"], "controller5": ["controller5"],
                         "massagateway": ["gateway"]}[source])
    obj(value, required, ("stabilization",), title="Весы")
    s = copy.deepcopy(value)
    s["id"] = text(s["id"], "ID весов", maximum=64)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", s["id"]):
        fail("ID весов: только латинские буквы, цифры, дефис и подчёркивание.")
    s["name"] = text(s["name"], "Наименование весов", maximum=80)
    if not isinstance(s["color"], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", s["color"]):
        fail("Цвет весов: требуется #RRGGBB.")
    s["color"] = s["color"].lower()
    if source == "demo":
        return s
    stability = obj(s.get("stabilization", {}), (), ("mode", "tolerance_g", "window_seconds", "min_samples"), title="Стабилизация веса")
    s["stabilization"] = {
        "mode": choice(stability.get("mode", "hardware"), ("hardware", "software", "combined"), "Режим стабилизации"),
        "tolerance_g": integer(stability.get("tolerance_g", 100), "Разброс, г", 0, 10000),
        "window_seconds": number(stability.get("window_seconds", 2), "Период стабилизации", 1, 30),
        "min_samples": integer(stability.get("min_samples", 5), "Количество показаний", 3, 60),
    }
    maker = choice(s["manufacturer"], ("massa_k", "tenso_m"), "Производитель")
    if source == "serial":
        a = obj(s["serial"], ("port", "baudrate", "bytesize", "parity", "stopbits",
                              "read_timeout", "write_timeout"), title="COM/USB")
        a["port"] = text(a["port"], "Порт")
        integer(a["baudrate"], "Скорость", 1, 4000000)
        if type(a["bytesize"]) is not int or a["bytesize"] not in (5, 6, 7, 8):
            fail("Биты данных: 5, 6, 7 или 8.")
        choice(a["parity"], ("N", "E", "O", "M", "S"), "Чётность")
        if type(a["stopbits"]) not in (int, float) or a["stopbits"] not in (1, 1.5, 2):
            fail("Стоп-биты: 1, 1.5 или 2.")
        number(a["read_timeout"], "Таймаут чтения", 0.05, 60)
        number(a["write_timeout"], "Таймаут записи", 0.05, 60)
        if maker == "massa_k":
            p = obj(s["protocol"], ("name", "weight_mode", "units_verified"), title="Масса-К")
            choice(p["name"], ("massa_k_1c",), "Протокол Масса-К")
            choice(p["weight_mode"], ("division", "grams"), "Масштаб веса")
            flag(p["units_verified"], "Единицы проверены")
        else:
            p = obj(s["protocol"], ("name", "model", "address", "crc",
                                    "expected_channel", "division_g"), ("units_verified",), title="Тензо-М")
            p["units_verified"] = flag(p.get("units_verified", False), "Единицы проверены")
            choice(p["name"], ("tenso_m",), "Протокол Тензо-М")
            p["model"] = text(p["model"], "Модель Тензо-М")
            integer(p["address"], "Адрес", 0, 255)
            flag(p["crc"], "CRC")
            integer(p["expected_channel"], "Канал", 1, 255)
            p["division_g"] = decimal_text(p["division_g"], "Цена деления, г")
            # Byte-size bounds only. The actual model/profile validates its own ranges.
    elif source == "controller5":
        if maker != "tenso_m":
            fail("Controller 5 поддерживается только для Тензо-М.")
        c = obj(s["controller5"], ("prog_id", "controller_address", "controller_channel",
                                  "attach_only", "timeout", "weight_decimals",
                                  "max_abs_weight_kg", "units_verified"), title="Controller 5")
        choice(c["prog_id"], ("Controller.ScAuto",), "ProgID")
        integer(c["controller_address"], "Адрес Controller", 0, 65535)
        integer(c["controller_channel"], "Канал Controller", 1, 2)
        flag(c["attach_only"], "Только активный Controller")
        number(c["timeout"], "Таймаут Controller", 0.05, 60)
        integer(c["weight_decimals"], "Десятичные знаки", 0, 6)
        c["max_abs_weight_kg"] = decimal_text(c["max_abs_weight_kg"], "Диапазон веса, кг")
        flag(c["units_verified"], "Единицы проверены")
    else:
        g = obj(s["gateway"], ("url", "scale_id"), title="MassaGateway")
        g["url"] = url(g["url"], "WebSocket URL", ("ws", "wss"))
        g["scale_id"] = text(g["scale_id"], "ID весов в шлюзе", maximum=128)
    return s


def validate_one_c(value, previous=None):
    obj(value, ("base_url", "username", "timeout"),
        ("password", "clear_password", "user_code", "production_day_start", "materials_refresh_interval_seconds", "min_stock_kg", "export_enabled", "apply_retry_seconds", "status_retry_seconds"), "1С")
    base_url = url(value["base_url"], "URL сервиса 1С", ("http", "https"), empty=True)
    username = text(value["username"], "Пользователь 1С", empty=True)
    user_code = text(value.get("user_code", ""), "Код сотрудника", empty=True, maximum=80)
    day_start = value.get("production_day_start", "00:00:00")
    if not isinstance(day_start, str) or not re.fullmatch(r"\d{2}:\d{2}:\d{2}", day_start):
        fail("Начало производственного дня: укажите HH:mm:ss.")
    try:
        if time.fromisoformat(day_start).isoformat() != day_start:
            raise ValueError
    except ValueError:
        fail("Начало производственного дня: укажите корректное HH:mm:ss.")
    timeout = number(value["timeout"], "Таймаут HTTP", 0.1, 60)
    # 0 disables automatic GetMaterials requests; prevent excessive polling.
    refresh_interval = integer(value.get("materials_refresh_interval_seconds", 0),
                               "Интервал обновления GetMaterials", 0, 86400)
    if refresh_interval != 0 and refresh_interval < 30:
        fail("Интервал обновления GetMaterials: укажите 0 или не менее 30 секунд.")
    min_stock = number(value.get("min_stock_kg", 20), "Минимальный остаток, кг", 0, 1000000000)
    password = value.get("password", "")
    if not isinstance(password, str) or len(password) > 1024:
        fail("Пароль 1С: недопустимое значение.")
    clear = flag(value.get("clear_password", False), "Удалить пароль")
    previous = previous or {}
    if clear:
        password = ""
    elif not password and previous.get("password"):
        if base_url != previous.get("base_url") or username != previous.get("username"):
            fail("При смене URL или пользователя введите пароль заново либо удалите сохранённый.")
        password = previous["password"]
    if password and not username:
        fail("Для пароля требуется имя пользователя.")
    return {"base_url": base_url, "username": username, "password": password,
            "timeout": timeout, "user_code": user_code, "production_day_start": day_start,
            "materials_refresh_interval_seconds": refresh_interval,
            "min_stock_kg": min_stock,
            "export_enabled": flag(value.get("export_enabled", previous.get("export_enabled", False)), "Выгружать"),
            "apply_retry_seconds": integer(value.get("apply_retry_seconds", previous.get("apply_retry_seconds", 30)), "Периодичность ApplyOperation", 1, 86400),
            "status_retry_seconds": integer(value.get("status_retry_seconds", previous.get("status_retry_seconds", 30)), "Периодичность GetOperationStatus", 1, 86400)}


def validate_cache(value):
    # Accept obsolete keys from existing settings.json, but never persist them.
    obj(value, ("busy_timeout_ms",),
        ("journal_cleanup_enabled", "journal_retention_days", "enabled",
         "filename", "reference_ttl_seconds", "stock_ttl_seconds"), title="SQLite")
    return {
        "busy_timeout_ms": integer(value["busy_timeout_ms"], "Ожидание SQLite", 100, 60000),
        "journal_cleanup_enabled": flag(value.get("journal_cleanup_enabled", True), "Очистка доставленных журналов"),
        "journal_retention_days": integer(value.get("journal_retention_days", 1), "Срок хранения доставленных записей, дней", 1, 365),
    }


def validate_marking(value):
    try:
        return validate_rules(value)
    except MarkingError as exc:
        fail(str(exc))


def validate_system(value):
    value = {"os": "auto"} if value is None else value
    obj(value, ("os",), title="Система")
    choice(value["os"], ("auto", "windows", "linux"), "ОС сервера")
    return dict(value)


def validate_text_placement(spec, title):
    flag(spec["enabled"], title + ": отображение")
    for prop in ("x_mm", "y_mm"):
        integer(spec[prop], title + "." + prop, 0, 199)
    integer(spec["w_mm"], title + ": ширина", 5, 200)
    integer(spec["font_pt"], title + ": размер шрифта", 5, 48)
    integer(spec["max_lines"], title + ": число строк", 1, 5)
    choice(spec["align"], ("left", "center", "right"), title + ": выравнивание")
    flag(spec["bold"], title + ": жирный шрифт")


def validate_layout(value):
    base = default_layout()
    required = set(base) - {"fixed_texts"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - set(base):
        fail("Макет этикетки: ожидаются все стандартные поля.")
    normalized = {}
    for key in ("title", "product", "weight", "batch", "date", "barcode"):
        example = base[key]
        supplied = obj(value[key], (), tuple(example), title="Поле макета " + key)
        field = {**example, **supplied}
        if key == "barcode":
            flag(field["enabled"], "Отображение GS1-128")
            for prop in ("x_mm", "y_mm"):
                integer(field[prop], key + "." + prop, 0, 199)
            integer(field["w_mm"], "Ширина области GS1-128, мм", 5, 200)
            integer(field["height_mm"], "Высота GS1-128, мм", 5, 80)
            if type(field["rotation"]) is not int or field["rotation"] not in (0, 90):
                fail("Поворот GS1-128: допустимы только 0 и 90°.")
            choice(field["align"], ("left", "center", "right"), "Выравнивание GS1-128")
        else:
            validate_text_placement(field, "Поле " + key)
            if key == "title":
                choice(field["source"], ("static", "stage_name"), "Источник заголовка")
            elif key == "product":
                choice(field["source"], ("name", "full_name"), "Наименование продукции")
            elif key == "weight":
                choice(field["unit"], ("kg", "g"), "Единицы массы")
                integer(field["decimals"], "Знаков после запятой", 0, 6)
            elif key == "date":
                try:
                    validate_date_pattern(field["format"])
                except LabelPrintError as exc:
                    fail(str(exc))
        normalized[key] = field
    fixed = value.get("fixed_texts", [])
    if not isinstance(fixed, list) or len(fixed) > 500:
        fail("Фиксированные надписи: ожидается список до 500 элементов.")
    normalized["fixed_texts"] = []
    example = default_fixed_text()
    for i, supplied in enumerate(fixed, 1):
        field = {**example, **obj(supplied, ("text",), tuple(example),
                                 title="Фиксированная надпись №" + str(i))}
        field["text"] = text(field["text"], "Фиксированная надпись №" + str(i),
                             maximum=512)
        if any(ord(c) < 32 or ord(c) == 127 for c in field["text"]):
            fail("Фиксированная надпись содержит управляющие символы.")
        validate_text_placement(field, "Надпись №" + str(i))
        normalized["fixed_texts"].append(field)
    return normalized

def validate_label_printing(value):
    original = default_label_settings()
    merged = copy.deepcopy(original)
    if value is not None:
        obj(value, (), tuple(original), title="Печать этикеток")
        merged.update(value)
    merged["printer"] = text(merged["printer"], "Имя принтера", empty=True, maximum=180)
    if any(ord(c) < 32 for c in merged["printer"]):
        fail("Имя принтера содержит недопустимые символы.")
    flag(merged["auto_print"], "Печатать ГП сразу после взвешивания")
    for field in ("width_mm", "height_mm"):
        integer(merged[field], field, 30, 200)
    integer(merged["gap_mm"], "Промежуток этикеток, мм", 0, 20)
    if type(merged["dpi"]) is not int or merged["dpi"] not in (203, 300):
        fail("Разрешение принтера: выберите 203 или 300 dpi.")
    integer(merged["copies"], "Количество этикеток", 1, 99)
    choice(merged["mode"], ("driver", "tspl"), "Режим печати")
    if type(merged["page_rotation"]) is not int or merged["page_rotation"] not in (0, 90, 180, 270):
        fail("Поворот всей этикетки: допустимы 0, 90, 180 или 270°.")
    merged["layout"] = validate_layout(merged["layout"])
    return merged


def validate_settings(value, previous=None):
    obj(value, ("version", "scales", "default_scales", "one_c", "cache"),
        ("product_marking", "label_printing", "system"))
    integer(value["version"], "Версия", 1, 1)
    if not isinstance(value["scales"], list) or not 1 <= len(value["scales"]) <= 32:
        fail("Настройте от 1 до 32 весов.")
    scales = [validate_scale(s) for s in value["scales"]]
    ids, colors, resources = set(), set(), set()
    for s in scales:
        if s["id"] in ids or s["color"] in colors:
            fail("ID и цвет каждых весов должны быть уникальными.")
        ids.add(s["id"])
        colors.add(s["color"])
        key = None
        if s["source"] == "serial":
            port = s["serial"]["port"]
            key = ("serial", port.casefold() if sys.platform == "win32" else port)
        elif s["source"] == "controller5":
            c = s["controller5"]
            key = ("controller5", c["controller_address"], c["controller_channel"])
        elif s["source"] == "massagateway":
            key = ("massagateway", s["gateway"]["url"], s["gateway"]["scale_id"])
        if key is not None:
            if key in resources:
                fail("Один источник оборудования указан несколько раз.")
            resources.add(key)
    d = obj(value["default_scales"], ("in", "out"), title="Весы по умолчанию")
    if any(not isinstance(d[k], str) or d[k] not in ids for k in ("in", "out")):
        fail("Весы по умолчанию должны присутствовать в списке.")
    return {
        "version": 1, "scales": scales, "default_scales": dict(d),
        "one_c": validate_one_c(value["one_c"], (previous or {}).get("one_c")),
        "product_marking": validate_marking(value.get("product_marking",default_rules())),
        "label_printing": validate_label_printing(value.get("label_printing")),
        "system": validate_system(value.get("system")),
        "cache": validate_cache(value["cache"]),
    }


def public_settings(data):
    result = copy.deepcopy(data)
    result["one_c"]["password_set"] = bool(result["one_c"].pop("password"))
    return result


def public_scales(data):
    return {
        "scales": [{k: s[k] for k in ("id", "name", "color", "source")} for s in data["scales"]],
        "default_scales": dict(data["default_scales"]),
    }


class SettingsStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "settings.json"
        self.lock = threading.RLock()
        self.probe_lock = threading.Lock()

    def prepare(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def load(self):
        with self.lock:
            if not self.path.exists():
                return defaults()
            return validate_settings(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, value):
        with self.lock:
            data = validate_settings(value, self.load())
            self.prepare()
            fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=self.directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            return data

    def check_cache(self, cache):
        self.prepare()
        if (self.directory / "arm_outbox.sqlite3").is_symlink():
            fail("Символьные ссылки для базы журнала не поддерживаются.")
        # The test/check must use the SAME production-day boundary as normal
        # weighings, otherwise checking SQLite before a 1C shift starts would
        # accidentally clear today's active batch balances.
        opts = StageSynchronizer(self.directory).options(self.load())
        journal = JournalStore(
            self.directory / "arm_outbox.sqlite3",
            busy_timeout_ms=cache["busy_timeout_ms"],
            production_day_start=opts["production_day_start"],
            production_timezone=opts["production_timezone"])
        # Check the mandatory journal separately, without triggering cleanup here.
        journal.list_today(cleanup_enabled=False)
        return {"ok": True, "message": f"SQLite {sqlite3.sqlite_version}: журнал и очередь открываются."}


def check_one_c(config):
    # ARM_1C_POST_V2: working probe uses the same POST envelope as all operations.
    from arm_one_c import OneCClient, OneCError
    if not config["base_url"]:
        fail("Сначала укажите корневой URL вида https://server/base/hs/arm.")
    try:
        return OneCClient(config).probe()
    except OneCError as exc:
        return {"ok": False, "ready": False, "error_code": exc.code, "message": str(exc)}


def check_scale(scale):
    if scale["source"] == "demo":
        return {"ok": True, "message": "Ручной ввод массы на основном экране; физическое измерение не выполняется."}
    if scale["source"] == "controller5" and sys.platform != "win32":
        return {"ok": False, "message": "Controller 5 / OLE доступен только на Windows."}
    try:
        from scales_client import ScaleClient, ScaleError
    except ImportError:
        current_app.logger.exception("Local scales_client import failed")
        return {"ok": False, "error_code": "library_import", "message": "Локальная библиотека scales_client не загрузилась. Обновите проект из main и проверьте выбранный Python."}
    config = {k: v for k, v in scale.items() if k not in ("name", "color", "stabilization")}

    async def read_once():
        client = ScaleClient.from_dict(config)
        async with client:
            return await client.read(timeout=4.0, max_age=2.0, fresh=True)

    try:
        reading = asyncio.run(read_once())
        # Diagnostics only; never accept this as an accounting measurement.
        if not reading.online or reading.weight_kg is None or reading.error_code:
            return {"ok": False, "message": "Источник не вернул пригодное наблюдение."}
        usable = reading.freshness == "current" and reading.overload is not True
        return {"ok": usable, "message": ("Ответ источника получен; это не учётное взвешивание." if usable
                                            else "Источник ответил, но свежесть не подтверждена или есть перегруз."),
                "weight_kg": str(reading.weight_kg), "stable": reading.stable,
                "freshness": reading.freshness, "overload": reading.overload,
                "sample_time_known": reading.sample_time_known}
    except ScaleError as exc:
        return {"ok": False, "error_code": exc.code, "message": str(exc)}
    except Exception as exc:
        current_app.logger.exception("Unexpected scale diagnostic error")
        return {"ok": False, "error_code": "unexpected", "message": "Весы: " + type(exc).__name__}


def register_settings(app):
    store = SettingsStore(app.instance_path)
    app.extensions["arm_settings"] = store
    runtime = ScaleRuntime()
    app.extensions["arm_scale_runtime"] = runtime
    materials = MaterialsSynchronizer(app.instance_path)
    app.extensions["arm_materials"] = materials
    stages = StageSynchronizer(app.instance_path,
                               after_refresh=lambda config: materials.refresh(config, wait=True))
    app.extensions["arm_stages"] = stages
    bp = Blueprint("arm_settings", __name__)
    stream_slots = threading.BoundedSemaphore(MAX_STREAMS)
    maintenance_gate = MaintenanceGate()
    journal_factory_lock = threading.Lock()
    housekeeping_lock = threading.Lock()
    journal_cache = None
    housekeeping_key = None
    housekeeping_at = -1000.0

    @bp.before_request
    def guard():
        if request.endpoint == "arm_settings.workstation_scales":
            return None
        # Administrative settings are local only until application authorization exists.
        try:
            local = ipaddress.ip_address(request.remote_addr or "").is_loopback
            host = urlsplit("//" + request.host).hostname
        except ValueError:
            local, host = False, None
        if not local or host not in ("localhost", "127.0.0.1", "::1"):
            if request.method == "GET" and request.endpoint == "arm_settings.list_weighings":
                g.arm_remote_journal = True
                return None  # Cached snapshot only; never acquire the maintenance gate.
            else:
                return jsonify(error="Удалённый доступ: только просмотр."), 403
        if request.method != "GET":
            origin = request.headers.get("Origin")
            if (request.headers.get("X-ARM-Settings") != "1"
                    or (origin and origin != request.host_url.rstrip("/"))):
                return jsonify(error="Запрос настроек отклонён."), 403
            if request.content_length is not None and request.content_length > 131072:
                return jsonify(error="Слишком большой запрос."), 413
            if not request.is_json:
                return jsonify(error="Требуется JSON."), 415
        if request.path.startswith("/api/weighings") or request.path in (
                "/api/settings/refresh-stages", "/api/settings/refresh-materials",
                "/api/settings/test/cache", "/api/settings/clear-journal"):
            exclusive = request.path == "/api/settings/clear-journal"
            if not maintenance_gate.enter(exclusive):
                return jsonify(error="Выполняется обслуживание АРМ. Повторите запрос.", error_code="maintenance_busy"), 409
            g.arm_maintenance_gate = exclusive
        return None

    @bp.teardown_request
    def release_maintenance_gate(_exc):
        mode = g.pop("arm_maintenance_gate", None)
        if mode is not None:
            maintenance_gate.leave(mode)

    @bp.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.errorhandler(JournalConflict)
    def journal_conflict(exc):
        return jsonify(error=str(exc)), 409

    @bp.errorhandler(ClearJournalError)
    @bp.errorhandler(JournalError)
    @bp.errorhandler(StageSyncError)
    @bp.errorhandler(MaterialsSyncError)
    @bp.errorhandler(SettingsError)
    def invalid(exc):
        return jsonify(error=str(exc)), 400

    @bp.errorhandler(OSError)
    @bp.errorhandler(sqlite3.Error)
    @bp.errorhandler(json.JSONDecodeError)
    def storage_error(_exc):
        current_app.logger.exception("ARM settings/storage unavailable")
        code = "storage_error"
        if isinstance(_exc, sqlite3.Error):
            primary = getattr(_exc, "sqlite_errorcode", 0) or 0
            code = "sqlite_busy" if primary & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or (
                isinstance(_exc, sqlite3.OperationalError) and "locked" in str(_exc).lower()
            ) else "sqlite_error"
        return jsonify(error="Не удалось открыть или сохранить локальные настройки/SQLite.", error_code=code), 503

    @bp.get("/api/workstation/scales")
    def workstation_scales():
        return jsonify(public_scales(store.load()))

    @bp.get("/api/workstation/scales/<scale_id>/reading")
    def live_reading(scale_id):
        # Only locally configured sources can be polled; no caller-supplied URLs or ports.
        with store.lock:
            scale = next((s for s in store.load()["scales"] if s["id"] == scale_id), None)
            if scale is None:
                return jsonify(error="Весы не найдены."), 404
            return jsonify(runtime.get(scale))

    @bp.get("/api/workstation/scales/stream")
    def live_stream():
        origin = request.headers.get("Origin")
        if ((origin and origin != request.host_url.rstrip("/"))
                or request.headers.get("Sec-Fetch-Site") == "cross-site"):
            return jsonify(error="Запрос потока отклонён."), 403
        ids = request.args.getlist("id")
        if set(request.args) != {"id"} or not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids):
            return jsonify(error="Укажите один или два уникальных ID весов."), 400
        with store.lock:
            stamp = settings_stamp(store)
            scales = {s["id"]: s for s in store.load()["scales"]}
            if any(sid not in scales for sid in ids):
                return jsonify(error="Весы не найдены."), 404
            configs = [scales[sid] for sid in ids]
            if settings_stamp(store) != stamp:
                return jsonify(error="Настройки изменились. Повторите подключение."), 409
        if not stream_slots.acquire(blocking=False):
            return jsonify(error="Слишком много подключений к потоку весов."), 503
        try:
            response = Response(scale_events(store,runtime,configs,stamp),
                                content_type="text/event-stream; charset=utf-8")
            response.headers["X-Accel-Buffering"] = "no"
            response.call_on_close(stream_slots.release)
            return response
        except BaseException:
            stream_slots.release()
            raise

    def journal_store(config):
        nonlocal journal_cache
        store.prepare()
        path = store.directory / "arm_outbox.sqlite3"
        if path.is_symlink():
            fail("Символьная ссылка для базы журнала не поддерживается.")
        opts = stages.options(config)
        key = (config["cache"]["busy_timeout_ms"], opts["production_day_start"],
               opts["production_timezone"])
        with journal_factory_lock:
            stat = path.stat() if path.exists() else None
            identity = (stat.st_dev, stat.st_ino) if stat else None
            if journal_cache and journal_cache[:2] == (key, identity) and identity is not None:
                return journal_cache[2]
            journal = JournalStore(path, busy_timeout_ms=key[0], clock=lambda: stages.clock(),
                                   production_day_start=key[1], production_timezone=key[2])
            # WAL permits the read-only journal and writes to overlap. Keep
            # synchronous=FULL on all write connections (Outbox._transaction).
            db = sqlite3.connect(path, timeout=key[0]/1000, isolation_level=None)
            try:
                if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                    if mode.lower() != "wal":
                        app.logger.warning("SQLite WAL unavailable; using %s", mode)
            finally:
                db.close()
            stat = path.stat()
            journal_cache = (key, (stat.st_dev, stat.st_ino), journal)
            return journal

    def maintain_journal(config):
        nonlocal housekeeping_key, housekeeping_at
        journal = journal_store(config)
        cache = config["cache"]
        key = (id(journal), journal._day(), config["one_c"]["base_url"],
               cache["journal_cleanup_enabled"], cache["journal_retention_days"],
               json.dumps(config["scales"], sort_keys=True))
        with housekeeping_lock:
            if key == housekeeping_key and monotonic() - housekeeping_at < 60:
                return 0
            stages.status(config)
            removed = journal.maintain_today(
                cleanup_enabled=cache["journal_cleanup_enabled"],
                retention_days=cache["journal_retention_days"], scales=config["scales"])
            housekeeping_key, housekeeping_at = key, monotonic()
            return removed

    from arm_export import ExportWorker
    export_worker = ExportWorker(store, journal_store, materials)
    app.extensions["arm_export"] = export_worker
    export_worker.start()

    def read_journal_snapshot(config, *, timeout=0.1):
        # A consistent snapshot, with no writes or DDL.
        path = store.directory / "arm_outbox.sqlite3"
        if path.is_symlink():
            fail("Символьная ссылка для базы журнала не поддерживается.")
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                             timeout=timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            now = stages.clock()
            day = production_day(now, *stages._opts_db(db, config))
            stock_day = db.execute('SELECT production_day FROM arm_batch_day_v1 WHERE singleton=1').fetchone()
            if not stock_day or stock_day[0] != day.isoformat():
                raise JournalError('Производственный день ещё не актуализирован.')
            result = JournalStore.read_snapshot(db, day)
            row = db.execute("SELECT * FROM arm_stage_sync_v1 WHERE production_day=?",
                             (day.isoformat(),)).fetchone()
            existing = db.execute("SELECT base_url FROM arm_stage_identity_v1 WHERE singleton=1").fetchone()
            bound = not existing or existing["base_url"] == config["one_c"]["base_url"]
            if row is None:
                raise JournalError("Этапы текущего производственного дня ещё не актуализированы.")
            result["stage_sync"] = stages._status(row, day.isoformat(), now,
                                                   bool(config["one_c"]["base_url"]), bound)
            result["min_stock_kg"] = config["one_c"]["min_stock_kg"]
            return result
        finally:
            db.close()

    def read_remote_snapshot():
        if not maintenance_gate.enter():
            raise JournalError("Выполняется обслуживание АРМ.")
        try:
            return read_journal_snapshot(store.load())
        finally:
            maintenance_gate.leave()

    remote_cache = RemoteJournalCache(read_remote_snapshot, app.json.dumps, app.logger)
    app.extensions["arm_remote_journal"] = remote_cache

    @bp.get("/api/weighings")
    def list_weighings():
        if g.get("arm_remote_journal"):
            payload, stale, error = remote_cache.get()
            if payload is None:
                return jsonify(error="Снимок журнала пока недоступен.",
                               error_code="snapshot_error" if error else "snapshot_loading"), 503
            response = Response(payload, content_type="application/json")
            if stale:
                response.headers["X-ARM-Journal-Stale"] = "1"
            return response
        started = monotonic()
        config = store.load()
        removed = maintain_journal(config)
        stages.start_monitor(app, store, materials=materials)
        result = read_journal_snapshot(config, timeout=config["cache"]["busy_timeout_ms"]/1000)
        result["cleaned"] = removed
        remote_cache.publish(result, started)
        return jsonify(result)

    @bp.get("/api/settings/label-printers")
    def label_printers():
        return jsonify(printers=list_printers())

    @bp.post("/api/settings/label-layout/validate")
    def validate_label_layout_file():
        data = request.get_json(silent=True)
        keys = {"width_mm", "height_mm", "gap_mm", "dpi", "page_rotation", "layout"}
        if not isinstance(data, dict) or set(data) != keys:
            fail("Некорректный состав файла макета этикетки.")
        validated = validate_label_printing(data)
        return jsonify({key: validated[key] for key in keys})

    @bp.post("/api/settings/label-preview")
    def label_preview():
        params = validate_label_printing(request.get_json(silent=True))
        try:
            png = render_preview_png(params)
        except LabelPrintError as exc:
            return jsonify(error=str(exc)), 400
        return Response(png, content_type="image/png")

    @bp.post("/api/weighings")
    def create_weighing():
        data = validate_request(request.get_json(silent=True))
        with store.lock:
            config = store.load()
            journal = journal_store(config)
            # Rollover the active day even if an operator saves before UI polling.
            maintain_journal(config)
            scales = {s["id"]: s for s in config["scales"]}
            result = journal.create(data, scales.get, runtime, marking_rules=config["product_marking"])
        # Printing never rolls back the durable weighing or creates a second operation.
        # A replayed UUID must not print automatically a second time.
        if not result["replayed"] and data["kind"] == "out" and config["label_printing"]["auto_print"]:
            try:
                result["printing"] = print_weighing(journal.get_record(result["id"]), config["label_printing"])
            except LabelPrintError as exc:
                result["printing"] = {"queued": False, "error": str(exc)}
        return jsonify(result), 200 if result["replayed"] else 201

    @bp.get("/api/weighings/<entity_id>/capture-status")
    def capture_status(entity_id):
        return jsonify(journal_store(store.load()).capture_status(entity_id))

    @bp.post("/api/weighings/<entity_id>/cancel-capture")
    def cancel_capture(entity_id):
        if request.get_json(silent=True) != {}:
            fail("Отмена незаписанной операции ожидает пустой JSON-объект.")
        return jsonify(journal_store(store.load()).cancel_capture(entity_id))

    @bp.post("/api/weighings/<entity_id>/print")
    def print_saved_weighing(entity_id):
        if request.get_json(silent=True) != {}:
            fail("Печать ожидает пустой JSON-объект.")
        config = store.load()
        record = journal_store(config).get_record(entity_id)
        if record is None:
            return jsonify(error="Взвешивание не найдено или удалено."), 404
        try:
            return jsonify(print_weighing(record, config["label_printing"]))
        except LabelPrintError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post("/api/weighings/<entity_id>/retry")
    def retry_weighing(entity_id):
        if request.get_json(silent=True) != {}:
            fail("Возврат в работу ожидает пустой JSON-объект.")
        return jsonify(journal_store(store.load()).retry_error(entity_id))

    @bp.delete("/api/weighings/<entity_id>")
    def delete_weighing(entity_id):
        if request.get_json(silent=True) != {}:
            fail("Удаление ожидает пустой JSON-объект.")
        return jsonify(journal_store(store.load()).delete(entity_id))

    @bp.get("/api/settings")
    def get_settings():
        return jsonify(public_settings(store.load()))

    @bp.put("/api/settings")
    def put_settings():
        with runtime.paused() as stopped:
            if not stopped:
                return jsonify(error="Опрос весов занят. Повторите сохранение."), 409
            return jsonify(public_settings(store.save(request.get_json(silent=True))))

    @bp.post("/api/settings/test/one-c")
    def test_one_c():
        config = validate_one_c(request.get_json(silent=True), store.load()["one_c"])
        return jsonify(check_one_c(config))

    @bp.post("/api/settings/refresh-stages")
    def refresh_stages():
        if request.get_json(silent=True) != {}:
            fail("Обновление этапов ожидает пустой JSON-объект.")
        config = store.load()
        journal_store(config)  # The stages table has relational foreign keys.
        result = stages.refresh(config, force=True)
        result["stage_sync"] = stages.status(config)
        return jsonify(result)

    @bp.post("/api/settings/refresh-materials")
    def refresh_materials():
        if request.get_json(silent=True) != {}:
            fail("Обновление сырья ожидает пустой JSON-объект.")
        config = store.load()
        journal_store(config)  # Initialize the stock/batch foreign key schema.
        return jsonify(materials.refresh(config))

    @bp.post("/api/settings/clear-journal")
    def clear_journal_route():
        nonlocal journal_cache, housekeeping_key
        data = request.get_json(silent=True)
        obj(data, ("full", "apply"), ("confirm", "discard_pending"), title="Очистка SQLite")
        full = flag(data["full"], "Полная очистка")
        apply = flag(data["apply"], "Выполнить очистку")
        discard = flag(data.get("discard_pending", False), "Удалить недоставленные операции")
        path = store.directory / "arm_outbox.sqlite3"
        with ExitStack() as stack:
            # Never interrupt an in-flight HTTP operation. Refuse and retry instead.
            for lock in (*export_worker.tick_locks.values(), stages._lock, materials._lock):
                if not lock.acquire(blocking=False):
                    return jsonify(error="Выполняется обмен с 1С. Повторите очистку."), 409
                stack.callback(lock.release)
            result = clear_journal(path, full=full, apply=apply,
                                   confirm=data.get("confirm"), discard_pending=discard)
            if apply:
                journal_cache = None
                housekeeping_key = None
                remote_cache.invalidate()
            return jsonify(result)

    @bp.post("/api/settings/test/cache")
    def test_cache():
        return jsonify(store.check_cache(validate_cache(request.get_json(silent=True))))

    @bp.post("/api/settings/reconnect-scale")
    def reconnect_scale():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"id"} or not isinstance(data["id"], str):
            return jsonify(error="Укажите ID весов."), 400
        with store.lock:
            scale = next((s for s in store.load()["scales"] if s["id"] == data["id"]), None)
            if not scale or scale["source"] != "serial":
                return jsonify(error="Сохранённые COM/USB весы не найдены."), 404
            if not runtime.reconnect(scale):
                return jsonify(error="Выполняется настройка весов. Повторите запрос."), 409
        return jsonify(ok=True, message="Переподключение запрошено. Дождитесь актуального показания весов.")

    @bp.post("/api/settings/test/scale")
    def test_scale():
        scale = validate_scale(request.get_json(silent=True))
        if not store.probe_lock.acquire(blocking=False):
            return jsonify(ok=False, message="Другая проверка весов выполняется."), 409
        try:
            with runtime.paused() as stopped:
                if not stopped:
                    return jsonify(ok=False, message="Опрос весов занят. Повторите проверку."), 409
                return jsonify(check_scale(scale))
        finally:
            store.probe_lock.release()

    app.register_blueprint(bp)
