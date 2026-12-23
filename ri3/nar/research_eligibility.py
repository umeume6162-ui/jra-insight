"""Read-only NAR eligibility: owner-authorized retrospective receipt research, not live input."""
import json
from prerace_store import audit
from ledger_gate import HEADER

def retrospective_receipt_inputs(rows):
    """Reuse existing audited receipts for private retrospective research only."""
    audit(rows)
    for row in rows[1:]:
        data = json.loads(row[7])
        if data.get("research_eligible") is not False:
            raise ValueError("unrecognized receipt authorization")
        yield {"race_id":row[0],"received_at":row[6],"source_sha256":row[8],
               "usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY",
               "discipline":"BANEI" if row[0].split("|")[2] == "03" else "ORDINARY",
               "direct_provider_acquisition_proven":False,
               "race":data["capture"]["payload"]["race"],
               "runners":data["capture"]["payload"]["runners"]}

def eligibility_counts(rows):
    # Existing research_eligible/excluded fields refer to live pre-race inputs.
    out = {"verified_races":0,"verified_runners":0,
           "research_eligible_races":0,"research_eligible_runners":0,
           "research_excluded_races":0,"research_excluded_runners":0,
           "retrospective_eligible_races":0,"retrospective_eligible_runners":0}
    for item in retrospective_receipt_inputs(rows):
        heads = len(item["runners"])
        out["verified_races"] += 1
        out["verified_runners"] += heads
        out["research_excluded_races"] += 1
        out["research_excluded_runners"] += heads
        out["retrospective_eligible_races"] += 1
        out["retrospective_eligible_runners"] += heads
    return out

def self_test():
    from unittest.mock import patch
    assert eligibility_counts([list(HEADER)]) == dict.fromkeys(
        ("verified_races","verified_runners","research_eligible_races",
         "research_eligible_runners","research_excluded_races","research_excluded_runners",
         "retrospective_eligible_races","retrospective_eligible_runners"),0)
    row = ["NAR|2026-12-22|03|01","","","","2","","",json.dumps({"research_eligible":False,"capture":{"payload":{"race":{},"runners":[{},{}]}}}),""]
    with patch(__name__+".audit",return_value={"key"}) as checked:
        out = eligibility_counts([list(HEADER),row])
        checked.assert_called_once()
        assert out["verified_races"] == out["research_excluded_races"] == 1
        assert out["verified_runners"] == out["research_excluded_runners"] == 2
        assert out["research_eligible_races"] == out["research_eligible_runners"] == 0
        assert out["retrospective_eligible_races"] == 1
        assert out["retrospective_eligible_runners"] == 2
        item, = retrospective_receipt_inputs([list(HEADER),row])
        assert item["usage"] == "RETROSPECTIVE_OWNER_RECEIPT_ONLY"
        assert item["direct_provider_acquisition_proven"] is False
        assert item["discipline"] == "BANEI"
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
