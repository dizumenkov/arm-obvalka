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
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from PIL import Image, ImageDraw, ImageFont


class LabelPrintError(ValueError):
    pass


TEXT_FIELDS = ("title", "product", "weight", "batch", "date")
FIELD_TITLES = {
    "title": "Направление", "product": "Продукция", "weight": "Масса",
    "batch": "Партия", "date": "Дата производства", "barcode": "GS1-128",
}


def default_fixed_text():
    """A user-created label: no predefined number of text slots."""
    return {"enabled": True, "text": "Новая надпись", "x_mm": 2, "y_mm": 70,
            "w_mm": 32, "font_pt": 8, "max_lines": 1,
            "align": "left", "bold": False}


def default_layout():
    # Coordinates are in millimeters, for the portrait 57 x 80 label.
    def text(x, y, width, size, lines=1, *, bold=False, **extra):
        return {"enabled": True, "x_mm": x, "y_mm": y,
                "w_mm": width, "font_pt": size, "max_lines": lines,
                "align": "left", "bold": bold, **extra}
    return {
        "title": text(2, 3, 36, 11, 2, bold=True, source="static"),
        "product": text(2, 15, 36, 10, 3, source="name"),
        "weight": text(2, 31, 36, 18, bold=True, unit="kg", decimals=3),
        "batch": text(2, 44, 36, 7, 3),
        "date": text(2, 62, 36, 8, 2, format="%Y-%m-%d"),
        "barcode": {"enabled": True, "x_mm": 40, "y_mm": 7,
                    "w_mm": 17, "height_mm": 14, "rotation": 90, "align": "left"},
        "fixed_texts": [],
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
        "page_rotation": 0,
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


def validate_date_pattern(pattern):
    """Portable date directives only; %% is a literal percent sign."""
    if (not isinstance(pattern, str) or not 1 <= len(pattern) <= 64
            or any(ord(char) < 32 or ord(char) == 127 for char in pattern)):
        raise LabelPrintError("Формат даты: укажите строку до 64 символов.")
    index = 0
    has_date = False
    while index < len(pattern):
        if pattern[index] != "%":
            index += 1
            continue
        if index + 1 == len(pattern) or pattern[index + 1] not in "%dmyYHMS":
            raise LabelPrintError("Формат даты допускает только %d, %m, %Y, %y, %H, %M, %S и %%.")
        has_date |= pattern[index + 1] in "dmyYHMS"
        index += 2
    if not has_date:
        raise LabelPrintError("Формат должен содержать хотя бы один параметр даты или времени.")
    return pattern

def _text_for_field(record, key, spec=None):
    spec = spec or {}
    if key == "title":
        if spec.get("source", "static") == "stage_name":
            return str(record.get("stageName") or record.get("stage") or
                       ("ГОТОВАЯ ПРОДУКЦИЯ" if record["kind"] == "out" else "ВХОД СЫРЬЯ"))
        return "ГОТОВАЯ ПРОДУКЦИЯ" if record["kind"] == "out" else "ВХОД СЫРЬЯ"
    if key == "product":
        if spec.get("source", "name") == "full_name":
            return str(record.get("fullName") or record.get("name") or "")
        return str(record.get("name") or "")
    if key == "weight":
        try:
            weight = Decimal(str(record.get("weight_kg") or "0"))
            if not weight.is_finite() or weight < 0:
                raise InvalidOperation
            unit = spec.get("unit", "kg")
            decimals = spec.get("decimals", 3)
            if unit == "g":
                weight *= 1000
            rounded = weight.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
            return f"{rounded:.{decimals}f}".replace(".", ",") + (" г" if unit == "g" else " кг")
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise LabelPrintError("Не удалось отформатировать массу взвешивания.") from exc
    if key == "batch":
        return str(record.get("party") or "")
    if key == "date":
        raw = str(record.get("production_day") or "")
        try:
            pattern = validate_date_pattern(spec.get("format", "%Y-%m-%d"))
            day = date.fromisoformat(raw)
            # Preserve the production date and use the immutable local weighing time.
            directives = re.findall(r"%(.)", pattern)
            if any(code in ("H", "M", "S") for code in directives):
                try:
                    registered = time.fromisoformat(str(record.get("time") or ""))
                except ValueError as exc:
                    raise LabelPrintError("В записи отсутствует корректное время взвешивания.") from exc
                return datetime.combine(day, registered).strftime(pattern)
            return day.strftime(pattern)
        except ValueError as exc:
            raise LabelPrintError("Дата производства имеет неверный формат.") from exc
    raise LabelPrintError("Неизвестное поле этикетки.")


def _wrap(draw, content, font, max_width, max_lines):
    """Respect explicit line breaks and wrap each paragraph within the field."""
    lines = []
    for paragraph in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        text = paragraph.strip()
        if not text:
            lines.append("")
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
        if len(lines) > max_lines:
            raise LabelPrintError("Текст не помещается в макет: измените ширину или число строк поля.")
    return lines


def _draw_text(draw, content, spec, *, title, dpi, width, height):
    dot = lambda mm: round(mm * dpi / 25.4)
    x, y = dot(spec["x_mm"]), dot(spec["y_mm"])
    max_width = dot(spec["w_mm"])
    font = _font(max(8, round(spec["font_pt"] * dpi / 72)),
                 bold=spec.get("bold", False))
    # Text can deliberately run beyond the physical paper. Pillow clips the
    # raster at the canvas edge without scaling the font or blocking printing.
    # This applies to captions only: GS1-128 must still fit completely.
    if x >= width:
        return
    lines = _wrap(draw, content, font, max_width, spec["max_lines"])
    line_height = max(1, round(spec["font_pt"] * dpi / 72 * 1.3))
    if y + len(lines) * line_height > height:
        raise LabelPrintError("Поле «" + title + "» выходит за высоту этикетки.")
    for line in lines:
        real_width = draw.textbbox((0, 0), line, font=font)[2]
        align = spec.get("align", "left")
        if align == "center":
            offset = max(0, (max_width - real_width) // 2)
        elif align == "right":
            offset = max(0, max_width - real_width)
        else:
            offset = 0
        draw.text((x + offset, y), line, font=font, fill=0)
        y += line_height


def rotated_media_mm(settings):
    """Physical print size of the completed raster after page rotation."""
    width, height = settings["width_mm"], settings["height_mm"]
    return (height, width) if settings.get("page_rotation", 0) in (90, 270) else (width, height)


def render_label(record, settings):
    """Build the whole W x H layout first; rotate that finished bitmap afterwards."""
    dpi = settings["dpi"]
    dot = lambda mm: round(mm * dpi / 25.4)
    # These are always the ORIGINAL layout dimensions, independent of rotation.
    width = dot(settings["width_mm"])
    height = dot(settings["height_mm"])
    page_rotation = settings.get("page_rotation", 0)
    if page_rotation not in (0, 90, 180, 270):
        raise LabelPrintError("Поворот страницы должен быть 0, 90, 180 или 270°.")
    canvas = Image.new("1", (width, height), 1)
    draw = ImageDraw.Draw(canvas)
    layout = settings["layout"]

    for key in TEXT_FIELDS:
        spec = layout[key]
        if spec["enabled"]:
            _draw_text(draw, _text_for_field(record, key, spec), spec,
                       title=FIELD_TITLES[key], dpi=dpi, width=width, height=height)

    for index, spec in enumerate(layout.get("fixed_texts", []), 1):
        if spec["enabled"]:
            _draw_text(draw, spec["text"].replace("\\n", "\n"), spec,
                       title=f"Надпись №{index}", dpi=dpi, width=width, height=height)

    if layout["barcode"]["enabled"] and record.get("barcodeData"):
        spec = layout["barcode"]
        symbol = _code128_image(record["barcodeData"], dpi, dot(spec["height_mm"]))
        if spec["rotation"]:
            symbol = symbol.rotate(spec["rotation"], expand=True)
        x, y = dot(spec["x_mm"]), dot(spec["y_mm"])
        max_width = dot(spec["w_mm"])
        if x < 0 or x + max_width > width or y + symbol.height > height:
            raise LabelPrintError("Область GS1-128 выходит за размер макета.")
        if symbol.width > max_width:
            raise LabelPrintError("GS1-128 не помещается в ширину заданного поля.")
        align = spec.get("align", "left")
        offset = ((max_width - symbol.width) // 2 if align == "center" else
                  max_width - symbol.width if align == "right" else 0)
        canvas.paste(symbol, (x + offset, y))

    # Rotate only when the configured W x H layout, including the barcode,
    # has been rendered completely. Do not recalculate coordinates or resize.
    if page_rotation:
        canvas = canvas.rotate(page_rotation, expand=True)
    return canvas


def render_tspl(record, settings):
    """TSPL2 BITMAP output; one spool job can request multiple copies."""
    image = render_label(record, settings)
    media_width_mm, media_height_mm = rotated_media_mm(settings)
    # TSPL BITMAP requires a byte-aligned line. Pad only this raw spool image;
    # neither the original layout nor the PNG preview contains padding.
    if image.width % 8:
        padded = Image.new("1", (((image.width + 7) // 8) * 8, image.height), 1)
        padded.paste(image, (0, 0))
        image = padded
    width_bytes = image.width // 8
    # Keep native bitmap polarity: white=1, black=0 for RAW printing.
    raw = image.tobytes()
    header = (
        f"SIZE {media_width_mm} mm,{media_height_mm} mm\r\n"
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


def _windows_driver_bitmap(image, settings, dc, win32con):
    """Keep printer pixels 1:1; fail instead of stretching to its printable area."""
    dpi = settings["dpi"]
    dx = dc.GetDeviceCaps(win32con.LOGPIXELSX)
    dy = dc.GetDeviceCaps(win32con.LOGPIXELSY)
    if dx != dpi or dy != dpi:
        raise LabelPrintError(
            f"Драйвер сообщает {dx}×{dy} dpi, а макет рассчитан на {dpi} dpi. "
            "Для TSC MB240T (203 dpi) выберите в настройках печати режим "
            "«TSPL2 / RAW» и 203 dpi — он обходит обработку изображения "
            "системным драйвером. Для принтеров АТОЛ настройте штатный "
            "драйвер под физическое разрешение устройства. "
            "Масштабирование этикетки отключено.")
    media_width_mm, media_height_mm = rotated_media_mm(settings)
    width = round(media_width_mm * dpi / 25.4)
    height = round(media_height_mm * dpi / 25.4)
    if image.size != (width, height):
        raise LabelPrintError("Размер растра не соответствует настройкам этикетки.")
    printable_w = dc.GetDeviceCaps(win32con.HORZRES)
    printable_h = dc.GetDeviceCaps(win32con.VERTRES)
    if printable_w < width or printable_h < height:
        raise LabelPrintError(
            "Область печати драйвера меньше этикетки. Задайте точный размер "
            "бумаги и нулевые поля в настройках принтера; масштабирование отключено.")
    return image  # The driver receives the rotated image at native DPI, 1:1.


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
            # The printer DC exposes its true pixel resolution and print area.
            # Do NOT StretchDIBits across HORZRES/VERTRES (old code scaled labels).
            native_image = _windows_driver_bitmap(image, settings, dc, win32con)
            dib = ImageWin.Dib(native_image.convert("RGB"))
            doc_started = False
            try:
                dc.StartDoc("АРМ Обвалка — этикетка")
                doc_started = True
                for _ in range(copies):
                    dc.StartPage()
                    dib.draw(dc.GetHandleOutput(), (0, 0, native_image.width, native_image.height))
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
        # Include the actual raster DPI. Without PNG pHYs metadata CUPS may
        # assume a generic image resolution and change its physical size.
        image.save(path, format="PNG", dpi=(settings["dpi"], settings["dpi"]))
        media_width_mm, media_height_mm = rotated_media_mm(settings)
        media = f"Custom.{media_width_mm}x{media_height_mm}mm"
        try:
            result = subprocess.run(["lp", "-d", printer, "-n", str(copies),
                                     "-o", "media=" + media,
                                     "-o", "print-scaling=none", str(path)],
                                    capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LabelPrintError("Не удалось отправить этикетку в очередь драйвера.") from exc
        if result.returncode:
            raise LabelPrintError("Очередь драйвера отклонила задание печати.")


def render_preview_png(settings):
    sample = {
        "kind": "out", "name": "Говядина бескостная",
        "fullName": "Говядина бескостная охлаждённая",
        "stageName": "Обвалка говядины",
        "weight_kg": "12.345", "party": "(01)04601234567894(11)261214",
        "production_day": "2026-12-14", "time": "12:30:45",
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
