"""One isolated read-only Controller 5 transaction; invoked by controller5.py."""
import json
import sys
from decimal import Decimal, InvalidOperation


def read_controller(obj, cfg, trace=None):
    if trace is None:
        trace = {}
    trace['phase'] = 'GetStatus(before)'
    addr, channel = cfg['controller_address'], cfg['controller_channel']
    a = obj.GetStatus(addr, channel)
    trace['status_before'] = repr(a)
    if type(a) is not int or a not in (-5002, -5003):
        raise ValueError('status_before')
    trace['phase'] = 'GetWeightNetto'
    value = obj.GetWeightNetto(addr, channel)
    trace['weight_raw'] = repr(value)
    trace['phase'] = 'GetStatus(after)'
    b = obj.GetStatus(addr, channel)
    trace['status_after'] = repr(b)
    trace['phase'] = 'validate_reading'
    if type(b) is not int or b not in (-5002, -5003):
        raise ValueError('status_after')
    if type(value) not in (int, float, Decimal):
        raise ValueError('weight_type')
    try:
        weight = Decimal(str(value))
        limit = Decimal(cfg['max_abs_weight_kg'])
        if not weight.is_finite() or weight <= -5000 or abs(weight) > limit:
            raise ValueError('weight_range')
        # Tolerate binary float representation noise, never round off real mass.
        rounded = weight.quantize(Decimal(1).scaleb(-cfg['weight_decimals']))
        if abs(weight - rounded) > Decimal('0.000000001'):
            raise ValueError('weight_precision')
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError('weight_range') from exc
    return {'weight_kg': str(rounded), 'stable': a == b == -5002, 'statuses': [a,b]}


def exception_details(exc):
    result = {'type': type(exc).__name__, 'message': str(exc), 'args': repr(exc.args)}
    hr = getattr(exc, 'hresult', None)
    if isinstance(hr, int):
        result.update(hresult=hr, hresult_hex=f'0x{hr & 0xffffffff:08X}')
    return result


def main():
    trace = {}
    try:
        import pythoncom
        import win32com.client as com
    except ImportError as exc:
        print(json.dumps({'error':'dependency_missing', 'details':exception_details(exc)})); return
    cfg = json.load(sys.stdin)
    obj = None
    initialized = False
    try:
        trace['phase'] = 'CoInitialize'
        pythoncom.CoInitialize()
        initialized = True
        trace['phase'] = 'GetActiveObject'
        try:
            obj = com.GetActiveObject(cfg['prog_id'])
            trace['connection'] = 'GetActiveObject'
        except Exception as exc:
            trace['GetActiveObject_error'] = exception_details(exc)
            if cfg['attach_only']:
                code = ('controller_not_running' if getattr(exc, 'hresult', None) == -2147221021
                        else 'ole_error')
                print(json.dumps({'error':code, 'details':trace})); return
            trace['phase'] = 'Dispatch'
            obj = com.Dispatch(cfg['prog_id'])
            trace['connection'] = 'Dispatch'
        result = read_controller(obj,cfg,trace)
        result['details'] = trace
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        trace['exception'] = exception_details(exc)
        code = str(exc) if isinstance(exc, ValueError) and str(exc) in (
            'status_before','status_after','weight_range','weight_precision','weight_type') else 'ole_error'
        print(json.dumps({'error':code, 'details':trace}))
    finally:
        obj = None
        if initialized:
            pythoncom.CoUninitialize()


if __name__ == '__main__':
    main()
