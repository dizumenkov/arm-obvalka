"""Overflowing label captions are cropped at the physical paper edge.

Text can be clipped, but barcode symbols remain subject to strict GS1 fit checks.
"""
from copy import deepcopy

import pytest
from PIL import ImageChops

import arm_label_printing as printing


def _settings():
    settings = printing.default_label_settings()
    for key in printing.TEXT_FIELDS:
        settings["layout"][key]["enabled"] = False
    settings["layout"]["barcode"]["enabled"] = False
    return settings


def _record():
    return {
        "id": "test", "kind": "out", "name": "Проверка",
        "weight_kg": "12.345", "party": "test",
        "production_day": "2026-12-14", "barcodeData": "",
    }


@pytest.mark.parametrize("align", ("left", "center", "right"))
def test_direction_overflows_right_but_prints_without_resizing(align):
    settings = _settings()
    title = settings["layout"]["title"]
    title.update(enabled=True, x_mm=52, y_mm=5, w_mm=35,
                 font_pt=11, max_lines=2, align=align)

    # Cropping an otherwise identical oversized-paper raster is the reference:
    # text glyphs are cut at the physical boundary, not resized or reflowed.
    small = printing.render_label(_record(), settings)
    larger = deepcopy(settings)
    larger["width_mm"] = 100
    wide = printing.render_label(_record(), larger)
    dots = round(settings["width_mm"] * settings["dpi"] / 25.4)
    reference = wide.crop((0, 0, dots, small.height))
    actual = small.crop((0, 0, dots, small.height))
    assert ImageChops.difference(actual.convert("L"), reference.convert("L")).getbbox() is None

    raw = printing.render_tspl(_record(), settings)
    assert raw.startswith(b"SIZE 57 mm,80 mm\r\n")
    assert b"BITMAP 0,0," in raw
    assert raw.endswith(b"PRINT 1,1\r\n")


def test_outside_text_does_not_block_label_or_preview():
    settings = _settings()
    settings["layout"]["title"].update(enabled=True, x_mm=80, y_mm=4, w_mm=35)
    settings["layout"]["fixed_texts"] = [
        {**printing.default_fixed_text(),
         "x_mm": 54, "w_mm": 32, "y_mm": 11, "text": "Этикетка"}
    ]
    image = printing.render_label(_record(), settings)
    assert image.size[1] == round(80 * 203 / 25.4)
    assert printing.render_preview_png(settings).startswith(b"\x89PNG\r\n\x1a\n")


def test_rotation_remains_unscaled_with_caption_clipping():
    settings = _settings()
    settings["layout"]["title"].update(enabled=True, x_mm=52, y_mm=5, w_mm=35)
    straight = printing.render_label(_record(), settings)
    turned = printing.render_label(_record(), {**settings, "page_rotation": 180})
    assert turned.size == straight.size
    assert turned.tobytes() != straight.tobytes()


def test_gs1_still_rejects_nonfitting_symbol():
    settings = printing.default_label_settings()
    settings["layout"]["title"].update(x_mm=50, w_mm=35)
    settings["layout"]["barcode"]["x_mm"] = 55
    sample = printing.render_preview_png
    with pytest.raises(printing.LabelPrintError, match="GS1-128"):
        sample(settings)
