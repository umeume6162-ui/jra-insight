"""RI3 experimental JRA ranking. Offline, read-only; no result inputs."""
import re
from fractions import Fraction
from research_metrics import complete_score_pool

def observed_form_rows(card):
    """Extract observed form without assigning scores to missing values."""
    rows = []
    for horse in card["runners"]:
        ranks = []
        for raw in horse.get("past_runs_text", {}).values():
            match = re.search(r"([1-9][0-9]*)着\s", str(raw))
            if match:
                ranks.append(int(match.group(1)))
        score = sum((Fraction(1, r) for r in ranks), Fraction(0)) / len(ranks) if ranks else None
        raw_values = [str(v) for v in horse.get("past_runs_text", {}).values()]
        reason = None
        if not ranks:
            if not raw_values or all(not v.strip() for v in raw_values):
                reason = "NO_FORM_TEXT"
            elif any(re.search(r"取消|中止|除外|失格", v) for v in raw_values):
                reason = "NON_FINISH_RECORD"
            else:
                reason = "UNPARSED_FORM_TEXT"
        rows.append({"horse_number": int(horse["horse_number"]), "horse_id": horse["horse_id"],
                     "form_score": score, "sample_count": len(ranks),
                     "form_missing_reason": reason})
    return rows


def rank_observed_card(card):
    """Observed-only candidate; unscored runners remain visible and unranked."""
    rows = observed_form_rows(card)
    by_number = {r["horse_number"]: r for r in rows}
    if len(by_number) != len(rows):
        raise ValueError("duplicate horse number")
    pool = complete_score_pool(by_number, ("form_score",))
    ranked = sorted(pool.values(), key=lambda r: (-r["form_score"], r["horse_number"]))
    return {"ranked": ranked, "unscored": [r for r in rows if r["horse_number"] not in pool]}


def rank_card(card):
    """Legacy experimental replay only: preserves historical imputation."""
    rows = observed_form_rows(card)
    known = [r["form_score"] for r in rows if r["form_score"] is not None]
    fallback = sum(known, Fraction(0)) / len(known) if known else Fraction(0)
    for row in rows:
        row["ranking_score"] = row["form_score"] if row["form_score"] is not None else fallback
        row["imputed"] = row["form_score"] is None
    return sorted(rows, key=lambda r: (-r["ranking_score"], r["horse_number"]))

def self_test():
    card = {"runners": [
        {"horse_number": 1, "horse_id": "a", "past_runs_text": {"1": "1着 12頭"}},
        {"horse_number": 2, "horse_id": "b", "past_runs_text": {"1": "4着 12頭"}},
        {"horse_number": 3, "horse_id": "c", "past_runs_text": {"1": "取消 12頭"}},
    ]}
    observed = rank_observed_card(card)
    assert [r["horse_number"] for r in observed["ranked"]] == [1, 2]
    assert observed["unscored"][0]["form_score"] is None
    assert rank_observed_card({"runners": [card["runners"][2]]})["ranked"] == []
    rows = rank_card(card)
    assert [r["horse_number"] for r in rows] == [1, 3, 2]
    assert rows[1]["form_score"] is None and rows[1]["imputed"]
    assert rows[1]["ranking_score"] == Fraction(5, 8)
    assert rows[1]["form_missing_reason"] == "NON_FINISH_RECORD"
    assert rows[0]["form_missing_reason"] is None
    for raw, reason in (("", "NO_FORM_TEXT"), ("unknown", "UNPARSED_FORM_TEXT")):
        assert rank_card({"runners":[{"horse_number":1,"horse_id":"x","past_runs_text":{"1":raw}}]})[0]["form_missing_reason"] == reason
    assert rank_card({"runners": []}) == []
    assert rank_card({"runners": [card["runners"][2]]})[0]["imputed"]

if __name__ == "__main__":
    self_test()
    print("RI3_JRA_RESEARCH_BASELINE_SELF_TEST_OK")
