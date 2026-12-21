"""Experimental field-size adjustment of known pre-race form only."""
import re
from fractions import Fraction
from jra_research_baseline import rank_card


def rank_field_normalized(card, weight=Fraction(0)):
    """Blend reciprocal rank and field-size percentile; default is unchanged baseline."""
    if not 0 <= weight <= 1:
        raise ValueError("weight outside [0,1]")
    base = {r["horse_number"]: r for r in rank_card(card)}
    for horse in card["runners"]:
        row = base[int(horse["horse_number"])]
        samples = []
        for raw in horse.get("past_runs_text", {}).values():
            match = re.search(r"([1-9][0-9]*)着\s+([1-9][0-9]*)頭", str(raw))
            if not match:
                continue
            rank, size = map(int, match.groups())
            if 1 <= rank <= size and size > 1:
                samples.append(Fraction(size - rank, size - 1))
        row["field_score"] = sum(samples, Fraction(0)) / len(samples) if samples else None
        row["field_samples"] = len(samples)
    known = [r["field_score"] for r in base.values() if r["field_score"] is not None]
    fallback = sum(known, Fraction(0)) / len(known) if known else Fraction(0)
    for row in base.values():
        row["field_imputed"] = row["field_score"] is None
        candidate = fallback if row["field_imputed"] else row["field_score"]
        row["combined_score"] = (1-weight)*row["ranking_score"] + weight*candidate
    return sorted(base.values(), key=lambda r: (-r["combined_score"], r["horse_number"]))


def self_test():
    card = {"runners": [
        {"horse_number": 1, "horse_id": "a", "past_runs_text": {"1": "4着 16頭", "2": "1着 1頭"}},
        {"horse_number": 2, "horse_id": "b", "past_runs_text": {"1": "2着 4頭"}},
        {"horse_number": 3, "horse_id": "c", "past_runs_text": {"1": "取消 8頭", "2": "9着 8頭"}},
    ]}
    out = {r["horse_number"]: r for r in rank_field_normalized(card, Fraction(1))}
    assert out[1]["field_score"] == Fraction(4, 5)
    assert out[1]["field_samples"] == 1
    assert out[2]["field_score"] == Fraction(2, 3)
    assert out[3]["field_imputed"] and out[3]["combined_score"] == Fraction(11, 15)
    assert [r["horse_number"] for r in rank_field_normalized(card)] == [r["horse_number"] for r in rank_card(card)]
    assert rank_field_normalized({"runners": []}) == []
    assert rank_field_normalized({"runners": [card["runners"][2]]}, Fraction(1))[0]["combined_score"] == 0
    try:
        rank_field_normalized(card, Fraction(2))
    except ValueError:
        pass
    else:
        raise AssertionError("invalid weight accepted")


if __name__ == "__main__":
    self_test()
    print("RI3_JRA_FIELD_NORMALIZED_SELF_TEST_OK")
