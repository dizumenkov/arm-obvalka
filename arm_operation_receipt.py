"""Receipt processing for an explicitly bound operation; no background sender."""
import logging
import json
from arm_materials import _uid, _weight, MaterialsSyncError
from arm_outbox import QueueConflict, utc_now
from arm_stock_guard import ensure_stock_guard, stock_generation, stock_dirty, record_stock_receipt

log = logging.getLogger(__name__)


def next_request(response=None, *, changed=False, sent=True):
    """Choose next request; caller must persist a new UID for changed content."""
    if changed or not sent:
        return "ApplyOperation"
    if response is not None and response.kind == "json":
        if response.result not in ("OK", "WAIT"):
            return "ApplyOperation"
        if response.result == "OK" and isinstance(response.body.get("Data"), dict):
            if response.body["Data"].get("OperationStatus") == "not_found":
                return "ApplyOperation"
    return "GetOperationStatus"


def accept_receipt(outbox, response, original, attempt_token, refresh_materials, *, database_timezone=None, expected_generation=None, trust_batch=True):
    """Settle a verified receipt and optional stock in one transaction.

    refresh_materials is a caller-supplied GetMaterials refresh callback.
    Never bind or transmit a local-only operation here.
    """
    reason = response.receipt_error(original, database_timezone=database_timezone)
    if reason is not None:
        log.debug("1C receipt not accepted: operation=%s action=%s reason=%s",
                    original["OperationUID"], original["Action"], reason)
        return False
    data = response.body["Data"]
    warning = False
    refresh = False
    with outbox._transaction() as db:
        row = db.execute("""SELECT * FROM arm_outbox_v1
            WHERE operation_id=? AND entity_id=? AND action=?
            AND state='uncertain' AND attempt_token=?""",
            (original["OperationUID"], original["EntityUID"], original["Action"],
             attempt_token)).fetchone()
        if row is None:
            raise QueueConflict("unknown or superseded attempt")
        if row["destination"] != original["DatabaseUID"]:
            binding = db.execute("SELECT wire FROM arm_export_v1 WHERE operation_id=?",
                                 (row["operation_id"],)).fetchone()
            if row["destination"] != "local:unbound" or not binding or json.loads(binding["wire"]) != original:
                raise QueueConflict("operation binding mismatch")
        weighing = db.execute("SELECT kind,batch_id FROM weighings WHERE id=?",
                              (row["entity_id"],)).fetchone()
        if weighing is None:
            raise QueueConflict("missing original weighing")
        if weighing["kind"] == "in":
            ensure_stock_guard(db)
            refresh = True
            verified = False
            can_trust = (trust_batch and not stock_dirty(db, weighing['batch_id']) and
                         (expected_generation is None or expected_generation == stock_generation(db)))
            if "Batch" in data and can_trust:
                try:
                    batch = data["Batch"]
                    if not isinstance(batch, dict) or set(batch) != {"UID", "Weight"}:
                        raise ValueError("invalid Batch")
                    uid, weight = _uid(batch["UID"]), _weight(batch["Weight"])
                    if uid != weighing["batch_id"] or weight < 0:
                        raise ValueError("invalid batch identity or weight")
                    updated = db.execute("""UPDATE arm_batch_stock_v1
                        SET weight_nkg=?, fetched_at=? WHERE batch_id=?""",
                        (weight, utc_now(), uid))
                    if updated.rowcount != 1:
                        raise ValueError("unknown stock")
                    refresh = False
                    verified = True
                except (MaterialsSyncError, ValueError, OverflowError):
                    warning = True
            record_stock_receipt(db, weighing['batch_id'], verified)
        elif "Batch" in data:
            warning = True
            refresh = True
        db.execute("""UPDATE arm_outbox_v1 SET state='synced', synced_at=?,
            attempt_token=NULL, error_code=NULL WHERE seq=?""", (utc_now(), row["seq"]))
    if warning:
        log.warning("Invalid Batch in accepted operation receipt; refreshing materials")
    if refresh:
        refresh_materials()
    return True
