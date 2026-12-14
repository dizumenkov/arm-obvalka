"""TSC/TSPL2 label rendering and local print queue output.

Only the machine running Flask can enumerate and submit print jobs.
Saved weighing data are the source; 1C catalog changes never rewrite labels.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path


class LabelPrintError(ValueError):
    pass


def default_label_settings():
    return {
        "printer": "",
        "auto_print": False,
        "width_mm": 80,
        "height_mm": 50,
        "gap_mm": 2,
        "dpi": 203,
    }


def list_printers():
    """Configured OS queues. Never discover/print through client-supplied ports."""
    if os.name == "nt":
        try:
            import win32print
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            return sorted({entry[2] for entry in win32print.EnumPrinters(flags) if entry[2]}, key=str.casefold)
        except (ImportError, OSError):
            return []
    if not shutil.which("lpstat"):
        return []
    try:
        result = subprocess.run(["lpstat", "-e"], capture_output=True,
                                text=True, timeout=4, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode:
        return []
    return sorted({line.strip() for line in result.stdout.splitlines() if line.strip()}, key=str.casefold)


def _font(size):
    from PIL import ImageFont
    paths = [
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in paths:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default(size=size)


def _fit_text(draw, value, font, max_width):
    """Truncate extremely long names without sending raw Unicode in TSPL."""
    value = str(value or "").replace("\r", " ").replace("\n", " ")
    while value and draw.textbbox((0, 0), value, font=font)[2] > max_width:
        value = value[:-1]
    return value


def render_tspl(record, settings):
    """Black/white bitmap for Cyrillic plus a GS1-128 symbol when available.

    Code 128 subset C: !105 starts C, !102 is FNC1; all AIs in
    01+11+3103 are fixed-length and require no additional separators.
    """
    from PIL import Image, ImageDraw

    dpi = settings["dpi"]
    mm_to_dot = lambda mm: round(mm * dpi / 25.4)
    width = mm_to_dot(settings["width_mm"])
    height = mm_to_dot(settings["height_mm"])
    canvas_width = (width + 7) // 8 * 8
    margin = max(8, mm_to_dot(2))
    image = Image.new("1", (canvas_width, height), 1)
    draw = ImageDraw.Draw(image)

    barcode_data = record.get("barcodeData") or ""
    if barcode_data and not re.fullmatch(r"01\d{14}11\d{6}3103\d{6}", barcode_data):
        raise LabelPrintError("Штрихкод сохранён в неподдерживаемом формате GS1.")
    bar_height = mm_to_dot(11) if barcode_data else 0
    module = max(2, round(dpi * 0.01))
    # 17 code C pairs + START C + FNC1 + check + stop, with quiet zones.
    if barcode_data and width < 255 * module:
        raise LabelPrintError("Этикетка слишком узкая для GS1-128. Увеличьте ширину (рекомендовано от 80 мм).")
    available_height = height - (bar_height + margin * 2 if barcode_data else margin)
    if available_height < mm_to_dot(15):
        raise LabelPrintError("Недостаточная высота для текста и штрихкода.")

    body = _font(max(12, round(dpi * 2.3 / 25.4)))
    head = _font(max(16, round(dpi * 3 / 25.4)))
    large = _font(max(25, round(dpi * 5 / 25.4)))
    y = margin
    step = max(18, round(dpi * 3.8 / 25.4))
    full_width = width - 2 * margin

    draw.text((margin, y), _fit_text(draw, "ВЫХОД ГП" if record["kind"] == "out" else "ВХОД СЫРЬЯ",
                                      head, full_width), font=head, fill=0)
    y += step + 3
    draw.text((margin, y), _fit_text(draw, record.get("name"), body, full_width),
              font=body, fill=0)
    y += step
    weight = str(record.get("weight_kg") or "").replace(".", ",") + " кг"
    draw.text((margin, y), _fit_text(draw, weight, large, full_width),
              font=large, fill=0)
    y += max(step + 9, round(dpi * 7 / 25.4))
    if y + 2 * step > available_height:
        raise LabelPrintError("Недостаточно места для партии/даты. Увеличьте размер этикетки.")
    draw.text((margin, y), _fit_text(draw, "Партия: " + str(record.get("party") or ""),
                                      body, full_width), font=body, fill=0)
    y += step
    draw.text((margin, y), _fit_text(draw, "Дата: " + str(record.get("production_day") or "") +
                                      "  " + str(record.get("time") or ""), body, full_width),
              font=body, fill=0)

    raw_bitmap = bytes(byte ^ 0xFF for byte in image.tobytes())
    commands = (
        f"SIZE {settings['width_mm']} mm,{settings['height_mm']} mm\r\n"
        f"GAP {settings['gap_mm']} mm,0 mm\r\n"
        "DIRECTION 1\r\nREFERENCE 0,0\r\nCLS\r\n"
        f"BITMAP 0,0,{canvas_width // 8},{height},0,"
    ).encode("ascii") + raw_bitmap + b"\r\n"
    if barcode_data:
        x = margin
        y_bar = height - bar_height - margin
        commands += (f'BARCODE {x},{y_bar},"128M",{bar_height},0,0,{module},{module},'
                     f'"!105!102{barcode_data}"\r\n').encode("ascii")
    return commands + b"PRINT 1,1\r\n"


def submit_raw(printer, document):
    """Send RAW TSPL to a configured OS queue, not directly to a network host."""
    if os.name == "nt":
        try:
            import win32print
        except ImportError as exc:
            raise LabelPrintError("Для печати TSC в Windows установите pywin32.") from exc
        handle = win32print.OpenPrinter(printer)
        document_started = False
        page_started = False
        try:
            win32print.StartDocPrinter(handle, 1, ("АРМ Обвалка — этикетка", None, "RAW"))
            document_started = True
            win32print.StartPagePrinter(handle)
            page_started = True
            count = win32print.WritePrinter(handle, document)
            if count != len(document):
                raise LabelPrintError("Не все байты отправлены в очередь печати.")
        finally:
            if page_started:
                win32print.EndPagePrinter(handle)
            if document_started:
                win32print.EndDocPrinter(handle)
            win32print.ClosePrinter(handle)
        return
    if not shutil.which("lp"):
        raise LabelPrintError("Для печати TSC в Linux требуется CUPS (команда lp).")
    try:
        result = subprocess.run(["lp", "-d", printer, "-o", "raw"], input=document,
                                capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabelPrintError("Не удалось передать этикетку в очередь печати.") from exc
    if result.returncode:
        raise LabelPrintError("Очередь печати отклонила задание TSC.")


def print_weighing(record, settings):
    printer = settings.get("printer", "")
    if not printer:
        raise LabelPrintError("В настройках печати этикеток не выбран принтер.")
    if printer not in list_printers():
        raise LabelPrintError("Принтер не найден среди установленных на сервере АРМ.")
    document = render_tspl(record, settings)
    try:
        submit_raw(printer, document)
    except (OSError, RuntimeError) as exc:
        raise LabelPrintError("Ошибка отправки задания в очередь TSC.") from exc
    return {"queued": True, "printer": printer, "record_id": record["id"]}
