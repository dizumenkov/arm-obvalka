from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from arm_marking import (
    DEFAULT_RULES, MarkingError, make_marking, normalize_gtin, validate_rules
)
from arm_journal import JournalStore, JournalConflict
from test_journal import Clock, Runtime, lookup


def finished_request(day="2026-12-08", weight="12.345", **changes):
    return dict(id=str(uuid4()), kind="out", stage="g", item="g1",
                name="Лопатка говяжья б/к", party="старый-номер",
                scale="s1", weight_kg=weight, places=None, parts=[], day=day) | changes


def test_gs1_batch_date_and_weighed_barcode_exact():
    result = make_marking("04601234567893", "2026-12-14", "12.345")
    assert result["party"] == "(01)04601234567893(11)261214"
    assert result["barcode"] == "(01)04601234567893(11)261214(3103)012345"
    assert result["barcode_data"] == "0104601234567893112612143103012345"
    assert len(result["barcode_data"]) == 4 + 14 + 6 + 6 + 4
    assert result["weight_grams"] == 12345


def test_gtin_zero_padding_real_gs1_mod10():
    assert normalize_gtin("04601234567893") == "04601234567893"
    assert normalize_gtin("4601234567893") == "04601234567893"
    assert normalize_gtin("02900000000018") == "02900000000018"


@pytest.mark.parametrize("bad",["", "000123", "04601234567890", "0460123456789x",
                                 "123456789012345", " 04601234567893 "])
def test_bad_gtin_never_emits_marking(bad):
    with pytest.raises(MarkingError,match="GTIN|контрольная"):
        make_marking(bad,"2026-12-14","12.345")


@pytest.mark.parametrize("weight,expected",[
    ("0.001", "000001"),("12.34","012340"),("0.0005","000001"),
    ("1.2345","001235"),("999.999","999999")
])
def test_weight_half_up_to_grams(weight,expected):
    assert make_marking("04601234567893","2026-12-14",weight)["barcode"].endswith(
        "(3103)"+expected)


@pytest.mark.parametrize("weight",["0","-1","0.0004","1000","999.9995","NaN","Infinity"])
def test_weight_cannot_overflow_six_digits(weight):
    with pytest.raises(MarkingError,match="вес|Вес|3103"):
        make_marking("04601234567893","2026-12-14",weight)


def test_date_is_shift_day_not_local_browser_date():
    with pytest.raises(MarkingError,match="дата"):
        make_marking("04601234567893","2026-02-30","1")
    assert make_marking("04601234567893","2026-01-01","1")["party"].endswith("(11)260101")


def test_rules_restrict_unsafe_templates():
    assert validate_rules(DEFAULT_RULES)==DEFAULT_RULES
    for bad in [{},dict(DEFAULT_RULES,barcode_template="{BATCH}(3102){WEIGHT6}"),
                dict(DEFAULT_RULES,batch_template="(01){GTIN}"),
                dict(DEFAULT_RULES,hacked=1)]:
        with pytest.raises(MarkingError):
            validate_rules(bad)


def test_new_finished_weighing_stored_with_barcode_and_uuid_replay(tmp_path):
    clock=Clock()
    store=JournalStore(tmp_path/"journal.db",clock=clock)
    payload=finished_request()
    result=store.create(payload,lookup("demo"),Runtime())
    assert result["record"]["party"] == "(01)02900000000018(11)261208"
    assert result["record"]["barcode"] == "(01)02900000000018(11)261208(3103)012345"
    assert result["record"]["barcode_data"] == "0102900000000018112612083103012345"
    from_sqlite=store.list_today()["records"][0]
    assert from_sqlite["party"]==result["record"]["party"]
    assert from_sqlite["barcode"]==result["record"]["barcode"]
    assert from_sqlite["barcode_data"]==result["record"]["barcode_data"]
    with store.outbox._transaction() as db:
        row=db.execute("SELECT barcode,barcode_data,party_snapshot FROM weighings WHERE id=?",
                       (payload["id"],)).fetchone()
        assert tuple(row) == (result["record"]["barcode"],
                              result["record"]["barcode_data"],result["record"]["party"])
    assert store.create(payload,lookup("demo"),Runtime())["replayed"]
    assert len(store.list_today()["records"])==1


def test_empty_gtin_blocks_finished_weighing_with_no_outbox(tmp_path):
    clock=Clock()
    store=JournalStore(tmp_path/"journal.db",clock=clock)
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET gtin='' WHERE id='g1'")
    with pytest.raises(JournalConflict,match="GTIN"):
        store.create(finished_request(),lookup("demo"),Runtime())
    assert store.list_today()["records"]==[]


def test_shift_day_governs_date_for_finished_batch(tmp_path):
    clock=Clock()
    clock.now=datetime(2026,12,14,2,tzinfo=timezone.utc)
    store=JournalStore(tmp_path/"journal.db",clock=clock,
                       production_timezone="Etc/UTC",
                       production_day_start="06:00:00")
    payload=finished_request(day="2026-12-13")
    result=store.create(payload,lookup("demo"),Runtime())
    assert result["record"]["party"].endswith("(11)261213")


def test_legacy_history_after_additive_marking_migration(tmp_path):
    clock=Clock()
    store=JournalStore(tmp_path/"journal.db",clock=clock)
    old=finished_request(weight="3.125")
    store.create(old,lookup("demo"),Runtime())
    with store.outbox._transaction() as db:
        db.execute("ALTER TABLE weighings DROP COLUMN barcode")
        db.execute("ALTER TABLE weighings DROP COLUMN barcode_data")
    restored=JournalStore(tmp_path/"journal.db",clock=clock)
    row=restored.list_today()["records"][0]
    assert row["id"]==old["id"]
    assert "barcode" not in row  # Missing historical barcode isn't fabricated.
    assert restored.create(old,lookup("demo"),Runtime())["replayed"]
