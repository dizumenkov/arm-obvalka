"""Standalone read-only hardware diagnostics and local scale configuration."""
import argparse
import asyncio
import copy
import json
import logging
import platform
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from decimal import Decimal

from arm_settings import SettingsStore, validate_scale, validate_settings
from scales_client import ScaleClient, ScaleError

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("scale_setup")


def ports():
    from serial.tools.list_ports import comports
    for p in sorted(comports(), key=lambda p: p.device):
        print(f"{p.device}: {p.description} | {p.hwid}")


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def template(old, source, maker):
    s = {k: old[k] for k in ("id", "name", "color")}
    s.update(source=source, manufacturer=maker)
    if source == "controller5":
        s["controller5"] = dict(prog_id="Controller.ScAuto", controller_address=1,
            controller_channel=1, attach_only=True, timeout=4, weight_decimals=3,
            max_abs_weight_kg="1000", units_verified=False)
    else:
        s["serial"] = dict(port="COM1" if sys.platform=="win32" else "/dev/ttyUSB0",
            baudrate=19200, bytesize=8, parity="N", stopbits=1,
            read_timeout=2, write_timeout=1)
        s["protocol"] = (dict(name="massa_k_1c", weight_mode="grams", units_verified=False)
            if maker=="massa_k" else dict(name="tenso_m", model="tv003_05n", address=1,
                crc=True, expected_channel=1, division_g="1", units_verified=False))
    return s


def edit_fields(obj, prefix=""):
    for key, value in obj.items():
        if key in ("id", "source", "manufacturer", "units_verified", "prog_id", "name") and prefix:
            continue
        if isinstance(value, dict):
            edit_fields(value, prefix+key+".")
        else:
            raw = input(f"{prefix}{key} [{value}]: ").strip()
            if raw:
                obj[key] = raw if isinstance(value, str) else json.loads(raw)


async def probe(scale, count, timeout, debug):
    cfg = {k: copy.deepcopy(v) for k,v in scale.items() if k not in ("name","color","stabilization")}
    section = cfg["controller5" if cfg["source"]=="controller5" else "protocol"]
    # Temporary diagnostic permission only. Never persist automatically.
    section["units_verified"] = True
    client = ScaleClient.from_dict(cfg)
    if debug and cfg["source"]=="serial":
        from serial import Serial
        class TraceSerial(Serial):
            def write(self, data):
                log.debug("TX %s", bytes(data).hex(" "))
                return super().write(data)
            def read(self, size=1):
                data = super().read(size)
                if data:
                    log.debug("RX %s", data.hex(" "))
                return data
        client = ScaleClient(cfg, serial_factory=TraceSerial)
    readings = []
    async with client:
        for i in range(count):
            start = time.monotonic()
            r = await client.read(timeout=timeout, max_age=2, fresh=True)
            show(dict(sample=i+1, elapsed_ms=round((time.monotonic()-start)*1000),
                      weight_kg=r.weight_kg, stable=r.stable, online=r.online,
                      freshness=r.freshness, overload=r.overload, raw=r.raw))
            if not r.online or r.weight_kg is None or r.error_code or r.overload is True or r.freshness!="current":
                raise ValueError("Unusable reading")
            readings.append(r)
            if i+1<count:
                await asyncio.sleep(0.5)
    return readings


def controller_diagnostics(scale, args):
    from scales_client.controller5 import run_worker
    cfg = dict(scale["controller5"])
    print("Controller 5 OLE registration (32-bit / 64-bit):")
    for bits in (32, 64):
        try:
            result = subprocess.run(
                ["reg", "query", r"HKCR\Controller.ScAuto\CLSID", f"/reg:{bits}"],
                capture_output=True, text=True, errors="replace", timeout=5)
            show(dict(registry_bits=bits, returncode=result.returncode,
                      stdout=result.stdout.strip(), stderr=result.stderr.strip()))
        except (OSError, subprocess.TimeoutExpired) as exc:
            show(dict(registry_bits=bits, error=str(exc)))
    cfg["attach_only"] = True
    try:
        result = run_worker(cfg, args.timeout)
        show(dict(test="GetActiveObject", result=result))
    except Exception as exc:
        show(dict(test="GetActiveObject", error=repr(exc)))
    if args.test_dispatch:
        print("Dispatch fallback may start a new COM server.")
        cfg["attach_only"] = False
        try:
            show(dict(test="GetActiveObject / Dispatch fallback",
                      result=run_worker(cfg, args.timeout)))
        except Exception as exc:
            show(dict(test="Dispatch fallback", error=repr(exc)))
    else:
        print("Use --test-dispatch to explicitly allow COM activation on attach failure.")


def check(scale, args):
    print("Diagnostic readings only; compare with physical display.")
    show(scale)
    try:
        if scale['source'] == 'controller5':
            controller_diagnostics(scale, args)
        return asyncio.run(probe(scale,args.count,args.timeout,args.debug))
    except ScaleError as exc:
        log.error("[%s] %s",exc.code,exc)
        if args.debug:
            log.exception("Driver traceback")
    except Exception:
        log.exception("Diagnostic failed")
    return []


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--instance",type=Path,default=ROOT/"instance")
    p.add_argument("--list-ports",action="store_true")
    p.add_argument("--scale",help="Scale ID from settings.json")
    p.add_argument("--edit",action="store_true",help="Interactively edit and optionally save")
    p.add_argument("--count",type=int,default=3)
    p.add_argument("--timeout",type=float,default=4)
    p.add_argument("--debug",action="store_true")
    p.add_argument("--test-dispatch",action="store_true",
                   help="Allow diagnostic COM activation if GetActiveObject fails")
    args = p.parse_args()
    if not 1<=args.count<=100 or not 0.1<=args.timeout<=60:
        p.error("count 1..100; timeout 0.1..60")
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s")
    print(f"Python {sys.version.split()[0]} ({struct.calcsize('P')*8}-bit) | {platform.platform()} | {sys.executable}")
    if args.list_ports:
        ports()
        return 0
    store = SettingsStore(args.instance)
    if not store.path.is_file() or store.path.is_symlink():
        p.error("Existing regular settings.json required")
    original = store.path.read_bytes()
    data = store.load()
    print("Stop ARM before diagnostics. For direct COM/USB, release the port in Controller 5.")
    if args.scale is None:
        for s in data["scales"]:
            print(s["id"],s["name"],s["source"])
        if not args.edit:
            return 0
        args.scale = input("Scale ID: ").strip()
    old = next((s for s in data["scales"] if s["id"]==args.scale),None)
    if old is None:
        p.error("Unknown scale ID")
    scale = copy.deepcopy(old)
    if args.edit:
        ports()
        source = input(f"Source serial/controller5 [{old['source']}]: ").strip() or old["source"]
        if source not in ("serial","controller5"):
            p.error("Select serial or controller5")
        maker = "tenso_m" if source=="controller5" else (
            input(f"Manufacturer massa_k/tenso_m [{old.get('manufacturer','tenso_m')}]: ").strip()
            or old.get("manufacturer","tenso_m"))
        if maker not in ("massa_k","tenso_m"):
            p.error("Unknown manufacturer")
        if source!=old["source"] or maker!=old.get("manufacturer"):
            scale=template(old,source,maker)
        scale["name"]=input(f"Name [{scale['name']}]: ").strip() or scale["name"]
        edit_fields(scale["controller5" if source=="controller5" else "serial"],
                    "controller5." if source=="controller5" else "serial.")
        if source=="serial":
            edit_fields(scale["protocol"],"protocol.")
        scale=validate_scale(scale)
        section=scale["controller5" if source=="controller5" else "protocol"]
        if scale!=old:
            section["units_verified"]=False
    if scale["source"] not in ("serial","controller5"):
        p.error("Only serial and Controller 5 are supported")
    if scale["source"]=="controller5" and sys.platform!="win32":
        p.error("Controller 5 OLE requires Windows")
    readings=check(scale,args)
    if not args.edit:
        return 0 if readings else 1
    section=scale["controller5" if scale["source"]=="controller5" else "protocol"]
    if readings and not section["units_verified"]:
        print("Verify the display and a known reference load before confirming units.")
        section["units_verified"]=input("Units verified with reference load? Type YES: ")=="YES"
    data["scales"]=[scale if s["id"]==scale["id"] else s for s in data["scales"]]
    validate_settings(data)
    show(scale)
    if input("Save settings.json? Type SAVE: ")!="SAVE":
        print("Not saved")
        return 0 if readings else 1
    if store.path.read_bytes()!=original:
        raise RuntimeError("settings.json changed during diagnostics; restart")
    backup=store.directory/("settings.before-scale-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".json")
    import os
    fd=os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(original)
    store.save(data)
    print("Saved:",store.path,"Backup:",backup)
    return 0 if readings else 1


if __name__=="__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        logging.exception("Scale setup failed")
        sys.exit(1)
