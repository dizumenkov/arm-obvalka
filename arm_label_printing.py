"""Label layout rendering, GS1-128 and installed Windows/CUPS printer queues.

Printer access is always server side; no caller-supplied host, IP, path or port.
"""
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


class LabelPrintError(ValueError):
    pass


TEXT_FIELDS = ("title", "product", "weight", "batch", "date")
FIELD_TITLES = {
    "title": "Направление", "product": "Продукция", "weight": "Масса",
    "batch": "Партия", "date": "Дата производства", "barcode": "GS1-128",
}


def default_layout():
    # Coordinates are in millimeters; the default portrait media is 57 x 80.
    def text(x, y, width, size, lines=1):
        return {"enabled": True, "x_mm": x, "y_mm": y,
                "w_mm": width, "font_pt": size, "max_lines": lines}
    return {
        "title": text(2, 3, 36, 11, 2),
        "product": text(2, 15, 36, 10, 3),
        "weight": text(2, 31, 36, 18),
        "batch": text(2, 44, 36, 7, 3),
        "date": text(2, 62, 36, 8, 2),
        "barcode": {"enabled": True, "x_mm": 40, "y_mm": 7,
                    "height_mm": 14, "rotation": 90},
    }


def default_label_settings():
    return {
        "printer": "",
        "auto_print": False,  # Only new OUT operations trigger auto print.
        "width_mm": 57,
        "height_mm": 80,
        "gap_mm": 2,
        "dpi": 203,  # MB240T hardware: 203 dpi.
        "copies": 1,
        "mode": "driver",  # universal OS driver; TSPL/RAW opt-in for TSC.
        "layout": default_layout(),
    }


def list_printers():
    """Only printers installed on the Flask host (USB and shared/network queues)."""
    if os.name == "nt":
        try:
            import win32print
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            return sorted({row[2] for row in win32print.EnumPrinters(flags) if row[2]},
                          key=str.casefold)
        except (ImportError, OSError):
            return []
    if not shutil.which("lpstat"):
        return []
    try:
        result = subprocess.run(["lpstat", "-e"], capture_output=True,
                                text=True, timeout=4, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return sorted({p.strip() for p in result.stdout.splitlines() if p.strip()},
                  key=str.casefold) if result.returncode == 0 else []


def _font(dots, bold=False):
    candidates = [
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=dots)
    return ImageFont.load_default(size=dots)


def _code128_image(data, dpi, bar_height_dots):
    """Build GS1-128 raster: Code C start, FNC1, fixed-length AI values.

    reportlab supports FNC1 (\\xf1); we ensure it is encoded as codeword 102,
    so a generic Windows/ATOЛ driver prints the same GS1 data as a TSC.
    """
    from reportlab.graphics.barcode.code128 import Code128

    if not re.fullmatch(r"01\d{14}11\d{6}3103\d{6}", data):
        raise LabelPrintError("Штрихкод сохранён в неподдерживаемом формате GS1.")
    bar = Code128("\xf1" + data, barWidth=1, barHeight=bar_height_dots)
    bar.validate()
    codes = bar.encode()
    if len(codes) < 3 or codes[0] != 105 or codes[1] != 102:
        raise LabelPrintError("Не удалось сформировать GS1-128 с FNC1.")
    pattern = bar.decompose()
    module = max(2, round(dpi * 0.25 / 25.4))
    quiet = 10 * module
    width = 2 * quiet + sum((ord(c.lower()) - 96) * module for c in pattern)
    image = Image.new("1", (width, bar_height_dots), 1)
    draw = ImageDraw.Draw(image)
    x = quiet
    for char in pattern:
        w = (ord(char.lower()) - 96) * module
        if char.isupper():
            draw.rectangle((x, 0, x + w - 1, bar_height_dots - 1), fill=0)
        x += w
    return image


def _text_for_field(record, key):
    if key == "title":
        return "ГОТОВАЯ ПРОДУКЦИЯ" if record["kind"] == "out" else "ВХОД СЫРЬЯ"
    if key == "product":
        return str(record.get("name") or "")
    if key == "weight":
        return str(record.get("weight_kg") or "").replace(".", ",") + " кг"
    if key == "batch":
        return "Партия: " + str(record.get("party") or "")
    if key == "date":
        return "Дата: " + str(record.get("production_day") or "")
    raise LabelPrintError("Неизвестное поле этикетки.")


def _wrap(draw, content, font, max_width, max_lines):
    """Break long values into lines without clipping the GS1 lot silently."""
    text = content.replace("\n", " ").replace("\r", " ").strip()
    lines = []
    while text:
        if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
            lines.append(text)
            break
        size = len(text)
        while size > 1 and draw.textbbox((0, 0), text[:size], font=font)[2] > max_width:
            size -= 1
        if size == 1 and draw.textbbox((0, 0), text[:1], font=font)[2] > max_width:
            raise LabelPrintError("Поле макета слишком узкое для текста.")
        cut = text.rfind(" ", 0, size + 1)
        if cut <= 0 or cut < size // 2:
            cut = size
        lines.append(text[:cut].strip())
        text = text[cut:].lstrip()
        if len(lines) >= max_lines and text:
            raise LabelPrintError("Текст не помещается в макет: измените ширину или число строк поля.")
    return lines


def render_label(record, settings):
    """Render a label bitmap for OS drivers and TSPL. Coordinates in mm."""
    dpi = settings["dpi"]
    dot = lambda mm: round(mm * dpi / 25.4)
    width = dot(settings["width_mm"])
    height = dot(settings["height_mm"])
    # Width rounded to a whole byte for TSPL BITMAP without lost final dots.
    canvas = Image.new("1", (((width + 7) // 8) * 8, height), 1)
    draw = ImageDraw.Draw(canvas)
    layout = settings["layout"]

    for key in TEXT_FIELDS:
        spec = layout[key]
        if not spec["enabled"]:
            continue
        x, y = dot(spec["x_mm"]), dot(spec["y_mm"])
        max_width = dot(spec["w_mm"])
        font = _font(max(8, round(spec["font_pt"] * dpi / 72)),
                     bold=key in ("title", "weight"))
        if x + max_width > width or x < 0:
            raise LabelPrintError("Поле «" + FIELD_TITLES[key] + "» выходит за ширину этикетки.")
        lines = _wrap(draw, _text_for_field(record, key), font, max_width,
                      spec["max_lines"])
        line_height = max(1, round(spec["font_pt"] * dpi / 72 * 1.3))
        if y + len(lines) * line_height > height:
            raise LabelPrintError("Поле «" + FIELD_TITLES[key] + "» выходит за высоту этикетки.")
        for line in lines:
            draw.text((x, y), line, font=font, fill=0)
            y += line_height

    if layout["barcode"]["enabled"] and record.get("barcodeData"):
        spec = layout["barcode"]
        symbol = _code128_image(record["barcodeData"], dpi, dot(spec["height_mm"]))
        if spec["rotation"]:
            symbol = symbol.rotate(spec["rotation"], expand=True)
        x, y = dot(spec["x_mm"]), dot(spec["y_mm"])
        if x + symbol.width > width or y + symbol.height > height:
            raise LabelPrintError("GS1-128 не помещается в макет. Поверните на 90° или измените расположение.")
        canvas.paste(symbol, (x, y))
    return canvas


def render_tspl(record, settings):
    """TSPL2 BITMAP output; one spool job can request multiple copies."""
    image = render_label(record, settings)
    width_bytes = image.width // 8
    raw = bytes(byte ^ 0xFF for byte in image.tobytes())
    header = (
        f"SIZE {settings['width_mm']} mm,{settings['height_mm']} mm\r\n"
        f"GAP {settings['gap_mm']} mm,0 mm\r\n"
        "DIRECTION 1\r\nREFERENCE 0,0\r\nCLS\r\n"
        f"BITMAP 0,0,{width_bytes},{image.height},0,"
    ).encode("ascii")
    return header + raw + f"\r\nPRINT {settings['copies']},1\r\n".encode("ascii")


def submit_raw(printer, document):
    """Submit TSPL bytes to a Windows RAW spooler or Linux CUPS raw queue."""
    if os.name == "nt":
        try:
            import win32print
        except ImportError as exc:
            raise LabelPrintError("Для печати Windows установите pywin32.") from exc
        handle = win32print.OpenPrinter(printer)
        started = page = False
        try:
            win32print.StartDocPrinter(handle, 1, ("АРМ Обвалка — этикетка", None, "RAW"))
            started = True
            win32print.StartPagePrinter(handle)
            page = True
            if win32print.WritePrinter(handle, document) != len(document):
                raise LabelPrintError("Отправлены не все байты TSPL.")
        finally:
            if page:
                win32print.EndPagePrinter(handle)
            if started:
                win32print.EndDocPrinter(handle)
            win32print.ClosePrinter(handle)
        return
    if not shutil.which("lp"):
        raise LabelPrintError("Для печати Linux требуется CUPS (lp).")
    try:
        result = subprocess.run(["lp", "-d", printer, "-o", "raw"], input=document,
                                capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabelPrintError("Не удалось отправить TSPL в очередь.") from exc
    if result.returncode:
        raise LabelPrintError("Очередь печати отклонила TSPL-задание.")


def submit_driver(printer, image, settings):
    """Send via a system-installed printer driver: both TSC and ATOL supported.

    Windows requires the driver form/media set to the chosen label size.
    Linux CUPS must have the image-to-printer conversion filters installed.
    """
    copies = settings["copies"]
    if os.name == "nt":
        try:
            import win32ui
            import win32con
            from PIL import ImageWin
        except ImportError as exc:
            raise LabelPrintError("Для печати через драйвер Windows требуется pywin32.") from exc
        dc = win32ui.CreateDC()
        try:
            dc.CreatePrinterDC(printer)
            dib = ImageWin.Dib(image.convert("RGB"))
            doc_started = False
            try:
                dc.StartDoc("АРМ Обвалка — этикетка")
                doc_started = True
                w, h = dc.GetDeviceCaps(win32con.HORZRES), dc.GetDeviceCaps(win32con.VERTRES)
                for _ in range(copies):
                    dc.StartPage()
                    dib.draw(dc.GetHandleOutput(), (0, 0, w, h))
                    dc.EndPage()
            finally:
                if doc_started:
                    dc.EndDoc()
        finally:
            dc.DeleteDC()
        return
    if not shutil.which("lp"):
        raise LabelPrintError("Для печати через драйвер Linux требуется CUPS (lp).")
    with tempfile.TemporaryDirectory(prefix="arm-label-") as directory:
        path = Path(directory) / "label.png"
        image.save(path, format="PNG")
        media = f"Custom.{settings['width_mm']}x{settings['height_mm']}mm"
        try:
            result = subprocess.run(["lp", "-d", printer, "-n", str(copies),
                                     "-o", "media=" + media, "-o", "fit-to-page", str(path)],
                                    capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LabelPrintError("Не удалось отправить этикетку в очередь драйвера.") from exc
        if result.returncode:
            raise LabelPrintError("Очередь драйвера отклонила задание печати.")


def render_preview_png(settings):
    sample = {
        "kind": "out", "name": "Говядина бескостная",
        "weight_kg": "12.345", "party": "(01)04601234567894(11)261214",
        "production_day": "2026-12-14",
        "barcodeData": "0104601234567894112612143103012345",
    }
    output = io.BytesIO()
    render_label(sample, settings).save(output, "PNG")
    return output.getvalue()


def print_weighing(record, settings):
    printer = settings.get("printer") or ""
    if not printer:
        raise LabelPrintError("В настройках печати этикеток не выбран принтер.")
    if printer not in list_printers():
        raise LabelPrintError("Принтер не найден среди системных очередей сервера АРМ.")
    try:
        if settings["mode"] == "tspl":
            submit_raw(printer, render_tspl(record, settings))
        else:
            submit_driver(printer, render_label(record, settings), settings)
    except (OSError, RuntimeError) as exc:
        raise LabelPrintError("Сбой системной очереди печати.") from exc
    return {"queued": True, "printer": printer, "record_id": record["id"],
            "copies": settings["copies"], "mode": settings["mode"]}
