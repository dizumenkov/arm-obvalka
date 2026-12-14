"""Journal FullName must be stable for new weighings and compatible with older rows."""
from uuid import uuid4

from arm_journal import JournalStore
from arm_relational import raw_id
from test_journal import Clock, Runtime, lookup, request


def test_incoming_journal_uses_full_name_snapshot_and_no_outbox_changes(tmp_path):
    store = JournalStore(tmp_path / "journal.db", clock=Clock())
    item_id = raw_id("Полутуша говяжья")
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET full_name=? WHERE id=?",
                   ("Полутуша говяжья охлаждённая, полная", item_id))

    req = request()
    created = store.create(req, lookup(), Runtime())
    assert created["replayed"] is False
    assert "fullName" not in created["record"]  # Do not change 1C payload format.

    rows = store.list_today(cleanup_enabled=False)["records"]
    assert rows[0]["id"] == req["id"]
    assert rows[0]["name"] == "Полутуша говяжья"
    assert rows[0]["fullName"] == "Полутуша говяжья охлаждённая, полная"
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET full_name=? WHERE id=?",
                   ("Новое название 1С", item_id))
    # New weighings use a saved snapshot, not mutable 1C metadata.
    assert store.list_today(cleanup_enabled=False)["records"][0]["fullName"] == (
        "Полутуша говяжья охлаждённая, полная"
    )
    assert store.get_record(req["id"])["fullName"] == "Полутуша говяжья охлаждённая, полная"


def test_legacy_journal_without_snapshot_falls_back_to_full_name_then_name(tmp_path):
    store = JournalStore(tmp_path / "journal.db", clock=Clock())
    req = request(id=str(uuid4()))
    store.create(req, lookup(), Runtime())
    item_id = raw_id("Полутуша говяжья")
    with store.outbox._transaction() as db:
        db.execute("DELETE FROM arm_label_context_v1 WHERE weighing_id=?", (req["id"],))
        db.execute("UPDATE nomenclature SET full_name=? WHERE id=?",
                   ("FullName из текущего справочника", item_id))
    assert store.list_today(cleanup_enabled=False)["records"][0]["fullName"] == (
        "FullName из текущего справочника"
    )
    with store.outbox._transaction() as db:
        db.execute("UPDATE nomenclature SET full_name='' WHERE id=?", (item_id,))
    assert store.list_today(cleanup_enabled=False)["records"][0]["fullName"] == (
        "Полутуша говяжья"
    )
