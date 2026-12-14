"""Finished product identification by GS1 AI(01), AI(11), AI(3103).

The human-readable text includes parentheses. Encoded data for GS1-128
omits parentheses; a barcode printer must emit initial FNC1 separately.
Production day comes from the same authoritative 1C/ARM shift clock as
all journal operations, never the workstation browser clock.
"""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re


BATCH_TEMPLATE = "(01){GTIN}(11){YYMMDD}"
BARCODE_TEMPLATE = "{BATCH}(3103){WEIGHT6}"
DEFAULT_RULES = {"batch_template": BATCH_TEMPLATE,
                 "barcode_template": BARCODE_TEMPLATE}


class MarkingError(ValueError):
    """Invalid marking reference, mass, day or unsupported template."""


def validate_rules(value):
    """Only the agreed GS1 layout is supported; don't allow arbitrary AI text."""
    if not isinstance(value, dict) or set(value) != set(DEFAULT_RULES):
        raise MarkingError("Правила маркировки: неверный набор параметров.")
    if value["batch_template"] != BATCH_TEMPLATE:
        raise MarkingError("Номер партии: поддерживается (01){GTIN}(11){YYMMDD}.")
    if value["barcode_template"] != BARCODE_TEMPLATE:
        raise MarkingError("ШК взвешенной продукции: поддерживается {BATCH}(3103){WEIGHT6}.")
    return dict(DEFAULT_RULES)


def normalize_gtin(value):
    """GTIN-8/12/13/14 are left zero padded to required 14 AI(01) digits."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}|[0-9]{12,14}", value):
        raise MarkingError("Для готовой продукции задайте GTIN (8, 12, 13 или 14 цифр) в 1С.")
    result = value.zfill(14)
    digits = result[:-1]
    checksum = sum(int(ch) * (3 if i % 2 == 0 else 1)
                   for i, ch in enumerate(reversed(digits)))
    if (10 - checksum % 10) % 10 != int(result[-1]):
        raise MarkingError("Некорректная контрольная цифра GTIN продукции в 1С.")
    return result


def make_marking(gtin, production_day, weight_kg, rules=None):
    """Return stored HRI, raw AI string, and rounded weight from real capture."""
    if rules is not None:
        validate_rules(rules)
    digits = normalize_gtin(gtin)
    try:
        # date.fromisoformat rejects nonexistent calendar days.
        yyMMdd = date.fromisoformat(production_day).strftime("%y%m%d")
    except (ValueError, TypeError, AttributeError) as exc:
        raise MarkingError("Некорректная дата производства.") from exc
    try:
        mass = Decimal(str(weight_kg))
        if not mass.is_finite() or mass <= 0:
            raise ValueError
        grams = int((mass * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise MarkingError("Некорректный вес для ШК взвешенной продукции.") from exc
    if not 1 <= grams <= 999999:
        raise MarkingError("Вес для (3103) должен быть от 0,001 до 999,999 кг.")
    batch = f"(01){digits}(11){yyMMdd}"
    encoded = f"01{digits}11{yyMMdd}3103{grams:06d}"
    return {"party": batch,
            "barcode": f"{batch}(3103){grams:06d}",
            "barcode_data": encoded,
            "gtin": digits,
            "weight_grams": grams}
