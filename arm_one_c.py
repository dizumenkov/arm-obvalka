"""Transport for the agreed 1C POST envelope (contract 2.0).

No automatic queue processing/retry. Mutating requests require a stable persisted
Request_ID. Do not feed local_catalog/local:unbound records into this transport.
"""
from __future__ import annotations

from dataclasses import dataclass
from base64 import b64encode
import json
import logging
from threading import Lock
from time import monotonic
import math
import re
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

REQUEST_TYPES = frozenset({
    "Ping", "GetIdentity", "GetStages",
    "GetBatches", "GetMaterials", "GetProducts",
    "GetWeighings", "ApplyOperation", "GetOperationStatus", "GetReport", "GetExport",
})
log = logging.getLogger(__name__)
_transport_lock = Lock()
_transport_errors = {}


def _transport_failed(url, timeout, type_, request_id, exc):
    endpoint = urlsplit(url)
    server = f'{endpoint.scheme}://{endpoint.hostname}'
    if endpoint.port is not None:
        server += f':{endpoint.port}'
    key = (url, type(exc).__name__)
    with _transport_lock:
        now = monotonic()
        last = _transport_errors.get(key)
        if last is None or now - last >= 60:
            _transport_errors[key] = now
            log.warning('1C %s Request_ID=%s transport error: %s server=%s timeout=%ss',
                        type_, request_id, key[1], server, timeout)


def _transport_restored(url):
    with _transport_lock:
        keys = [key for key in _transport_errors if key[0] == url]
        if keys:
            for key in keys:
                del _transport_errors[key]
            log.info('Соединение с 1С восстановлено')

MAX_REQUEST_BYTES = 1048576
MAX_RESPONSE_BYTES = 8 * 1048576


class OneCError(ValueError):
    """Sanitized transport/configuration/protocol error."""
    def __init__(self, code: str, message: str, *, ambiguous: bool = False):
        super().__init__(message)
        self.code = code
        self.ambiguous = ambiguous



def parse_response_datetime(value: Any, *, database_timezone: str | None = None) -> datetime:
    """Parse a protocol datetime (not a calendar date or time-of-day).
    
    Explicit offsets win. Naive values use only the verified database zone.
    All response consumers of datetime fields must use this parser.
    """
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:\d{2})?", value):
        raise OneCError("invalid_datetime", "Некорректная дата и время ответа 1С.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise OneCError("invalid_datetime", "Некорректная дата и время ответа 1С.") from exc
    if parsed.utcoffset() is not None:
        return parsed
    if not database_timezone:
        raise OneCError("timezone_missing", "Неизвестен часовой пояс базы 1С.")
    try:
        return parsed.replace(tzinfo=ZoneInfo(database_timezone))
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise OneCError("invalid_database_timezone", "Некорректный часовой пояс базы 1С.") from exc


def _basic_auth_header(username: str, password: str) -> str | None:
    """Encode credentials as UTF-8 for 1C, not Requests' Latin-1 default.

    Never normalize, trim, log or silently retry credentials in another encoding.
    The HTTP header itself is ASCII because it contains only Base64.
    """
    if any(ord(c) < 32 or ord(c) == 127 for c in username + password):
        raise OneCError("configuration",
            "Логин и пароль HTTP Basic не должны содержать управляющие символы.")
    if not username:
        return None
    try:
        encoded = (username + ":" + password).encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise OneCError("authentication_encoding",
            "Логин или пароль HTTP Basic содержит недопустимую последовательность Unicode.") from None
    return "Basic " + b64encode(encoded).decode("ascii")


def _no_constant(value: str) -> None:
    raise ValueError("non-finite JSON value")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def validate_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise OneCError("configuration", "Укажите корневой URL HTTP-сервиса 1С.")
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.port == 0
                or not parsed.path.endswith("/hs/arm")
                or "%" in parsed.path or "\\" in value
                or any(c.isspace() or ord(c) < 32 for c in value)
                or any(s in {".", ".."} for s in parsed.path.split("/"))):
            raise ValueError
    except ValueError as exc:
        raise OneCError("configuration",
            "Укажите корневой URL вида https://server/base/hs/arm "
            "(без /work/obvalka, /v1, параметров и логина в URL).") from exc
    return value


# 1C Data fields use UpperCamelCase / PascalCase, with UID as the ID
# suffix. Top-level Type/User/Request_ID/Data/Result/Description are unchanged.
_DATA_KEY = re.compile(r"[A-Z][A-Za-z0-9]*")


def validate_data_names(value: Any, depth: int = 0) -> None:
    """Reject legacy snake_case at the 1C boundary, including nested Payload."""
    if depth >= 64:
        raise OneCError("data_fields", "Превышена вложенность Data.")
    if isinstance(value, dict):
        for key, item in value.items():
            if (not isinstance(key, str) or not _DATA_KEY.fullmatch(key)
                    or key.endswith(("Id", "Uid"))
                    or (key.endswith("ID") and not key.endswith("UID"))):
                raise OneCError("data_fields",
                                "Поля Data должны иметь формат PascalCase (например UID, Name, DatabaseUID).")
            validate_data_names(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            validate_data_names(item, depth + 1)


def build_envelope(type_: str, data: Mapping[str, Any], *, user: str = "",
                   request_id: str | None = None) -> dict[str, Any]:
    if not isinstance(type_, str) or type_ not in REQUEST_TYPES or not isinstance(data, dict):
        raise OneCError("configuration", "Неизвестный Type или Data не является объектом.")
    if not isinstance(user, str) or len(user) > 80:
        raise OneCError("configuration", "Код сотрудника User должен быть строкой до 80 символов.")
    validate_data_names(data)
    if type_ == "GetStages" and set(data) != {"DatabaseUID", "WorkstationUID", "Date"}:
        raise OneCError("data_fields", "Неверные поля Data запроса GetStages.")
    if type_ == "GetOperationStatus":
        fields = {"DatabaseUID", "WorkstationUID", "OperationUID", "EntityUID"}
        if set(data) != fields:
            raise OneCError("data_fields", "GetOperationStatus требует DatabaseUID, WorkstationUID, OperationUID и EntityUID.")
        for field in fields:
            value = data[field]
            try:
                if not isinstance(value, str) or len(value) != 36:
                    raise ValueError
                uid = UUID(value)
                if uid.int == 0 or str(uid) != value.lower():
                    raise ValueError
            except (ValueError, AttributeError) as exc:
                raise OneCError("data_fields", f"GetOperationStatus: {field} должен быть непустым UUID.") from exc
    if type_ == "ApplyOperation":
        if request_id is None:
            raise OneCError("configuration", "Сначала сохраните постоянный Request_ID операции.")
        if data.get("OperationUID") != request_id:
            raise OneCError("configuration", "Для ApplyOperation Request_ID должен совпадать с OperationUID.")
        database_uid = data.get("DatabaseUID")
        if not isinstance(database_uid, str) or database_uid in {"", "local:unbound"}:
            raise OneCError("configuration", "Операция не привязана к информационной базе 1С.")
        payload = data.get("Payload", {})
        if isinstance(payload, dict) and payload.get("ReferenceOrigin") == "local_catalog":
            raise OneCError("configuration", "Сначала сопоставьте локальные справочники с данными 1С.")
    request_id = str(uuid4()) if request_id is None else request_id
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request_id):
        raise OneCError("configuration", "Request_ID: 1–128 символов A–Z, a–z, 0–9, дефис, точка или подчёркивание.")
    return {"Type": type_, "User": user, "Request_ID": request_id, "Data": dict(data)}


@dataclass(frozen=True)
class OneCResponse:
    status: int
    media_type: str
    kind: str                       # json / text / html / xml
    request_id: str
    body: Any                       # JSON object, otherwise decoded UTF-8 text

    @property
    def transport_ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def result(self) -> str | None:
        return self.body["Result"] if self.kind == "json" else None

    def receipt_error(self, request_data: Mapping[str, Any], *, database_timezone: str | None = None) -> str | None:
        """Return a safe diagnostic code, or None for a valid receipt."""
        if self.status not in {200, 201}:
            return "http_status"
        if self.kind != "json":
            return "response_not_json"
        if self.result != "OK":
            return "result_not_ok"
        data = self.body.get("Data")
        if not isinstance(data, dict):
            return "invalid_Data"
        if data.get("OperationStatus") != "applied":
            return "OperationStatus_not_applied"
        for key in ("DatabaseUID", "WorkstationUID", "OperationUID", "EntityUID", "Action"):
            if not request_data.get(key) or data.get(key) != request_data[key]:
                return key + "_mismatch"
        try:
            parse_response_datetime(data.get("AppliedAt"), database_timezone=database_timezone)
        except OneCError as exc:
            return {"invalid_datetime": "invalid_AppliedAt",
                    "timezone_missing": "AppliedAt_timezone_missing"}.get(exc.code, exc.code)
        return None

    def acknowledges_operation(self, request_data: Mapping[str, Any], *, database_timezone: str | None = None) -> bool:
        """Validate against original operation, including for status queries."""
        return self.receipt_error(request_data, database_timezone=database_timezone) is None

    def for_ui(self) -> dict[str, Any]:
        return {
            "http_status": self.status, "content_type": self.media_type,
            "kind": self.kind, "request_id": self.request_id, "body": self.body,
        }


def decode_response(status: int, content_type: str, raw: bytes,
                    request_id: str, *, type_: str | None = None) -> OneCResponse:
    # MIME matching is case-insensitive and independent of parameter order.
    pieces = [s.strip() for s in content_type.split(";")]
    mime = pieces[0].lower()
    supported = {"application/json": "json", "text/plain": "text",
                 "text/html": "html", "application/xml": "xml"}
    if mime not in supported:
        raise OneCError("content_type", "Неподдерживаемый или отсутствующий Content-Type ответа.")
    for parameter in pieces[1:]:
        key, sep, value = parameter.partition("=")
        if sep and key.strip().lower() == "charset":
            if value.strip().strip('"').lower() not in {"utf-8", "utf8"}:
                raise OneCError("charset", "По контракту ответ должен быть в UTF-8.")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise OneCError("response_size", "Ответ 1С превышает допустимый размер.")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise OneCError("encoding", "Ответ 1С не является корректным UTF-8.") from exc
    body: Any = text
    if supported[mime] == "json":
        try:
            body = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_no_constant)
        except (ValueError, RecursionError) as exc:
            raise OneCError("invalid_json", "Некорректный JSON-ответ 1С.") from exc
        if (not isinstance(body, dict)
                or not {"Result", "Request_ID", "Data", "Description"} <= body.keys()
                or not isinstance(body.get("Result"), str)
                or (body["Result"] not in {"OK", "ERROR", "WAIT"}
                    and type_ not in {"ApplyOperation", "GetOperationStatus"})
                or not isinstance(body.get("Description"), str)):
            raise OneCError("envelope", "Неверный конверт ответа Result/Request_ID/Data/Description.")
        if body["Request_ID"] != request_id:
            raise OneCError("request_id", "Request_ID ответа 1С не совпадает с отправленным.")
        if type_ == "GetStages" and body["Result"] == "OK":
            data = body["Data"]
            # A successful GetStages reply contains exactly Data.Items;
            # all nested stage/material/product fields also use PascalCase.
            if not isinstance(data, dict) or set(data) != {"Items"} or not isinstance(data["Items"], list):
                raise OneCError("data_fields", "Ответ GetStages должен содержать Data.Items.")
            validate_data_names(data["Items"])
        elif type_ in {"ApplyOperation", "GetOperationStatus"} and isinstance(body["Data"], dict):
            # Optional Batch is validated independently of the receipt.
            validate_data_names({k: v for k, v in body["Data"].items() if k != "Batch"})
        else:
            validate_data_names(body["Data"])
    # XML is intentionally NOT parsed: no external entities, no guessed schema.
    return OneCResponse(status, mime, supported[mime], request_id, body)


class OneCClient:
    def __init__(self, config: Mapping[str, Any],
                 session_factory: Callable[[], requests.Session] = requests.Session):
        self.base_url = validate_base_url(config.get("base_url", ""))
        self.username = config.get("username", "")
        self.password = config.get("password", "")
        self.user_code = config.get("user_code", "")
        self.timeout = config.get("timeout", 5)
        if (not isinstance(self.username, str) or not isinstance(self.password, str)
                or not isinstance(self.user_code, str) or len(self.user_code) > 80
                or ":" in self.username or (self.password and not self.username)
                or type(self.timeout) not in (int, float)
                or not math.isfinite(self.timeout) or not 0.1 <= self.timeout <= 60):
            raise OneCError("configuration", "Некорректные параметры подключения к 1С.")
        self.session_factory = session_factory

    def _log_error(self, type_, request_id, status, body):
        # Never log request headers or credentials; escape control characters.
        message = str(body)
        for secret in (self.password, self.username, _basic_auth_header(self.username, self.password)):
            if secret:
                message = message.replace(secret, '[REDACTED]')
        log.warning('1C %s Request_ID=%s HTTP=%s response=%s', type_, request_id,
                    status, json.dumps(message[:8192], ensure_ascii=False))

    def call(self, type_: str, data: dict[str, Any], *, request_id: str | None = None,
             user: str | None = None) -> OneCResponse:
        envelope = build_envelope(type_, data, user=self.user_code if user is None else user,
                                  request_id=request_id)
        try:
            raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
            raise OneCError("configuration", "Data не сериализуется в JSON.") from exc
        if len(raw) > MAX_REQUEST_BYTES:
            raise OneCError("request_size", "Запрос превышает 1 MiB.")
        # Validate/encode before any network I/O. A local encoding failure is
        # not an uncertain delivery of an operation.
        headers = {"Content-Type": "application/json; charset=utf-8",
                   "Accept": "application/json, text/plain, text/html, application/xml"}
        authorization = _basic_auth_header(self.username, self.password)
        if authorization is not None:
            headers["Authorization"] = authorization
        ambiguous = type_ == "ApplyOperation"
        try:
            with self.session_factory() as session:
                session.trust_env = False  # no .netrc or environment proxy credentials
                session.auth = None  # do not overwrite our UTF-8 header
                with session.post(self.base_url + "/work/obvalka", data=raw,
                                  headers=headers,
                                  auth=None, timeout=self.timeout, allow_redirects=False,
                                  verify=True, stream=True) as response:
                    # No redirect, including 307/308 that could leak Basic credentials.
                    if 300 <= response.status_code < 400:
                        raise OneCError("redirect", "Перенаправление 1С отклонено; проверьте URL.",
                                        ambiguous=ambiguous)
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_content(chunk_size=65536):
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            raise OneCError("response_size", "Ответ 1С превышает 8 MiB.",
                                            ambiguous=ambiguous)
                        chunks.append(chunk)
                    response_raw = b"".join(chunks)
                    try:
                        decoded = decode_response(response.status_code,
                            response.headers.get("Content-Type", ""), response_raw,
                            envelope["Request_ID"], type_=type_)
                    except OneCError:
                        self._log_error(type_, envelope["Request_ID"], response.status_code,
                                        response_raw.decode("utf-8", errors="replace"))
                        raise
                    if (not decoded.transport_ok or
                            (decoded.kind == "json" and decoded.result not in ("OK", "WAIT"))):
                        self._log_error(type_, envelope["Request_ID"], decoded.status,
                                        response_raw.decode("utf-8", errors="replace"))
                    _transport_restored(self.base_url)
                    return decoded
        except UnicodeError as exc:
            raise OneCError("request_encoding",
                "Не удалось закодировать HTTP-запрос к 1С.", ambiguous=ambiguous) from None
        except requests.exceptions.RequestException as exc:
            _transport_failed(self.base_url, self.timeout, type_, envelope['Request_ID'], exc)
            raise OneCError("transport", "Не удалось получить ответ 1С: " + type(exc).__name__,
                            ambiguous=ambiguous) from exc
        except OneCError as exc:
            log.warning('1C %s Request_ID=%s error=%s: %s', type_, envelope['Request_ID'], exc.code, str(exc))
            if ambiguous:
                exc.ambiguous = True
            raise

    def probe(self) -> dict[str, Any]:
        response = self.call("Ping", {})
        if response.kind == "json":
            ok = response.transport_ok and response.result == "OK"
            data = response.body.get("Data")
            ready = data.get("Ready") is True if isinstance(data, dict) else False
            message = f"HTTP {response.status}, Result={response.result}. " + response.body["Description"]
            if response.result == "WAIT":
                message += " Ожидание не является подтверждением завершения."
            if ok and not ready:
                message += " Прикладной обмен ещё не подтверждён как готовый."
        else:
            ok = response.transport_ok
            ready = False
            message = (f"HTTP {response.status}: {response.media_type}. "
                       "Ответ доступен для просмотра; готовность учётного обмена не подтверждена.")
        return {"ok": ok, "ready": ready, "message": message,
                "http_status": response.status, "response": response.for_ui()}
