"""Read-only research normalization; never modify official CSV values."""
import re
from decimal import Decimal

def normalize_weight(raw):
    if not isinstance(raw, str):
        raise ValueError("weight must be original text")
    match = re.fullmatch(r"([◇☆★△▲]?)([0-9]+(?:\.[0-9]+)?)", raw.strip())
    if not match:
        raise ValueError("unrecognized weight")
    mark, number = match.groups()
    kg = Decimal(number)
    # Retain positive official values; no arbitrary range or clamping.
    # Consumers must keep ordinary racing and ban-ei in separate cohorts.
    if kg <= 0:
        raise ValueError("nonpositive weight")
    return {"raw": raw, "kg": kg, "mark": mark}

def self_test():
    for mark in ("", "◇", "☆", "★", "△", "▲"):
        assert normalize_weight(mark + "52") == {"raw": mark + "52", "kg": Decimal("52"), "mark": mark}
    assert normalize_weight(" 56.5 ")["kg"] == Decimal("56.5")
    for value in ("39", "71", "650"):
        assert normalize_weight(value)["kg"] == Decimal(value)
    for bad in ("", "▲", "▲▲52", "52kg", "0", "NaN", None, 52):
        try:
            normalize_weight(bad)
        except ValueError:
            continue
        raise AssertionError("invalid weight accepted")

if __name__ == "__main__":
    self_test()
