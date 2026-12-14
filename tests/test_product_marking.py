"""GS1 production lot / variable-weight labels and durable journal integration."""
from datetime import datetime, timezone
import sqlite3

import pytest

from arm_journal import JournalStore
from arm_product_marking import make_marking, MarkingError, default_rules
from arm_settings import SettingsError, SettingsStore, defaults, validate_settings
from test_journal import Clock, lookup, request, Runtime


def test_ai_01_11_3103_generation_and_gram_precision():
    value=make_marking("04601234567894","2026-12-14","12.345")
    assert value["batchNumber"]=="(01)04601234567894(11)261214"
    assert value["barcode"]=="(01)04601234567894(11)261214(3103)012345"
    assert value["barcodeData"]=="0104601234567894112612143103012345"
    assert value["weightGrams"]==12345
    assert make_marking("04601234567894","2026-12-14","0.001")["barcode"].endswith("(3103)000001")
    assert make_marking("04601234567894","2026-12-14","999.999")["barcode"].endswith("(3103)999999")
    assert make_marking("04601234567894","2026-12-14","1.2345")["barcode"].endswith("(3103)001235")


@pytest.mark.parametrize("gtin,day,weight",[
    ("","2026-12-14","1"),("4601234567894","2026-12-14","1"),
    ("x4601234567894","2026-12-14","1"),("04601234567894","bad","1"),
    ("04601234567894","2026-12-14","0"),("04601234567894","2026-12-14","1000"),
])
def test_invalid_marking_cannot_emit_barcode(gtin,day,weight):
    with pytest.raises(MarkingError):
        make_marking(gtin,day,weight)


def test_settings_rules_persist_and_migrate_without_damaging_one_c(tmp_path):
    store=SettingsStore(tmp_path)
    source=defaults()
    assert source["product_marking"]==default_rules()
    source["one_c"]["username"]="operator"
    source.pop("product_marking")
    saved=store.save(source)
    assert saved["product_marking"]==default_rules()
    assert store.load()["one_c"]["username"]=="operator"
    changed=store.load()
    changed["product_marking"]["batch_template"]="(10){GTIN}(11){YYMMDD}"
    with pytest.raises(SettingsError,match="Номер партии"):
        store.save(changed)
    assert store.load()["product_marking"]==default_rules()
    changed=store.load()
    changed["product_marking"]["barcode_template"]="(01){GTIN}(11){YYMMDD}(3102){WEIGHT6}"
    with pytest.raises(SettingsError,match="ШК"):
        validate_settings(changed)


def test_output_weighing_saves_gs1_marking_and_replays_unchanged(tmp_path):
    clock=Clock()
    store=JournalStore(tmp_path/"journal.db",clock=clock)
    gtin="04601234567894"
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET gtin=? WHERE id='g1'",(gtin,))
    raw=request(kind="out",item="g1",name="Лопатка говяжья б/к",
        party="old-browser-supplied-party",places=None,parts=[],locations=[],
        weight_kg="12.345")
    result=store.create(raw,lookup("demo"),Runtime(),marking_rules=default_rules())
    assert result["record"]["party"]=="(01)04601234567894(11)261208"
    assert result["record"]["barcode"]=="(01)04601234567894(11)261208(3103)012345"
    assert result["record"]["barcodeData"]=="0104601234567894112612083103012345"
    with store.outbox._transaction() as db:
        values=db.execute("SELECT gtin,batch_number,barcode,barcode_data FROM arm_product_marking_v1 WHERE weighing_id=?",
            (raw["id"],)).fetchone()
        assert tuple(values)==(gtin,result["record"]["party"],
            result["record"]["barcode"],result["record"]["barcodeData"])
        db.execute("UPDATE nomenclature SET gtin='00000000000000' WHERE id='g1'")
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]
    new_store=JournalStore(tmp_path/"journal.db",clock=clock)
    records=new_store.list_today()["records"]
    assert records[0]["party"]==result["record"]["party"]
    assert records[0]["barcode"]==result["record"]["barcode"]
    assert records[0]["barcodeData"]==result["record"]["barcodeData"]
    assert new_store.create(raw,lookup("demo"),Runtime())["record"]==result["record"]


def test_gtin_missing_does_not_invent_invalid_gs1_code(tmp_path):
    store=JournalStore(tmp_path/"journal.db",clock=Clock())
    raw=request(kind="out",item="g1",name="Лопатка говяжья б/к",
        party="old-browser-supplied-party",places=None,parts=[],locations=[],weight_kg="1.25")
    record=store.create(raw,lookup("demo"),Runtime())["record"]
    assert record["party"]=="old-browser-supplied-party"
    assert "barcode" not in record
    assert "barcode" not in store.list_today()["records"][0]
