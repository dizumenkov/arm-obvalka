"""GS1 production batch names and variable weight barcode values.

(01) GTIN is 14 digits, (11) production date is YYMMDD and (3103) is a
six-digit integer with an implicit decimal point three places from the right.
Parentheses appear in human-readable text ONLY, not in encoded GS1 data.
"""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

BATCH_TEMPLATE = "(01){GTIN}(11){YYMMDD}"
BARCODE_TEMPLATE = "(01){GTIN}(11){YYMMDD}(3103){WEIGHT6}"


class MarkingError(ValueError):
    pass


def default_rules():
    return {"batch_template": BATCH_TEMPLATE, "barcode_template": BARCODE_TEMPLATE}


def validate_rules(value):
    if not isinstance(value, dict) or set(value) != {"batch_template", "barcode_template"}:
        raise MarkingError("Правила маркировки ГП: ожидаются два шаблона.")
    if value["batch_template"] != BATCH_TEMPLATE:
        raise MarkingError("Номер партии: используйте (01){GTIN}(11){YYMMDD}.")
    if value["barcode_template"] != BARCODE_TEMPLATE:
        raise MarkingError("ШК взвешенной продукции: используйте (01){GTIN}(11){YYMMDD}(3103){WEIGHT6}.")
    return dict(value)


def make_marking(gtin, production_day, weight_kg, rules=None):
    """Return a durable human-readable pair and its scanner-ready digit data.

    GTIN must be provided by GetStages for a real product. A missing GTIN
    means marking cannot be made, not that a made-up GTIN should be printed.
    """
    rules = validate_rules(rules if rules is not None else default_rules())
    if not isinstance(gtin, str) or not re.fullmatch(r"[0-9]{14}", gtin):
        raise MarkingError("GTIN готовой продукции должен содержать 14 цифр.")
    try:
        manufacture_day = date.fromisoformat(production_day)
    except (TypeError, ValueError) as exc:
        raise MarkingError("Некорректная дата производства.") from exc
    try:
        weight = Decimal(str(weight_kg))
        grams = int((weight * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise MarkingError("Некорректный вес для ШК.") from exc
    if not 1 <= grams <= 999999:
        raise MarkingError("ШК (3103): вес должен быть от 0,001 до 999,999 кг.")
    yymmdd = manufacture_day.strftime("%y%m%d")
    values = {"GTIN":gtin,"YYMMDD":yymmdd,"WEIGHT6":f"{grams:06d}"}
    batch_number = rules["batch_template"].format(**values)
    barcode = rules["barcode_template"].format(**values)
    return {
        "batchNumber": batch_number,
        "barcode": barcode,
        "barcodeData": "01" + gtin + "11" + yymmdd + "3103" + values["WEIGHT6"],
        "gtin": gtin,
        "weightGrams": grams,
    }
