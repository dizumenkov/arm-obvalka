"""TSC label settings, safe RAW print submission and durable reprint contract."""
from uuid import uuid4

import pytest

import arm_label_printing as printing
from app import create_app
from arm_settings import SettingsError, defaults, validate_settings


HEADERS = {"X-ARM-Settings": "1"}


def test_label_settings_defaults_migrate_and_validate():
    original = defaults()
    assert original["label_printing"]["auto_print"] is False
    original.pop("label_printing")
    restored = validate_settings(original)
    assert restored["label_printing"]["width_mm"] == 80
    assert restored["label_printing"]["dpi"] == 203
    for field, invalid in (("auto_print", 1), ("width_mm", 4), ("dpi", "203"),
                           ("printer", "TSC\nnewline")):
        changed = defaults()
        changed["label_printing"][field] = invalid
        with pytest.raises(SettingsError):
            validate_settings(changed)


def test_tspl_contains_raster_text_and_real_gs1_fnc1():
    record = dict(id=str(uuid4()), kind="out", name="Говядина бескостная",
                  weight_kg="12.345", party="(01)04601234567894(11)261214",
                  production_day="2026-12-14", time="12:30:00",
                  barcodeData="0104601234567894112612143103012345")
    data = printing.render_tspl(record, printing.default_label_settings())
    assert data.startswith(b"SIZE 80 mm,50 mm\r\n")
    assert b"BITMAP 0,0," in data
    assert b'BARCODE ' in data
    assert b'!105!1020104601234567894112612143103012345' in data
    assert data.endswith(b"PRINT 1,1\r\n")
    record["barcodeData"] = "malformed"
    with pytest.raises(printing.LabelPrintError, match="GS1"):
        printing.render_tspl(record, printing.default_label_settings())


def test_manual_and_auto_print_keep_one_weighing(monkeypatch, tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    sent = []
    monkeypatch.setattr(printing, "list_printers", lambda: ["TSC TE210"])
    monkeypatch.setattr("arm_settings.list_printers", lambda: ["TSC TE210"])
    monkeypatch.setattr(printing, "submit_raw", lambda printer, data: sent.append((printer, data)))
    with app.test_client() as client:
        settings = client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["label_printing"]["printer"] = "TSC TE210"
        settings["label_printing"]["auto_print"] = True
        assert client.put("/api/settings", json=settings, headers=HEADERS).status_code == 200
        assert client.get("/api/settings/label-printers").json == {"printers": ["TSC TE210"]}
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
        assert len(sent) == 1
        replay = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert replay.status_code == 200 and replay.json["replayed"]
        assert len(sent) == 1  # UUID replay is not a second automatic print
        manual = client.post("/api/weighings/" + record_id + "/print",
                             json={}, headers=HEADERS)
        assert manual.status_code == 200
        assert len(sent) == 2
        assert len(client.get("/api/weighings").json["records"]) == 1
        assert client.post("/api/weighings/" + str(uuid4()) + "/print",
                           json={}, headers=HEADERS).status_code == 404
        assert client.post("/api/weighings/" + record_id + "/print",
                           json={"printer": "attacker"}, headers=HEADERS).status_code == 400
        assert client.delete("/api/weighings/" + record_id,
                             json={}, headers=HEADERS).status_code == 200
        assert client.post("/api/weighings/" + record_id + "/print",
                           json={}, headers=HEADERS).status_code == 404


def test_printer_failures_do_not_rollback_weighings(monkeypatch, tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    monkeypatch.setattr(printing, "list_printers", lambda: [])
    with app.test_client() as client:
        config = client.get("/api/settings").json
        config["one_c"].pop("password_set")
        config["label_printing"].update(printer="TSC missing", auto_print=True)
        assert client.put("/api/settings", json=config, headers=HEADERS).status_code == 200
        journal = client.get("/api/weighings").json
        stage = journal["catalog"]["stages"][0]["id"]
        prod = journal["catalog"]["products"][stage][0]
        uid = str(uuid4())
        payload = dict(id=uid, kind="out", stage=stage, item=prod["id"],
                       name=prod["name"], party="fallback", scale="s2", weight_kg="2.500",
                       places=None, parts=[], day=journal["day"])
        saved = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert saved.status_code == 201
        assert saved.json["printing"]["queued"] is False
        assert saved.json["printing"]["error"]
        assert client.get("/api/weighings").json["records"][0]["id"] == uid
        reprint = client.post(f"/api/weighings/{uid}/print", json={}, headers=HEADERS)
        assert reprint.status_code == 400
