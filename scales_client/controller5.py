"""Controller 5: serialize OLE calls in killable Python subprocesses."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import subprocess
import sys
import threading
import time

from .client import ScaleError, UnsupportedCombinationError
from .models import ScaleReading


_ole_lock = threading.Lock()


def run_worker(cfg, timeout):
    with subprocess.Popen([sys.executable,'-m','scales_client.controller_worker'],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          text=True,encoding='utf-8') as proc:
        try:
            out, stderr = proc.communicate(json.dumps(cfg),timeout=timeout)
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
    if proc.returncode:
        raise ValueError(f'worker_failed rc={proc.returncode}: {stderr[-4000:]}')
    try:
        return json.loads(out)
    except ValueError as exc:
        raise ValueError(f'Invalid worker response: {out[-2000:]} stderr={stderr[-2000:]}') from exc


class ControllerClient:
    def __init__(self, config, *, runner=run_worker):
        self.scale_id = config.get('id','?')
        self.source = 'controller5'
        self._runner = runner
        cfg = config.get('controller5')
        if config.get('manufacturer') != 'tenso_m':
            raise UnsupportedCombinationError(self.scale_id,self.source,'unsupported_protocol','Controller 5 поддерживает только Тензо-М.')
        required = {'prog_id','controller_address','controller_channel','attach_only','timeout','weight_decimals','max_abs_weight_kg','units_verified'}
        if set(config) != {'id','manufacturer','source','controller5'} or not isinstance(cfg,dict) or set(cfg) != required:
            raise self.error('configuration','Некорректная конфигурация Controller 5.')
        try:
            limit = Decimal(cfg['max_abs_weight_kg'])
            if (cfg['prog_id'] != 'Controller.ScAuto' or type(cfg['controller_address']) is not int or not 0 <= cfg['controller_address'] <= 65535
                or type(cfg['controller_channel']) is not int or cfg['controller_channel'] not in (1,2)
                or type(cfg['attach_only']) is not bool or type(cfg['units_verified']) is not bool
                or type(cfg['timeout']) not in (int,float) or not 0.05 <= cfg['timeout'] <= 60
                or type(cfg['weight_decimals']) is not int or not 0 <= cfg['weight_decimals'] <= 6
                or not limit.is_finite() or not 0 < limit < 5000):
                raise ValueError
        except (ValueError,ArithmeticError,TypeError) as exc:
            raise self.error('configuration','Проверьте параметры OLE; допустимый модуль веса ограничен значением менее 5000 кг.') from exc
        self.cfg = dict(cfg)
        self.connected = False
        self.cached = None
        self.lock = asyncio.Lock()

    def error(self, code, message):
        return ScaleError(self.scale_id,self.source,code,message)

    async def connect(self):
        if sys.platform != 'win32' and self._runner is run_worker:
            raise self.error('platform','Controller 5 / OLE работает только на Windows.')
        self.connected = True

    async def disconnect(self):
        async with self.lock:
            self.connected = False
            self.cached = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self,*exc):
        await self.disconnect()

    def get_cached(self):
        return None if self.cached is None else replace(self.cached,freshness='stale')

    def _call(self, deadline):
        if not _ole_lock.acquire(timeout=max(0,deadline-time.monotonic())):
            raise self.error('port_busy','Controller занят другой операцией.')
        try:
            remaining = min(self.cfg['timeout'],deadline-time.monotonic())
            if remaining <= 0:
                raise self.error('timeout','Истекло время ожидания Controller.')
            try:
                result = self._runner(self.cfg,remaining)
            except subprocess.TimeoutExpired as exc:
                raise self.error('timeout','Controller не ответил; остановлен только Python-работник.') from exc
            except Exception as exc:
                raise self.error('ole_error',f'Ошибка вспомогательного процесса Controller 5: {exc}') from exc
            if result.get('error'):
                code = result['error']
                messages = {'dependency_missing':'Установите pywin32 в Windows: python -m pip install -r requirements-controller5.txt',
                            'controller_not_running':'Запустите Controller 5 в том же сеансе Windows и проверьте OLE-регистрацию.',
                            'status_before':'Controller не подтвердил доступность веса.',
                            'status_after':'Controller потерял доступность после чтения.',
                            'weight_range':'Controller вернул служебный код или вес вне диапазона.',
                            'weight_precision':'Вес не соответствует настроенной точности.',
                            'weight_type':'Controller вернул нечисловой вес.'}
                message = messages.get(code,'Ошибка OLE Controller 5.')
                if result.get('details'):
                    message += ' ' + json.dumps(result['details'], ensure_ascii=False)
                raise self.error(code,message)
            now = datetime.now(timezone.utc)
            return ScaleReading(self.scale_id,'tenso_m',self.source,Decimal(result['weight_kg']),'net',None,result['stable'],True,True,None,now,now,None,False,'current',raw={'statuses':result['statuses'], 'details':result.get('details',{})})
        finally:
            _ole_lock.release()

    async def read(self, *, timeout=4.0,max_age=2.0,require_stable=False,fresh=False):
        if any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in (timeout,max_age)):
            raise self.error('configuration','Таймаут и возраст должны быть положительными.')
        if not self.cfg['units_verified']:
            raise self.error('units_unverified','Подтвердите единицы OLE после сверки с дисплеем и контрольным грузом.')
        deadline = time.monotonic()+timeout
        try:
            await asyncio.wait_for(self.lock.acquire(),timeout)
        except TimeoutError as exc:
            raise self.error('timeout','Controller занят.') from exc
        try:
            if not self.connected:
                raise self.error('not_connected','Controller не подключён.')
            self.cached = None
            while time.monotonic()<deadline:
                task = asyncio.create_task(asyncio.to_thread(self._call,deadline))
                cancelled = False
                while True:
                    try:
                        reading = await asyncio.shield(task)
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
                    if not task.cancelled(): task.exception()
                    raise asyncio.CancelledError
                if not require_stable or reading.stable is True:
                    self.cached = reading
                    return reading
                await asyncio.sleep(min(0.1,max(0,deadline-time.monotonic())))
            raise self.error('unstable','Не получен стабильный вес Controller.')
        finally:
            self.lock.release()
