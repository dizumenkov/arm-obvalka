"""Native-size label printing: no implicit resize or driver fit-to-page."""
from types import SimpleNamespace
from io import BytesIO
import sys

import pytest
from PIL import Image, ImageOps

import arm_label_printing as printing


def minimal_layout():
    config = printing.default_label_settings()
    layout = config["layout"]
    for field in printing.TEXT_FIELDS:
        layout[field]["enabled"] = False
    layout["barcode"]["enabled"] = False
    layout["fixed_texts"] = [
        {**printing.default_fixed_text(),
         "x_mm": 4, "y_mm": 5, "w_mm": 32, "text": "Тест", "font_pt": 12}
    ]
    return config


def sample():
    return {"id": "test", "kind": "out", "name": "Проверка",
            "weight_kg": "12.345", "party": "123", "production_day": "2026-12-14",
            "barcodeData": ""}


def ink(image):
    return ImageOps.invert(image.convert("L")).histogram()[255]


def test_90_180_270_degree_rotation_preserves_actual_ink_pixels():
    config = minimal_layout()
    original = printing.render_label(sample(), config)
    for angle in (90, 180, 270):
        # Page rotation changes placement, not font/bar width or scale.
        turned = printing.render_label(sample(), {**config, "page_rotation": angle})
        expected = original.rotate(angle, expand=True)
        assert turned.size == expected.size
        assert turned.tobytes() == expected.tobytes()
        assert ink(turned) == ink(original)
    # A portrait layout now fits because it is built BEFORE any rotation.
    portrait = printing.default_label_settings()
    original_full = printing.render_label(sample(), portrait)
    rotated_full = printing.render_label(sample(), {**portrait, "page_rotation": 90})
    assert rotated_full.tobytes() == original_full.rotate(90, expand=True).tobytes()


class _Caps:
    LOGPIXELSX = 1
    LOGPIXELSY = 2
    HORZRES = 3
    VERTRES = 4


class _DC:
    def __init__(self, dpi=203, width=500, height=800):
        self.caps = {1: dpi, 2: dpi, 3: width, 4: height}
        self.drawn = []
        self.pages = 0

    def GetDeviceCaps(self, prop):
        return self.caps[prop]

    def CreatePrinterDC(self, name):
        self.printer = name

    def StartDoc(self, name):
        self.doc = name

    def StartPage(self):
        self.pages += 1

    def EndPage(self):
        pass

    def EndDoc(self):
        pass

    def GetHandleOutput(self):
        return "handle"

    def DeleteDC(self):
        pass


def test_windows_driver_no_stretch_or_dpi_conversion(monkeypatch):
    cfg = minimal_layout()
    cfg["copies"] = 2
    image = printing.render_label(sample(), cfg)
    dc = _DC()
    native = printing._windows_driver_bitmap(image, cfg, dc, _Caps)
    assert native.width == round(cfg["width_mm"] * cfg["dpi"] / 25.4)
    assert native.height == round(cfg["height_mm"] * cfg["dpi"] / 25.4)
    assert ink(native) == ink(image)

    class DummyDib:
        def __init__(self, source):
            self.size = source.size

        def draw(self, output, rectangle):
            dc.drawn.append((output, rectangle, self.size))

    from PIL import ImageWin
    monkeypatch.setattr(ImageWin, "Dib", DummyDib)
    monkeypatch.setitem(sys.modules, "win32ui", SimpleNamespace(CreateDC=lambda: dc))
    monkeypatch.setitem(sys.modules, "win32con", _Caps)
    # Override only this module's os binding (not global os.name).
    monkeypatch.setattr(printing, "os", SimpleNamespace(name="nt"))
    printing.submit_driver("Printer", image, cfg)
    assert dc.printer == "Printer"
    assert dc.pages == 2
    assert len(dc.drawn) == 2
    assert all(rect == (0, 0, native.width, native.height)
               for handle, rect, size in dc.drawn)


def test_windows_driver_rejects_mismatched_dpi_or_printable_area():
    cfg = minimal_layout()
    image = printing.render_label(sample(), cfg)
    with pytest.raises(printing.LabelPrintError, match="TSPL2 / RAW") as error:
        printing._windows_driver_bitmap(image, cfg, _DC(dpi=600), _Caps)
    assert "600×600 dpi" in str(error.value)
    assert "203 dpi" in str(error.value)
    assert "Масштабирование этикетки отключено" in str(error.value)
    with pytest.raises(printing.LabelPrintError, match="Область печати"):
        printing._windows_driver_bitmap(image, cfg, _DC(width=100), _Caps)


def test_windows_driver_rotated_page_is_one_to_one_without_resizing():
    cfg = minimal_layout()
    base = printing.render_label(sample(), cfg)
    for rotation in (90, 270):
        cfg["page_rotation"] = rotation
        image = printing.render_label(sample(), cfg)
        dc = _DC(width=800, height=800)
        native = printing._windows_driver_bitmap(image, cfg, dc, _Caps)
        assert native.size == (base.height, base.width)
        assert native.tobytes() == base.rotate(rotation, expand=True).tobytes()
    # The configured 57-mm width of the printer is not silently enlarged.
    with pytest.raises(printing.LabelPrintError, match="Область печати"):
        printing._windows_driver_bitmap(image, cfg, _DC(width=500), _Caps)


def test_rotated_preview_and_tspl_preserve_complete_prepared_label():
    cfg = printing.default_label_settings()
    original = printing.render_label({**sample(),
        "barcodeData": "0104601234567894112612143103012345"}, cfg)
    assert original.size == (round(57 * 203 / 25.4), round(80 * 203 / 25.4))
    for angle in (0, 90, 180, 270):
        cfg["page_rotation"] = angle
        bitmap = printing.render_label({**sample(),
            "barcodeData": "0104601234567894112612143103012345"}, cfg)
        assert bitmap.tobytes() == original.rotate(angle, expand=True).tobytes()
        assert bitmap.size == ((original.height, original.width)
                               if angle in (90, 270) else original.size)
        preview = Image.open(BytesIO(printing.render_preview_png(cfg)))
        assert preview.size == bitmap.size
        media_width, media_height = printing.rotated_media_mm(cfg)
        assert (media_width, media_height) == ((80, 57)
            if angle in (90, 270) else (57, 80))
        tspl = printing.render_tspl({**sample(),
            "barcodeData": "0104601234567894112612143103012345"}, cfg)
        assert tspl.startswith(f"SIZE {media_width} mm,{media_height} mm\\r\\n".encode())
        # BITMAP's byte stride is padded only in the spool job, not PNG preview.
        expected_bytes_per_row = (bitmap.width + 7) // 8
        assert f"BITMAP 0,0,{expected_bytes_per_row},{bitmap.height},0,".encode() in tspl
        assert tspl.endswith(b"PRINT 1,1\\r\\n")


def test_cups_prints_native_resolution_png_without_fit_to_page(monkeypatch):
    cfg = minimal_layout()
    cfg["copies"] = 3
    image = printing.render_label(sample(), cfg)
    captured = []
    monkeypatch.setattr(printing.shutil, "which", lambda binary: "/usr/bin/lp")
    def fake_run(args, **kwargs):
        assert args[0] == "lp"
        assert "print-scaling=none" in args
        assert "fit-to-page" not in args
        assert "media=Custom.57x80mm" in args
        assert args[args.index("-n") + 1] == "3"
        with Image.open(args[-1]) as png:
            dpi = png.info.get("dpi")
            assert dpi is not None
            assert abs(dpi[0] - 203) < 1 and abs(dpi[1] - 203) < 1
            assert png.size == image.size
            assert ink(png) == ink(image)
        captured.append(args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(printing.subprocess, "run", fake_run)
    printing.submit_driver("CUPS-Label", image, cfg)
    assert len(captured) == 1


def test_cups_rotation_uses_swapped_media_and_identical_image(monkeypatch):
    cfg = minimal_layout()
    cfg["page_rotation"] = 90
    original = printing.render_label(sample(), {**cfg, "page_rotation": 0})
    image = printing.render_label(sample(), cfg)
    assert image.tobytes() == original.rotate(90, expand=True).tobytes()
    monkeypatch.setattr(printing.shutil, "which", lambda binary: "/usr/bin/lp")
    collected = []
    def fake_run(args, **kwargs):
        assert "media=Custom.80x57mm" in args
        assert "print-scaling=none" in args
        with Image.open(args[-1]) as png:
            assert png.size == (original.height, original.width)
            assert ink(png) == ink(original)
        collected.append(True)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(printing.subprocess, "run", fake_run)
    printing.submit_driver("Printer", image, cfg)
    assert collected == [True]
