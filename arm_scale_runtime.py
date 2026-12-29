"""On-demand, shared live readings for a single local Flask process.

One worker per configured device, idle expiry, no network I/O in request threads.
The result is diagnostic display data, never an accounting authorization.
"""
import asyncio
import copy
from collections import deque
from decimal import Decimal
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
import threading
import time

from scales_client import ScaleClient, ScaleError
 

LOGGER = logging.getLogger(__name__)
LOG_REPEAT_INTERVAL = 60.0

MAX_AGE = 2.0
INTERVAL = 0.5
IDLE = 5.0
SERIAL_RECOVERY_SAMPLES = 3
SERIAL_FIRST_RETRY = 3.0
SERIAL_NEXT_RETRY = 5.0


def unavailable(code, message):
    return {'ok': False, 'weight_kg': None, 'stable': None, 'freshness': 'unknown',
            'overload': None, 'error_code': code, 'message': message}


class WeightStabilizer:
    def __init__(self, settings=None):
        settings = settings or {}
        self.mode = settings.get("mode", "hardware")
        self.tolerance = Decimal(settings.get("tolerance_g", 100)) / 1000
        self.window = settings.get("window_seconds", 2)
        self.minimum = settings.get("min_samples", 5)
        self.reset()

    def reset(self):
        self.samples = deque()
        self.anchor = None
        self.last_observed = None
        self.last_at = None
        self.last_result = (False, None)
        self.require_window = False

    def update(self, weight, hardware, observed, now):
        if self.mode == "hardware":
            return hardware, "hardware" if hardware is True else None
        weight = Decimal(str(weight))
        if not weight.is_finite() or weight <= 0:
            self.reset()
            return False, None
        if observed == self.last_observed:
            if self.last_at is not None and now - self.last_at < MAX_AGE:
                return self.last_result
            self.reset()
            self.last_observed = observed
            return False, None
        if self.last_at is not None and now - self.last_at >= MAX_AGE:
            self.reset()
        self.last_observed, self.last_at = observed, now
        self.samples.append((now, weight))
        # The time window and number of distinct readings are both minimums.
        # Slow devices may need a longer window; never discard the samples
        # needed to satisfy the minimum count.
        while len(self.samples) > self.minimum and self.samples[1][0] <= now - self.window:
            self.samples.popleft()
        spread = max(w for _, w in self.samples) - min(w for _, w in self.samples)
        if (self.anchor is not None and abs(weight - self.anchor) > self.tolerance) or spread > self.tolerance:
            self.anchor = None
            self.samples.clear()
            self.samples.append((now, weight))
            self.require_window = True
            self.last_result = (False, None)
            return self.last_result
        ready = (len(self.samples) >= self.minimum and now - self.samples[0][0] >= self.window)
        if ready:
            self.require_window = False
        hw_ready = self.mode == "combined" and hardware is True and not self.require_window
        if self.anchor is None and (ready or hw_ready):
            self.anchor = weight
        if self.anchor is not None and (ready or hw_ready):
            self.last_result = (True, "hardware" if hw_ready else "software")
        else:
            self.last_result = (False, None)
        return self.last_result


class LiveScale:
    def __init__(self, config, factory, *, reconnect=False):
        self.config = copy.deepcopy(config)
        self.factory = factory
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.demand = time.monotonic()
        self.keep_alive_until = self.demand + (15.0 if reconnect else 0.0)
        self.value = unavailable('recovering','Восстановление связи…') if reconnect else unavailable('connecting','Подключение…')
        self.expires = None
        self._gateway_last_observed = None
        self._gateway_advanced_at = None
        self._last_logged_error = None
        self._last_error_log_at = 0.0
        self.thread = threading.Thread(target=self.run, name='arm-scale-'+config['id'], daemon=True)
        self.thread.start()

    def log_error(self, code, message, *, unexpected=False):
        # A disconnected device is retried often; report changes immediately
        # and repeating failures at most once a minute per scale.
        key = (code, message)
        now = time.monotonic()
        if key == self._last_logged_error and now - self._last_error_log_at < LOG_REPEAT_INTERVAL:
            return
        self._last_logged_error, self._last_error_log_at = key, now
        if unexpected:
            LOGGER.exception("Scale %s (%s) [%s]: %s",
                             self.config['id'], self.config['source'], code, message)
        else:
            LOGGER.warning("Scale %s (%s) [%s]: %s",
                           self.config['id'], self.config['source'], code, message)

    def clear_logged_error(self):
        self._last_logged_error = None

    def publish(self, value, expires=None):
        with self.lock:
            self.value, self.expires = value, expires

    def snapshot(self):
        with self.lock:
            self.demand = time.monotonic()
            if self.expires is not None and self.demand > self.expires:
                return unavailable('stale','Показание устарело')
            result = dict(self.value)
            if self.expires is not None:
                result['valid_for_ms'] = max(0, int((self.expires-self.demand)*1000))
            return result

    def active(self):
        with self.lock:
            now = time.monotonic()
            return not self.stop.is_set() and (now-self.demand < IDLE or now < self.keep_alive_until)

    async def delay(self, duration):
        until = time.monotonic()+duration
        while self.active() and time.monotonic()<until:
            await asyncio.sleep(min(0.1,max(0,until-time.monotonic())))

    async def work(self):
        config = {k:v for k,v in self.config.items() if k not in ('name','color','stabilization')}
        serial = config['source'] == 'serial'
        failures = 0
        while self.active():
            samples = 0
            stabilizer = WeightStabilizer(self.config.get('stabilization'))
            try:
                client = self.factory(config)
                if serial and isinstance(client, ScaleClient):
                    client.enable_recovery()
                async with client:
                    while self.active():
                        reading = await client.read(timeout=4.0,max_age=MAX_AGE,
                                                    fresh=config['source']!='massagateway')
                        if (not reading.online or not reading.transport_connected or reading.weight_kg is None
                                or reading.error_code or reading.freshness!='current' or reading.overload is True
                                or reading.observed_at is None):
                            samples = 0
                            stabilizer.reset()
                            self.publish(unavailable('unusable','Нет актуального показания'))
                        else:
                            if config['source'] == 'massagateway':
                                # Gateway/ARM clocks are independent. Freshness
                                # comes from observed_at progression as measured
                                # by ARM's *monotonic* clock, not wall-clock delta.
                                if (self._gateway_last_observed is None
                                        or reading.observed_at != self._gateway_last_observed):
                                    self._gateway_last_observed = reading.observed_at
                                    self._gateway_advanced_at = time.monotonic()
                                age = time.monotonic() - self._gateway_advanced_at
                            else:
                                age = (datetime.now(timezone.utc)-reading.observed_at).total_seconds()
                            if not 0 <= age < MAX_AGE:
                                samples = 0
                                stabilizer.reset()
                                self.publish(unavailable('stale','Показание устарело'))
                            else:
                                samples += 1
                                if serial and samples < SERIAL_RECOVERY_SAMPLES:
                                    self.publish(unavailable('recovering',f'Проверка связи: {samples}/{SERIAL_RECOVERY_SAMPLES}'))
                                    await self.delay(INTERVAL)
                                    continue
                                failures = 0
                                self.clear_logged_error()
                                stable, method = stabilizer.update(reading.weight_kg, reading.stable,
                                                                   reading.observed_at, time.monotonic())
                                message = ('Стабильно (программно)' if method == 'software' else
                                           'Стабильно' if stable is True else
                                           'Ожидание стабилизации' if stable is False else 'Стабильность неизвестна')
                                self.publish({'ok':True,'weight_kg':format(reading.weight_kg,'f'),
                                              'stable':stable,'stability_method':method,'hardware_stable':reading.stable,'freshness':'current','overload':reading.overload,
                                              'observed_at':reading.observed_at.isoformat(),'sample_time_known':reading.sample_time_known,
                                              'message':message},time.monotonic()+MAX_AGE-age)
                        await self.delay(INTERVAL)
            except ScaleError as exc:
                self.log_error(exc.code, str(exc))
                failures += 1
                recoverable = serial and exc.code in ('timeout','connection_error','incomplete_write','invalid_response','recovering','port_busy','not_connected')
                self.publish(unavailable('recovering','Восстановление связи… '+str(exc)) if recoverable else unavailable(exc.code,str(exc)))
                await self.delay((SERIAL_FIRST_RETRY if failures == 1 else SERIAL_NEXT_RETRY) if recoverable else 2.0)
            except Exception:
                self.log_error('read_error', 'Ошибка чтения весов', unexpected=True)
                self.publish(unavailable('read_error','Ошибка чтения весов'))
                failures += 1
                await self.delay((SERIAL_FIRST_RETRY if failures == 1 else SERIAL_NEXT_RETRY) if serial else 2.0)

    def run(self):
        try:
            asyncio.run(self.work())
        finally:
            self.publish(unavailable('disconnected','Опрос остановлен'))


class ScaleRuntime:
    def __init__(self, factory=ScaleClient.from_dict):
        self.factory = factory
        self.workers = {}
        self.lock = threading.RLock()
        self.admin_lock = threading.Lock()
        self.suspended = False
        self.reconnect_pending = set()

    def reconnect(self, config):
        """Stop only the selected worker; never overlap ownership of its port."""
        if not self.admin_lock.acquire(blocking=False):
            return False
        try:
            with self.lock:
                if self.suspended:
                    return False
                key = config['id']
                self.reconnect_pending.add(key)
                worker = self.workers.get(key)
                if worker:
                    worker.stop.set()
                    worker.publish(unavailable('recovering','Переподключение…'))
                if worker is None or not worker.thread.is_alive():
                    self.workers[key] = LiveScale(config,self.factory,reconnect=True)
                    self.reconnect_pending.discard(key)
                return True
        finally:
            self.admin_lock.release()

    def get(self, config):
        if config['source']=='demo':
            return unavailable('manual','Ручной ввод')
        with self.lock:
            if self.suspended:
                return unavailable('paused','Опрос приостановлен для настройки')
            for key, worker in list(self.workers.items()):
                if not worker.thread.is_alive():
                    del self.workers[key]
            worker = self.workers.get(config['id'])
            if worker and (worker.config != config or worker.stop.is_set()):
                worker.stop.set()
                return unavailable('connecting','Переподключение…')
            if worker is None:
                key = config['id']
                worker = self.workers[key] = LiveScale(config,self.factory,reconnect=key in self.reconnect_pending)
                self.reconnect_pending.discard(key)
            return worker.snapshot()

    @contextmanager
    def paused(self):
        """Stop workers before administrative changes or a diagnostic transaction.

        Never open a second port while an old read is still running.
        """
        if not self.admin_lock.acquire(blocking=False):
            yield False
            return
        try:
            with self.lock:
                self.suspended = True
                workers = list(self.workers.values())
                for worker in workers:
                    worker.stop.set()
            deadline = time.monotonic()+7.0
            for worker in workers:
                worker.thread.join(max(0,deadline-time.monotonic()))
            yield not any(worker.thread.is_alive() for worker in workers)
        finally:
            with self.lock:
                self.suspended = False
            self.admin_lock.release()
