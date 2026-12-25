"""First physical client: Massa-K 1C serial, read-only, no automatic reconnect."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import math
import os
import sys
import threading
import time

from .models import ScaleReading
from .protocols.massa_1c import HEADER, ProtocolError, parse_weight, weight_request
from .protocols import tenso_m
from decimal import Decimal


class ScaleError(Exception):
    def __init__(self, scale_id, source, code, message):
        super().__init__(message)
        self.scale_id, self.source, self.code = scale_id, source, code


class UnsupportedCombinationError(ScaleError):
    pass


_ports_lock = threading.Lock()
_owned = set()
_quarantined = set()
_quarantine_at = {}
_close_failed = set()


class ScaleClient:
    """One serial device. Use from one asyncio event loop; always close it.

    Standalone clients retain quarantine after failed transactions. The shared
    ARM runtime may explicitly enable controlled recovery with a quiet interval.
    A failed OS close remains a hard quarantine.
    """

    @classmethod
    def from_dict(cls, config, *, runtime=None):
        if runtime is not None:
            raise ValueError('ScaleManager runtime is not implemented yet')
        if isinstance(config, dict) and config.get("source") == "massagateway":
            from .gateway import GatewayClient
            return GatewayClient(config)
        if isinstance(config, dict) and config.get("source") == "controller5":
            from .controller5 import ControllerClient
            return ControllerClient(config)
        return cls(config)

    def __init__(self, config, *, serial_factory=None):
        if not isinstance(config, dict):
            raise ValueError('Expected a scale configuration object')
        self.scale_id = config.get('id', '?')
        self.source = config.get('source', '?')
        self.manufacturer = config.get('manufacturer')
        if self.source != 'serial' or self.manufacturer not in ('massa_k', 'tenso_m'):
            raise UnsupportedCombinationError(self.scale_id, self.source, 'driver_not_ready',
                'Этот драйвер ещё не реализован. Неподдерживаемая комбинация источника и производителя.')
        if set(config) != {'id', 'source', 'manufacturer', 'serial', 'protocol'}:
            raise self._error('configuration', 'Некорректные поля конфигурации весов.')
        s, p = config['serial'], config['protocol']
        if not isinstance(s, dict) or not isinstance(p, dict):
            raise self._error('configuration', 'Ожидаются настройки serial и protocol.')
        if set(s) != {'port','baudrate','bytesize','parity','stopbits','read_timeout','write_timeout'}:
            raise self._error('configuration', 'Некорректные поля serial.')
        if self.manufacturer == 'massa_k':
            if set(p) != {'name','weight_mode','units_verified'} or p['name'] != 'massa_k_1c' or p['weight_mode'] not in ('grams','division') or type(p['units_verified']) is not bool:
                raise self._error('configuration', 'Проверьте профиль Масса-К 1С и масштаб.')
        else:
            p = dict(p)
            p.setdefault('units_verified', False)
            if set(p) != {'name','model','address','crc','expected_channel','division_g','units_verified'} or p['name'] != 'tenso_m':
                raise self._error('configuration', 'Проверьте профиль Тензо-М C2.')
            if p['model'] not in ('tv003_05n','tv003_05d') or type(p['expected_channel']) is not int or p['expected_channel'] != 1:
                raise UnsupportedCombinationError(self.scale_id,self.source,'unsupported_protocol','Поддержан одноплатформенный профиль ТВ-003/05Н или ТВ-003/05Д, канал 1.')
            if type(p['address']) is not int or not 1 <= p['address'] <= 127 or type(p['crc']) is not bool or type(p['units_verified']) is not bool:
                raise self._error('configuration','Адрес ТВ-003: 1–127; CRC и подтверждение единиц должны быть заданы явно.')
            try:
                division = Decimal(p['division_g'])
                if not isinstance(p['division_g'],str) or not division.is_finite() or division <= 0:
                    raise ValueError
            except (ValueError, ArithmeticError, TypeError) as exc:
                raise self._error('configuration','Неверная цена деления, г.') from exc
        if (not isinstance(self.scale_id, str) or not self.scale_id.strip()
                or not isinstance(s['port'], str) or not s['port'].strip()
                or type(s['baudrate']) is not int or not 1 <= s['baudrate'] <= 4000000
                or type(s['bytesize']) is not int or s['bytesize'] not in (5,6,7,8)
                or s['parity'] not in ('N','E','O','M','S')
                or type(s['stopbits']) not in (int,float) or s['stopbits'] not in (1,1.5,2)
                or any(type(s[k]) not in (int,float) or not 0.05 <= s[k] <= 60 for k in ('read_timeout','write_timeout'))):
            raise self._error('configuration', 'Проверьте параметры порта и протокола.')
        self._settings, self._protocol = dict(s), dict(p)
        port = s['port']
        self._key = port.upper().removeprefix('\\\\.\\') if sys.platform == 'win32' else os.path.realpath(port)
        self._factory = serial_factory
        self._device = None
        self._reserved = False
        self._lock = asyncio.Lock()
        self._cached = None
        self._cached_at = None
        self._recover_serial = False

    def enable_recovery(self):
        self._recover_serial = True

    def _error(self, code, message):
        return ScaleError(self.scale_id, self.source, code, message)

    async def _io(self, function, *args):
        # Retain ownership until the worker actually finishes, even on cancellation.
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                cancelled = True
                if task.done():
                    break
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError from None
                raise
        if cancelled:
            if task.done() and not task.cancelled():
                task.exception()
            raise asyncio.CancelledError
        return result

    def _open(self):
        if self._device is not None:
            return
        with _ports_lock:
            recovering = self._key in _quarantined
            if self._key in _close_failed or (recovering and not self._recover_serial):
                raise self._error('resync_required', 'После сбоя обмена проверьте кабель, перезапустите весы и затем АРМ.')
            if recovering and time.monotonic() - _quarantine_at.get(self._key, 0) < max(3.0, self._settings['read_timeout'] + self._settings['write_timeout']):
                raise self._error('recovering', 'Ожидание завершения предыдущего обмена…')
            if self._key in _owned:
                raise self._error('port_busy', 'Порт уже занят другим клиентом АРМ.')
            _owned.add(self._key)
            self._reserved = True
        try:
            factory = self._factory
            if factory is None:
                try:
                    from serial import Serial
                except ImportError as exc:
                    raise self._error('dependency_missing', 'Установите pyserial: python -m pip install -r requirements.txt') from exc
                factory = Serial
            s = self._settings
            options = {k:s[k] for k in ('port','baudrate','bytesize','parity','stopbits')}
            options.update(timeout=min(s['read_timeout'], 0.1), write_timeout=s['write_timeout'])
            if sys.platform.startswith('linux'):
                options['exclusive'] = True
            self._device = factory(**options)
            if self._recover_serial:
                # Do not send a request until residual bytes have been drained.
                # A continuous unsolicited stream is not a clean request/response link.
                dev = self._device
                dev.reset_output_buffer()
                dev.reset_input_buffer()
                quiet = max(0.5, self._settings['read_timeout'])
                end = time.monotonic() + quiet + 2.0
                since = time.monotonic()
                while time.monotonic() - since < quiet:
                    if time.monotonic() >= end:
                        raise self._error('recovering', 'Нет паузы в потоке данных весов.')
                    if dev.read(1):
                        since = time.monotonic()
                dev.reset_input_buffer()
                with _ports_lock:
                    _quarantined.discard(self._key)
                    _quarantine_at.pop(self._key, None)
        except ScaleError:
            self._close()
            raise
        except Exception as exc:
            self._close()
            raise self._error('connection_error', 'Не удалось открыть порт. Проверьте имя, права доступа и другие программы.') from exc

    def _close(self):
        self._cached = self._cached_at = None
        device, self._device = self._device, None
        try:
            if device is not None:
                device.close()
        except Exception:
            with _ports_lock:
                _quarantined.add(self._key)
                _close_failed.add(self._key)
            raise self._error('close_error', 'Не удалось закрыть порт; перезапустите АРМ после проверки устройства.')
        finally:
            if self._reserved:
                with _ports_lock:
                    _owned.discard(self._key)
                self._reserved = False

    async def connect(self):
        async with self._lock:
            try:
                await self._io(self._open)
            except asyncio.CancelledError:
                await self._io(self._close)
                raise

    async def disconnect(self):
        async with self._lock:
            await self._io(self._close)

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.disconnect()

    def _invalidate(self):
        with _ports_lock:
            _quarantined.add(self._key)
            _quarantine_at[self._key] = time.monotonic()
        self._close()

    def _transaction(self, deadline):
        if self._device is None:
            raise self._error('not_connected', 'Весы не подключены.')
        if deadline <= time.monotonic():
            raise self._error('timeout', 'Истекло время ожидания.')
        dev = self._device
        deadline = min(deadline, time.monotonic() + self._settings['read_timeout'] + self._settings['write_timeout'])
        try:
            dev.reset_input_buffer()
            is_tenso = self.manufacturer == 'tenso_m'
            packet = tenso_m.request_weight(self._protocol['address'], self._protocol['crc']) if is_tenso else weight_request()
            decoder = tenso_m.FrameDecoder() if is_tenso else None
            dev.write_timeout = min(self._settings['write_timeout'], max(0.001, deadline-time.monotonic()))
            if dev.write(packet) != len(packet):
                raise self._error('incomplete_write', 'Неполная отправка запроса весам.')
            buf = bytearray()
            count = 0
            while time.monotonic() < deadline:
                dev.timeout = min(0.1, max(0.001, deadline-time.monotonic()))
                chunk = dev.read(1)
                if not chunk:
                    continue
                count += len(chunk)
                if count > 4096:
                    raise ProtocolError('too much noise')
                if is_tenso:
                    body = decoder.feed(chunk[0])
                    if body is None:
                        continue
                    if time.monotonic() > deadline:
                        break
                    frame = tenso_m.parse_weight(body,self._protocol['address'],self._protocol['crc'])
                    now = datetime.now(timezone.utc)
                    return ScaleReading(self.scale_id,'tenso_m','serial',frame.weight_kg,'net',Decimal(self._protocol['division_g']),
                        frame.stable,True,True,frame.overload,now,now,None,False,'current',raw={'flags':frame.flags}), time.monotonic()
                buf.extend(chunk)
                start = buf.find(HEADER)
                if start < 0:
                    del buf[:-2]
                    continue
                del buf[:start]
                if len(buf) >= 5 and buf[3:5] != b'\x07\x00':
                    raise ProtocolError('unexpected frame length')
                if len(buf) >= 14:
                    if time.monotonic() > deadline:
                        break
                    frame = parse_weight(bytes(buf))
                    weight = frame.weight_kg(self._protocol['weight_mode'], units_verified=True)
                    now = datetime.now(timezone.utc)
                    return ScaleReading(self.scale_id, 'massa_k', 'serial', weight, 'indicated', frame.division_g,
                        frame.stable, True, True, None, now, now, None, False, 'current',
                        raw={'weight_raw':frame.weight_raw,'division_code':frame.division_code}), time.monotonic()
            raise self._error('timeout', 'Нет полного ответа весов. Проверьте порт, скорость, адрес и протокол.')
        except Exception as exc:
            self._invalidate()
            if isinstance(exc, ScaleError):
                raise
            if isinstance(exc, ProtocolError):
                raise self._error('invalid_response', 'Неверный кадр ответа (длина, команда, поля или CRC).') from exc
            raise self._error('connection_error', 'Ошибка обмена с последовательным портом.') from exc

    def get_cached(self):
        if self._cached is None:
            return None
        # Historical observation only; a caller must explicitly check age for reuse.
        return replace(self._cached, freshness='stale')

    async def read(self, *, timeout=4.0, max_age=2.0, require_stable=False, fresh=False):
        if any(type(v) not in (int,float) or not math.isfinite(v) or v <= 0 for v in (timeout,max_age)):
            raise self._error('configuration', 'Таймаут и максимальный возраст должны быть положительными.')
        if not self._protocol['units_verified']:
            raise self._error('units_unverified', 'Масштаб веса не подтверждён. Сверьте режим с дисплеем и контрольным грузом, затем подтвердите единицы.')
        deadline = time.monotonic() + timeout
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout)
        except TimeoutError as exc:
            raise self._error('timeout', 'Весы заняты; истекло время ожидания.') from exc
        try:
            if self._device is None:
                raise self._error('not_connected', 'Весы не подключены.')
            if not fresh and self._cached is not None and time.monotonic()-self._cached_at <= max_age and (not require_stable or self._cached.stable is True):
                return self._cached
            self._cached = self._cached_at = None
            while time.monotonic() < deadline:
                try:
                    reading, at = await self._io(self._transaction, deadline)
                except asyncio.CancelledError:
                    await self._io(self._invalidate)
                    raise
                if reading.overload is True:
                    raise self._error('overload','Весы сообщают о перегрузе.')
                self._cached, self._cached_at = reading, at
                if not require_stable or reading.stable is True:
                    return reading
                await asyncio.sleep(min(0.1, max(0, deadline-time.monotonic())))
            raise self._error('unstable', 'Стабильное показание не получено за отведённое время.')
        finally:
            self._lock.release()
