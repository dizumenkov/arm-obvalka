"""MassaGateway diagnostic client: dedicated session, no accounting writes."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import time
from urllib.parse import urlsplit

from .client import ScaleError
from .models import ScaleReading


class GatewayClient:
    def __init__(self, config):
        self.scale_id = config.get('id', '?')
        self.source = 'massagateway'
        self.manufacturer = config.get('manufacturer')
        g = config.get('gateway')
        if (set(config) != {'id','source','manufacturer','gateway'}
                or self.manufacturer not in ('massa_k','tenso_m')
                or not isinstance(self.scale_id,str) or not self.scale_id.strip()
                or not isinstance(g,dict) or set(g) != {'url','scale_id'}
                or not isinstance(g['scale_id'],str) or not g['scale_id'].strip()
                or not isinstance(g['url'],str)):
            raise self.error('configuration','Некорректная конфигурация MassaGateway.')
        try:
            u = urlsplit(g['url'])
            if (u.scheme not in ('ws','wss') or not u.hostname or u.port == 0
                    or u.username is not None or u.password is not None or u.query or u.fragment
                    or any(c.isspace() for c in g['url'])):
                raise ValueError
        except ValueError as exc:
            raise self.error('configuration','Укажите корректный ws:// или wss:// URL шлюза.') from exc
        self.url, self.remote_id = g['url'], g['scale_id']
        self.ws = None
        self.cached = None
        self.lock = asyncio.Lock()
        self.subscribed = False
        # Compare *only* successive source timestamps. Two different hosts
        # need not have synchronized clocks for this to work.
        self._last_observed_at = None
        self._last_advanced_mono = None
        self._confirmed_updates = False

    def error(self, code, message):
        return ScaleError(self.scale_id, self.source, code, message)

    async def connect(self):
        async with self.lock:
            if self.ws is not None:
                return
            try:
                from websockets.asyncio.client import connect
            except ImportError as exc:
                raise self.error('dependency_missing','Установите websockets: python -m pip install -r requirements.txt') from exc
            try:
                self.ws = await connect(self.url, proxy=None, open_timeout=4, close_timeout=1,
                                        max_size=262144, max_queue=16, compression=None)
            except Exception as exc:
                raise self.error('connection_error','Не удалось подключиться к MassaGateway. Проверьте адрес, сеть и порт.') from exc

    async def _close(self):
        ws, self.ws = self.ws, None
        self.cached = None
        self.subscribed = False
        self._last_observed_at = None
        self._last_advanced_mono = None
        self._confirmed_updates = False
        if ws is not None:
            await ws.close()

    async def disconnect(self):
        async with self.lock:
            await self._close()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.disconnect()

    async def _command(self, kind, expected):
        await self.ws.send(json.dumps({'type':kind,'scale_ids':[self.remote_id]}))
        while True:
            try:
                message = json.loads(await self.ws.recv(), parse_float=Decimal)
            except (ValueError, TypeError) as exc:
                raise self.error('invalid_response','MassaGateway вернул некорректный JSON.') from exc
            if not isinstance(message,dict):
                raise self.error('invalid_response','Ожидается JSON-объект шлюза.')
            if message.get('type') == 'error':
                code = message.get('code') or message.get('error')
                # Preserve a machine-readable category where supplied, not arbitrary server text.
                code = code if isinstance(code,str) and code.isascii() and code.replace('_','').isalnum() and len(code)<=64 else 'gateway_error'
                raise self.error(code,'MassaGateway отклонил запрос: '+code+'. Проверьте ID весов.')
            if message.get('type') == expected:
                return message
            # Unsolicited state, scales and pong do not satisfy a command.

    async def _snapshot(self):
        message = await self._command('get','snapshot')
        states = message.get('states')
        if not isinstance(states,list) or any(not isinstance(s,dict) for s in states):
            raise self.error('invalid_response','В snapshot отсутствует массив states.')
        matches = [s for s in states if s.get('scale_id') == self.remote_id]
        if len(matches) != 1:
            raise self.error('unknown_scale','В снимке шлюза нет однозначного ID настроенных весов.')
        return matches[0]

    def _parse(self, s, max_age):
        error = s.get('error')
        if error is not None:
            code = error if isinstance(error,str) and error.isascii() and error.replace('_','').isalnum() and len(error)<=64 else 'gateway_error'
            raise self.error(code,'Шлюз сообщил ошибку весов: '+code)
        if s.get('online') is not True:
            raise self.error('offline','Весы недоступны в MassaGateway.')
        try:
            weight = s['weight_kg']
            division = s.get('division_g')
            stable = s.get('stable')
            if type(weight) not in (int,Decimal) or (division is not None and type(division) not in (int,Decimal)) or (stable is not None and type(stable) is not bool):
                raise ValueError
            weight = Decimal(weight)
            division = None if division is None else Decimal(division)
            observed = datetime.fromisoformat(s['observed_at'])
            if observed.utcoffset() is None or not weight.is_finite() or (division is not None and (not division.is_finite() or division <= 0)):
                raise ValueError
        except (KeyError,TypeError,ValueError,ArithmeticError) as exc:
            raise self.error('invalid_response','Некорректные поля веса или observed_at.') from exc
        now = datetime.now(timezone.utc)  # Metadata only; never compare to observed_at.
        observed = observed.astimezone(timezone.utc)
        received_mono = time.monotonic()
        if self._last_observed_at is not None and observed < self._last_observed_at:
            raise self.error('clock_skew', 'Время наблюдения MassaGateway пошло назад.')
        if self._last_observed_at is None:
            # A single snapshot may be hours old. Require one progression
            # before trusting samples from a new gateway connection.
            self._last_observed_at = observed
            self._last_advanced_mono = received_mono
        elif observed > self._last_observed_at:
            self._last_observed_at = observed
            self._last_advanced_mono = received_mono
            self._confirmed_updates = True
        fresh = (self._confirmed_updates
                 and received_mono - self._last_advanced_mono <= max_age)
        return ScaleReading(self.scale_id,self.manufacturer,self.source,weight,'unknown',division,stable,
                            True,True,None,observed,now,None,False,
                            'current' if fresh else 'stale',raw=s)

    def get_cached(self):
        return None if self.cached is None else replace(self.cached,freshness='stale')

    async def read(self, *, timeout=4.0, max_age=2.0, require_stable=False, fresh=False):
        if any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in (timeout,max_age)):
            raise self.error('configuration','Таймаут и максимальный возраст должны быть положительными.')
        acquired = False
        last_error = None
        try:
            async with asyncio.timeout(timeout):
                await self.lock.acquire()
                acquired = True
                self.cached = None
                if self.ws is None:
                    raise self.error('not_connected','Шлюз не подключён.')
                if not self.subscribed:
                    await self._command('subscribe','subscribed')
                    self.subscribed = True
                baseline = None
                while True:
                    s = await self._snapshot()
                    try:
                        r = self._parse(s,max_age)
                    except ScaleError as exc:
                        if exc.code != 'not_polled':
                            raise
                        last_error = exc
                    else:
                        if baseline is None:
                            baseline = r.observed_at
                        elif r.observed_at < baseline:
                            raise self.error('clock_skew','Время наблюдения шлюза пошло назад.')
                        if (not fresh or r.observed_at > baseline) and r.freshness == 'current' and (not require_stable or r.stable is True):
                            self.cached = r
                            return r
                        last_error = self.error('unstable' if require_stable and r.stable is not True else 'stale',
                                                'Шлюз не предоставил новое пригодное показание за отведённое время.')
                    await asyncio.sleep(0.25)
        except TimeoutError as exc:
            if acquired:
                await self._close()
            raise (last_error or self.error('timeout','Нет ответа MassaGateway за отведённое время.')) from exc
        except (ScaleError, asyncio.CancelledError):
            if acquired:
                await self._close()
            raise
        except Exception as exc:
            if acquired:
                await self._close()
            raise self.error('connection_error','Соединение с MassaGateway прервано.') from exc
        finally:
            if acquired:
                self.lock.release()
