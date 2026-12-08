"""One isolated read-only Controller 5 transaction; invoked by controller5.py."""
import json
import sys
from decimal import Decimal, InvalidOperation


def read_controller(obj, cfg):
    addr, channel = cfg['controller_address'], cfg['controller_channel']
    a = obj.GetStatus(addr, channel)
    if type(a) is not int or a not in (-5002, -5003):
        raise ValueError('status_before')
    value = obj.GetWeightNetto(addr, channel)
    b = obj.GetStatus(addr, channel)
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


def main():
    try:
        import pythoncom
        import win32com.client as com
    except ImportError:
        print(json.dumps({'error':'dependency_missing'})); return
    cfg = json.load(sys.stdin)
    pythoncom.CoInitialize()
    obj = None
    try:
        try:
            obj = com.GetActiveObject('Controller.ScAuto')
        except Exception:
            if cfg['attach_only']:
                print(json.dumps({'error':'controller_not_running'})); return
            obj = com.Dispatch('Controller.ScAuto')
        print(json.dumps(read_controller(obj,cfg), allow_nan=False))
    except ValueError as exc:
        print(json.dumps({'error':str(exc)}))
    except Exception:
        print(json.dumps({'error':'ole_error'}))
    finally:
        obj = None
        pythoncom.CoUninitialize()


if __name__ == '__main__':
    main()
