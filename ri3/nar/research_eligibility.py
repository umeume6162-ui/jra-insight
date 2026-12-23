"""Read-only NAR research eligibility counts; receipt acceptance is not research approval."""
import json
from prerace_store import audit
from ledger_gate import HEADER

def eligibility_counts(rows):
    audit(rows)
    out = {"verified_races":0,"verified_runners":0,
           "research_eligible_races":0,"research_eligible_runners":0,
           "research_excluded_races":0,"research_excluded_runners":0}
    for row in rows[1:]:
        data = json.loads(row[7])
        heads = int(row[4])
        # Current audited receipt schema explicitly prohibits research use.
        if data.get("research_eligible") is not False:
            raise ValueError("unrecognized research authorization")
        out["verified_races"] += 1
        out["verified_runners"] += heads
        out["research_excluded_races"] += 1
        out["research_excluded_runners"] += heads
    return out

def self_test():
    from unittest.mock import patch
    assert eligibility_counts([list(HEADER)]) == dict.fromkeys(
        ("verified_races","verified_runners","research_eligible_races",
         "research_eligible_runners","research_excluded_races","research_excluded_runners"),0)
    row = ["key","","","","2","","",json.dumps({"research_eligible":False}),""]
    with patch(__name__+".audit",return_value={"key"}) as checked:
        out = eligibility_counts([list(HEADER),row])
        checked.assert_called_once()
        assert out["verified_races"] == out["research_excluded_races"] == 1
        assert out["verified_runners"] == out["research_excluded_runners"] == 2
        assert out["research_eligible_races"] == out["research_eligible_runners"] == 0
        row[7] = json.dumps({"research_eligible":True})
        try:
            eligibility_counts([list(HEADER),row])
        except ValueError:
            pass
        else:
            raise AssertionError("unapproved research use")
    print("RI3_NAR_RESEARCH_ELIGIBILITY_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
