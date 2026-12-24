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

def _join_verified(receipts, results):
    """Join audited snapshots for retrospective study; do not combine input and outcome fields."""
    from unicodedata import normalize
    def name(s):
        return normalize("NFKC", s).strip()
    # Cancellations are known official records, not missing results or finish outcomes.
    finals = {row[0]:row for row in results[1:]}
    for row in receipts[1:]:
        payload = json.loads(row[7])["capture"]["payload"]
        final = finals.get(row[0])
        outcome = json.loads(final[7]) if final else None
        race_state = ("MISSING_RESULT" if outcome is None else
                      "CANCELLED" if outcome.get("race_disposition") == "CANCELLED" else "AVAILABLE")
        by_number = {r["horse_number"]:r for r in outcome["runners"]} if race_state == "AVAILABLE" else {}
        runners = []
        for horse in payload["runners"]:
            number = int(horse["馬番"])
            candidate = by_number.get(number)
            match = candidate if candidate and name(candidate["horse_name"]) == name(horse["馬名"]) else None
            runners.append({"horse_number":number,"receipt":horse,
                            "result":match["csv"] if match else None,
                            "join_state":"MATCHED" if match else "CANCELLED_RACE" if race_state == "CANCELLED" else
                                         "IDENTITY_MISMATCH" if candidate else "MISSING_RESULT"})
        yield {"race_id":row[0],"usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY",
               "discipline":"BANEI" if row[2]=="03" else "ORDINARY",
               "race_state":race_state,
               "receipt_sha256":row[8],"result_sha256":final[8] if final else None,
               "result_observed_at":final[6] if final else None,"receipt_observed_at":row[6],
               "result_runner_count":int(final[4]) if final else 0,
               "runners":runners}

def retrospective_join(receipts, results):
    """Private research adapter; accepts the existing ledgers, never writes them."""
    from result_store import audit as audit_results
    audit(receipts)
    audit_results(results)
    yield from _join_verified(receipts, results)

def join_coverage(joined):
    """Counts only, with missing results distinct from roster conflicts."""
    fields = ("races","runners","matched_races","matched_runners",
              "missing_result_races","cancelled_result_races","incomplete_join_races",
              "unmatched_runners","identity_mismatch_runners","missing_result_runners",
              "cancelled_result_runners")
    out = {discipline:dict.fromkeys(fields,0) for discipline in ("ORDINARY","BANEI")}
    for item in joined:
        d = out[item["discipline"]]
        d["races"] += 1
        runners = item["runners"]
        matched = sum(h["join_state"] == "MATCHED" for h in runners)
        d["runners"] += len(runners)
        d["matched_runners"] += matched
        d["unmatched_runners"] += len(runners)-matched
        d["identity_mismatch_runners"] += sum(h["join_state"]=="IDENTITY_MISMATCH" for h in runners)
        d["missing_result_runners"] += sum(h["join_state"]=="MISSING_RESULT" for h in runners)
        d["cancelled_result_runners"] += sum(h["join_state"]=="CANCELLED_RACE" for h in runners)
        if item["race_state"] == "MISSING_RESULT":
            d["missing_result_races"] += 1
        elif item["race_state"] == "CANCELLED":
            d["cancelled_result_races"] += 1
        elif matched == len(runners) == item["result_runner_count"]:
            d["matched_races"] += 1
        else:
            d["incomplete_join_races"] += 1
    return {"usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY","disciplines":out}

def public_join_coverage(receipts, results, verified_counts):
    """Only aggregate counts from the already audited ledgers, never a raw joined row."""
    coverage = join_coverage(_join_verified(receipts, results))
    disciplines = coverage["disciplines"]
    if (sum(d["races"] for d in disciplines.values()) != verified_counts["verified_races"]
            or sum(d["runners"] for d in disciplines.values()) != verified_counts["verified_runners"]):
        raise ValueError("receipt coverage does not reconcile")
    for d in disciplines.values():
        if (d["matched_races"] + d["missing_result_races"] + d["cancelled_result_races"] + d["incomplete_join_races"] != d["races"]
                or d["matched_runners"] + d["unmatched_runners"] != d["runners"]
                or d["identity_mismatch_runners"] + d["missing_result_runners"] + d["cancelled_result_runners"] != d["unmatched_runners"]):
            raise ValueError("join coverage does not reconcile")
    return coverage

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
    # Distinct result state and identity conflicts are retained, never guessed.
    receipt = ["NAR|2026-12-22|03|01","2026-12-22","03","1","2","","2026-12-20T00:00:00+09:00",
               json.dumps({"capture":{"payload":{"runners":[{"馬番":"1","馬名":"Ａ"},{"馬番":"2","馬名":"B"}]}}}),"r"]
    result = receipt.copy()
    result[6] = "2026-12-23T00:00:00+09:00"
    result[7] = json.dumps({"runners":[{"horse_number":1,"horse_name":"A","csv":{"着順":"1"}},
                                      {"horse_number":2,"horse_name":"C","csv":{"着順":"2"}}]})
    result[8] = "f"
    joined = list(_join_verified([HEADER,receipt],[HEADER,result]))
    assert joined[0]["runners"][0]["result"] == {"着順":"1"}
    assert joined[0]["runners"][1]["result"] is None
    d = join_coverage(joined)["disciplines"]["BANEI"]
    assert d["matched_runners"]==1 and d["identity_mismatch_runners"]==1 and d["matched_races"]==0 and d["incomplete_join_races"]==1
    missing = join_coverage(_join_verified([HEADER,receipt],[HEADER]))["disciplines"]["BANEI"]
    assert missing["missing_result_races"]==1 and missing["unmatched_runners"]==2
    result[7] = json.dumps({"runners":[{"horse_number":1,"horse_name":"A","csv":{"着順":"1"}},
                                      {"horse_number":2,"horse_name":"B","csv":{"着順":"2"}}]})
    assert join_coverage(_join_verified([HEADER,receipt],[HEADER,result]))["disciplines"]["BANEI"]["matched_races"]==1
    cancelled = result.copy()
    cancelled[7] = json.dumps({"race_disposition":"CANCELLED"})
    item, = _join_verified([HEADER,receipt],[HEADER,cancelled])
    assert item["result_sha256"] == "f" and item["race_state"] == "CANCELLED"
    assert all(h["result"] is None and h["join_state"] == "CANCELLED_RACE" for h in item["runners"])
    d = join_coverage([item])["disciplines"]["BANEI"]
    assert d["cancelled_result_races"] == 1 and d["cancelled_result_runners"] == 2 and d["missing_result_races"] == 0
    coverage = public_join_coverage([HEADER,receipt],[HEADER,result],{"verified_races":1,"verified_runners":2})
    assert coverage["disciplines"]["BANEI"]["matched_runners"] == 2
    assert coverage["disciplines"]["ORDINARY"]["races"] == 0
    assert receipt[0] not in json.dumps(coverage)
    try:
        public_join_coverage([HEADER,receipt],[HEADER,result],{"verified_races":1,"verified_runners":3})
    except ValueError:
        pass
    else:
        raise AssertionError("mismatched count must not publish")
    print("RI3_NAR_RESEARCH_ELIGIBILITY_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
