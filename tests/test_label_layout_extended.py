"""Label field selection, formatting, fixed texts and immutable print metadata."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PIL import ImageChops

import arm_label_printing as printing
from arm_journal import JournalStore
from arm_settings import SettingsError, defaults, validate_settings
from test_journal import Clock, Runtime, lookup


def record(**override):
    return dict(id=str(uuid4()), kind="out", stage="g", name="Короткое",
                fullName="Полное наименование", stageName="Обвалка говядины",
                weight_kg="12.3456", party="(01)04601234567894(11)261214",
                production_day="2026-12-14",
                barcodeData="0104601234567894112612143103012345") | override


def test_selection_and_mass_units_and_date_template():
    r = record()
    assert printing._text_for_field(r, "title", {"source": "static"}) == "ГОТОВАЯ ПРОДУКЦИЯ"
    assert printing._text_for_field(r, "title", {"source": "stage_name"}) == "Обвалка говядины"
    assert printing._text_for_field(r, "product", {"source": "name"}) == "Короткое"
    assert printing._text_for_field(r, "product", {"source": "full_name"}) == "Полное наименование"
    assert printing._text_for_field(r, "product", {"source": "full_name"} | {}) == "Полное наименование"
    assert printing._text_for_field({**r, "fullName": ""}, "product",
                                    {"source": "full_name"}) == "Короткое"
    assert printing._text_for_field(r, "weight", {"unit": "kg", "decimals": 0}) == "12 кг"
    assert printing._text_for_field(r, "weight", {"unit": "kg", "decimals": 2}) == "12,35 кг"
    assert printing._text_for_field(r, "weight", {"unit": "g", "decimals": 0}) == "12346 г"
    assert printing._text_for_field(r, "weight", {"unit": "g", "decimals": 2}) == "12345,60 г"
    assert printing._text_for_field(r, "batch") == r["party"]
    assert printing._text_for_field(r, "date", {"format": "%d.%m.%Y"}) == "14.12.2026"
    assert printing._text_for_field(r, "date", {"format": "%d/%m/%y"}) == "14/12/26"
    assert printing._text_for_field(r, "date", {"format": "%Y-%m-%d"}) == "2026-12-14"
    assert printing._text_for_field(r, "date", {"format": "%% %d"}) == "% 14"


def test_validate_legacy_layout_and_new_fields():
    previous = defaults()
    previous["label_printing"]["layout"] = {
        "title": {"enabled": True,"x_mm": 2,"y_mm": 3,"w_mm": 36,"font_pt": 11,"max_lines": 2},
        "product": {"enabled": True,"x_mm": 2,"y_mm": 15,"w_mm": 36,"font_pt": 10,"max_lines": 3},
        "weight": {"enabled": True,"x_mm": 2,"y_mm": 31,"w_mm": 36,"font_pt": 18,"max_lines": 1},
        "batch": {"enabled": True,"x_mm": 2,"y_mm": 44,"w_mm": 36,"font_pt": 7,"max_lines": 3},
        "date": {"enabled": True,"x_mm": 2,"y_mm": 62,"w_mm": 36,"font_pt": 8,"max_lines": 2},
        "barcode": {"enabled": True,"x_mm": 40,"y_mm": 7,"height_mm": 14,"rotation": 90},
    }
    previous["label_printing"].pop("page_rotation")
    valid=validate_settings(previous)["label_printing"]
    assert valid["layout"]["title"]["source"] == "static"
    assert valid["layout"]["product"]["source"] == "name"
    assert valid["layout"]["weight"]["unit"] == "kg"
    assert valid["layout"]["weight"]["decimals"] == 3
    assert valid["layout"]["date"]["format"] == "%Y-%m-%d"
    assert valid["layout"]["barcode"]["align"] == "left"
    assert valid["layout"]["fixed_texts"] == []
    assert valid["page_rotation"] == 0
    custom=defaults()
    custom["label_printing"]["layout"]["title"].update(source="stage_name",align="center",bold=True)
    custom["label_printing"]["layout"]["product"].update(source="full_name",align="right")
    custom["label_printing"]["layout"]["weight"].update(unit="g",decimals=0)
    custom["label_printing"]["layout"]["date"]["format"] = "%d.%m.%Y"
    custom["label_printing"]["layout"]["fixed_texts"] = [
        {**printing.default_fixed_text(), "text": "Хранить при +2°C", "bold": True},
        {**printing.default_fixed_text(), "text": "Только ГП", "align": "right"},
    ]
    custom["label_printing"]["page_rotation"] = 270
    assert validate_settings(custom)["label_printing"] == custom["label_printing"]


@pytest.mark.parametrize("kind,value", [
    ("title_source", "unknown"), ("product_source", "some_name"),
    ("weight_unit", "ton"), ("weight_decimals", -1),
    ("weight_decimals", 7), ("weight_decimals", True),
    ("date_format", "%Q"), ("date_format", "%d %"),
    ("date_format", "без даты"), ("date_format", "%d\n%m"),
    ("date_format", "%" + "d" * 100),
    ("align", "justify"), ("bold", 1),
    ("rotation", 45), ("rotation", True),
    ("fixed_type", {}), ("fixed_control", "\n"),
])
def test_bad_layout_rejected(kind, value):
    data = defaults()
    label = data["label_printing"]
    fields = label["layout"]
    if kind == "title_source":
        fields["title"]["source"] = value
    elif kind == "product_source":
        fields["product"]["source"] = value
    elif kind == "weight_unit":
        fields["weight"]["unit"] = value
    elif kind == "weight_decimals":
        fields["weight"]["decimals"] = value
    elif kind == "date_format":
        fields["date"]["format"] = value
    elif kind == "align":
        fields["batch"]["align"] = value
    elif kind == "bold":
        fields["product"]["bold"] = value
    elif kind == "rotation":
        label["page_rotation"] = value
    elif kind == "fixed_type":
        fields["fixed_texts"] = value
    elif kind == "fixed_control":
        fields["fixed_texts"] = [{**printing.default_fixed_text(), "text": value}]
    with pytest.raises(SettingsError):
        validate_settings(data)


def test_multiple_fixed_texts_alignment_bold_and_rotation(monkeypatch):
    cfg = printing.default_label_settings()
    layout = cfg["layout"]
    for key in printing.TEXT_FIELDS:
        layout[key]["enabled"] = False
    layout["barcode"]["enabled"] = False
    layout["fixed_texts"] = [
        {**printing.default_fixed_text(), "text": "Проверено", "y_mm": 2},
        {**printing.default_fixed_text(), "text": "Тест", "y_mm": 10, "align": "right", "bold": True},
    ]
    used_bold=[]
    font=printing._font
    def spy(dots,bold=False):
        used_bold.append(bold)
        return font(dots,bold=bold)
    monkeypatch.setattr(printing, "_font", spy)
    first=printing.render_label(record(),cfg)
    assert used_bold == [False, True]
    assert ImageChops.invert(first.convert("L")).getbbox() is not None
    cfg_center=deepcopy(cfg)
    cfg_center["layout"]["fixed_texts"][0]["align"]="center"
    assert printing.render_label(record(),cfg_center).tobytes() != first.tobytes()
    for angle in (90, 180, 270):
        rotated=printing.render_label(record(),{**cfg, "page_rotation": angle})
        expected=first.rotate(angle,expand=True)
        assert rotated.size == expected.size
        assert rotated.tobytes() == expected.tobytes()
    png=printing.render_preview_png({**cfg, "page_rotation": 180})
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    tspl=printing.render_tspl(record(),{**cfg, "page_rotation": 270})
    assert tspl.startswith(b"SIZE 80 mm,57 mm\r\n")
    assert tspl.endswith(b"PRINT 1,1\r\n")


def test_print_sources_snapshotted_without_changing_one_c_outbox(tmp_path):
    store=JournalStore(tmp_path/"journal.db",clock=Clock())
    with store.outbox._transaction() as db:
        name=db.execute("SELECT name FROM nomenclature WHERE id='g1'").fetchone()[0]
        db.execute("UPDATE nomenclature SET full_name=? WHERE id='g1'",
                   ("Говядина бескостная — полная маркировка",))
        db.execute("UPDATE production_stages SET name=? WHERE id='g'",
                   ("Этап обвалки ГП",))
    req={"id":str(uuid4()), "kind":"out", "stage":"g", "item":"g1",
         "name":name, "party":"старое значение", "locations":[], "scale":"s1",
         "weight_kg":"12.345", "places":None, "parts":[], "day":"2026-12-08"}
    created=store.create(req,lookup("demo"),Runtime())
    assert not created["replayed"]
    assert "fullName" not in created["record"]
    assert "stageName" not in created["record"]
    saved=store.get_record(req["id"])
    assert saved["fullName"] == "Говядина бескостная — полная маркировка"
    assert saved["stageName"] == "Этап обвалки ГП"
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET full_name='Новое название' WHERE id='g1'")
        db.execute("UPDATE production_stages SET name='Новый этап' WHERE id='g'")
    again=store.get_record(req["id"])
    assert again["fullName"] == saved["fullName"]
    assert again["stageName"] == saved["stageName"]
    assert again["name"] == name


def test_page_rotation_keeps_barcode_data_unchanged():
    cfg=printing.default_label_settings()
    r=record(name="Говядина бескостная",fullName="Говядина бескостная")
    before=printing.render_tspl(r,cfg)
    after=printing.render_tspl(r,{**cfg,"page_rotation":180})
    assert before != after
    assert before.count(b"BITMAP")==after.count(b"BITMAP")==1
    assert r["barcodeData"]=="0104601234567894112612143103012345"
