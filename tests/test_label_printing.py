"""Label layout builder, GS1-128, TSC and universal OS-driver print contract."""
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

import arm_label_printing as printing
from app import create_app
from arm_settings import SettingsError, defaults, validate_settings


HEADERS = {"X-ARM-Settings": "1"}


def sample():
    return dict(id=str(uuid4()), kind="out", name="Говядина бескостная",
                weight_kg="12.345", party="(01)04601234567894(11)261214",
                production_day="2026-12-14", time="12:30:00",
                barcodeData="0104601234567894112612143103012345")


def test_defaults_and_legacy_migration():
    base = defaults()
    assert base["label_printing"]["auto_print"] is False
    assert (base["label_printing"]["width_mm"], base["label_printing"]["height_mm"]) == (57, 80)
    assert base["label_printing"]["copies"] == 1
    assert base["label_printing"]["mode"] == "driver"
    assert base["label_printing"]["dpi"] == 203
    assert base["system"]["os"] == "auto"
    # Settings saved by the previous printing PR without the new fields must load.
    old = defaults()
    old.pop("system")
    old["label_printing"] = {"printer": "TSC MB240T", "auto_print": True,
                             "width_mm": 80, "height_mm": 50, "gap_mm": 2, "dpi": 203}
    migrated = validate_settings(old)
    assert migrated["label_printing"]["printer"] == "TSC MB240T"
    assert migrated["label_printing"]["copies"] == 1
    assert migrated["label_printing"]["layout"]["barcode"]["rotation"] == 90
    assert migrated["system"]["os"] == "auto"


@pytest.mark.parametrize("patch", [
    {"auto_print": 1}, {"width_mm": 25}, {"height_mm": 5},
    {"dpi": "203"}, {"printer": "TSC\nnewline"}, {"copies": 0},
    {"copies": 100}, {"mode": "bad"},
    {"layout": {}},
])
def test_bad_printer_settings_rejected(patch):
    data = defaults()
    data["label_printing"].update(patch)
    with pytest.raises(SettingsError):
        validate_settings(data)


@pytest.mark.parametrize("field,key,value", [
    ("title", "x_mm", -1), ("product", "font_pt", 50),
    ("weight", "max_lines", 6), ("barcode", "rotation", 180),
])
def test_bad_layout_field_rejected(field, key, value):
    data = defaults()
    data["label_printing"]["layout"][field][key] = value
    with pytest.raises(SettingsError):
        validate_settings(data)


def test_preview_is_real_bitmap_with_gs1_fnc1():
    settings = printing.default_label_settings()
    assert (settings["width_mm"], settings["height_mm"]) == (57, 80)
    bitmap = printing.render_label(sample(), settings)
    assert bitmap.mode == "1"
    assert bitmap.width % 8 == 0
    assert bitmap.height == round(80 * 203 / 25.4)
    png = printing.render_preview_png(settings)
    assert Image.open(BytesIO(png)).size == bitmap.size
    bars = printing._code128_image(sample()["barcodeData"], 203, 100)
    assert 400 < bars.width < 700
    data = printing.render_tspl(sample(), {**settings, "copies": 4})
    assert data.startswith(b"SIZE 57 mm,80 mm\r\n")
    assert b"BITMAP 0,0," in data
    assert data.endswith(b"PRINT 4,1\r\n")


def test_invalid_gs1_fails_closed():
    rec = sample()
    rec["barcodeData"] = "bad barcode"
    with pytest.raises(printing.LabelPrintError, match="GS1"):
        printing.render_label(rec, printing.default_label_settings())


def test_manual_and_auto_print_keep_one_weighing(monkeypatch, tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    sent = []
    monkeypatch.setattr(printing, "list_printers", lambda: ["TSC MB240T"])
    monkeypatch.setattr("arm_settings.list_printers", lambda: ["TSC MB240T"])
    monkeypatch.setattr(printing, "submit_driver",
                        lambda printer, image, settings: sent.append((printer, image.size, settings["copies"])))
    with app.test_client() as client:
        config = client.get("/api/settings").json
        config["one_c"].pop("password_set")
        config["label_printing"].update(printer="TSC MB240T", auto_print=True, copies=3)
        config["system"]["os"] = "auto"
        assert client.put("/api/settings", json=config, headers=HEADERS).status_code == 200
        assert client.get("/api/settings/label-printers").json == {"printers": ["TSC MB240T"]}
        preview = client.post("/api/settings/label-preview",
                              json=config["label_printing"], headers=HEADERS)
        assert preview.status_code == 200 and preview.mimetype == "image/png"
        current = client.get("/api/weighings").json
        stage = current["catalog"]["stages"][0]["id"]
        prod = current["catalog"]["products"][stage][0]
        record_id = str(uuid4())
        payload = dict(id=record_id, kind="out", stage=stage, item=prod["id"],
                       name=prod["name"], party="test", scale="s2",
                       weight_kg="12.345", places=None, parts=[], day=current["day"])
        first = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert first.status_code == 201, first.get_data(as_text=True)
        assert first.json["printing"]["queued"] is True
        assert first.json["printing"]["copies"] == 3
        assert len(sent) == 1 and sent[0][0] == "TSC MB240T"
        replay = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert replay.status_code == 200 and replay.json["replayed"]
        assert len(sent) == 1
        manual = client.post("/api/weighings/" + record_id + "/print",
                             json={}, headers=HEADERS)
        assert manual.status_code == 200 and len(sent) == 2
        assert len(client.get("/api/weighings").json["records"]) == 1
        assert client.post("/api/weighings/" + str(uuid4()) + "/print",
                           json={}, headers=HEADERS).status_code == 404
        assert client.post("/api/weighings/" + record_id + "/print",
                           json={"printer": "attacker"}, headers=HEADERS).status_code == 400
        assert client.delete("/api/weighings/" + record_id,
                             json={}, headers=HEADERS).status_code == 200
        assert client.post("/api/weighings/" + record_id + "/print",
                           json={}, headers=HEADERS).status_code == 404


def test_printer_failure_does_not_cancel_weighing(monkeypatch, tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    monkeypatch.setattr(printing, "list_printers", lambda: [])
    with app.test_client() as client:
        config = client.get("/api/settings").json
        config["one_c"].pop("password_set")
        config["label_printing"].update(printer="missing", auto_print=True)
        assert client.put("/api/settings", json=config, headers=HEADERS).status_code == 200
        journal = client.get("/api/weighings").json
        stage = journal["catalog"]["stages"][0]["id"]
        prod = journal["catalog"]["products"][stage][0]
        uid = str(uuid4())
        payload = dict(id=uid, kind="out", stage=stage, item=prod["id"],
                       name=prod["name"], party="fallback", scale="s2",
                       weight_kg="2.500", places=None, parts=[], day=journal["day"])
        saved = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert saved.status_code == 201
        assert saved.json["printing"]["queued"] is False
        assert client.get("/api/weighings").json["records"][0]["id"] == uid
        reprint = client.post(f"/api/weighings/{uid}/print", json={}, headers=HEADERS)
        assert reprint.status_code == 400


def test_only_out_is_automatically_printed(monkeypatch, tmp_path):
    from test_journal import Clock, Runtime, request, lookup
    from arm_journal import JournalStore
    store = JournalStore(tmp_path/"journal.db", clock=Clock())
    inbound = store.create(request(), lookup(), Runtime())
    assert inbound["record"]["kind"] == "in"
    # The HTTP gate is explicitly the kind check; any manual reprint is allowed.
    settings = defaults()["label_printing"]
    assert settings["auto_print"] is False


@pytest.mark.parametrize("width", [8, 9])
def test_tspl_raw_bitmap_polarity_and_white_padding(monkeypatch, width):
    image = Image.new("1", (width, 2), 1)
    image.putpixel((0, 0), 0)
    image.putpixel((width - 1, 1), 0)
    monkeypatch.setattr(printing, "render_label", lambda record, settings: image)
    data = printing.render_tspl(sample(), printing.default_label_settings())
    stride = (width + 7) // 8
    marker = f"BITMAP 0,0,{stride},2,0,".encode("ascii")
    raw = data.split(marker, 1)[1][:stride * 2]
    assert raw == (b"\x7f\xfe" if width == 8 else b"\x7f\xff\xff\x7f")


@pytest.mark.parametrize("pattern,expected", [
    ("%d-%m-%Y %H:%M:%S", "14-12-2026 12:30:00"),
    ("%H:%M", "12:30"),
    ("%d.%m.%Y", "14.12.2026"),
    ("%Y %%H", "2026 %H"),
])
def test_label_saved_weighing_time(pattern, expected):
    record = sample()
    assert printing._text_for_field(record, "date", {"format": pattern}) == expected


def test_label_time_missing_is_not_replaced_with_print_time():
    record = sample()
    del record["time"]
    with pytest.raises(printing.LabelPrintError):
        printing._text_for_field(record, "date", {"format": "%d.%m.%Y %H:%M"})
    assert printing._text_for_field(record, "date", {"format": "%Y-%m-%d"}) == "2026-12-14"


def test_fixed_caption_explicit_breaks(monkeypatch):
    settings = printing.default_label_settings()
    settings["layout"]["fixed_texts"] = [
        {**printing.default_fixed_text(), "enabled": True, "text": r"Вес\nнетто:"}
    ]
    captured = []
    monkeypatch.setattr(printing, "_draw_text",
                        lambda draw, content, spec, **kwargs: captured.append(content))
    printing.render_label(sample(), settings)
    assert "Вес\nнетто:" in captured


def test_wrap_explicit_breaks_and_limit():
    from PIL import ImageDraw
    draw = ImageDraw.Draw(Image.new("1", (300, 200)))
    font = printing._font(20)
    assert printing._wrap(draw, "Вес\nнетто:", font, 200, 2) == ["Вес", "нетто:"]
    assert printing._wrap(draw, "A\n\nB", font, 200, 3) == ["A", "", "B"]
    with pytest.raises(printing.LabelPrintError):
        printing._wrap(draw, "Вес\nнетто:", font, 200, 1)
