"""Private NAR retrospective receipt replay. Never a saved/live prediction.

The input is the existing audited retrospective_join adapter, not result rows as
features. Compare only identical pairs with all four histories observed, and
separate ordinary racing and ban-ei. Scores are fixed, not trained or optimized.
"""
import json
import re
from fractions import Fraction
from itertools import combinations

FIELDS = {"career": "全成績", "course": "当競馬場成績",
          "distance": "うち当距離成績", "jockey": "騎手成績"}
MODELS = tuple(FIELDS) + ("equal_mean",)
USAGE = "RETROSPECTIVE_OWNER_RECEIPT_ONLY"

def history_score(raw):
    """Official four-count history: first/second/third/other; zero starts unknown."""
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,6}(?:-[0-9]{1,6}){3}", raw):
        return None
    counts = tuple(map(int, raw.split("-")))
    return Fraction(sum(counts[:3]), sum(counts)) if sum(counts) else None

def finish(raw):
    return int(raw) if isinstance(raw, str) and re.fullmatch(r"[1-9][0-9]{0,2}", raw) else None

def scores(receipt):
    v = {k: history_score(receipt.get(field)) for k, field in FIELDS.items()}
    if all(x is not None for x in v.values()):
        v["equal_mean"] = sum(v.values(), Fraction(0)) / len(FIELDS)
    return v

def cohort():
    return {"races":0, "runners":0, "complete_join_races":0,
            "missing_result_races":0, "cancelled_races":0, "incomplete_join_races":0,
            "numeric_finish_runners":0, "excluded_nonnumeric_finish_runners":0,
            "known_history_runners":dict.fromkeys(FIELDS,0),
            "all_history_ranked_runners":0, "evaluated_races":0,
            "candidate_pairs":0,"excluded_actual_tie_pairs":0,
            "excluded_missing_feature_pairs":0,"common_pairs":0,
            "models":{k:dict.fromkeys(("concordant","discordant","score_ties"),0) for k in MODELS}}

def accumulate(out, item):
    runners = item["runners"]
    out["races"] += 1
    out["runners"] += len(runners)
    state = item["race_state"]
    if state == "MISSING_RESULT":
        out["missing_result_races"] += 1
        return
    if state == "CANCELLED":
        out["cancelled_races"] += 1
        return
    if (state != "AVAILABLE" or len(runners) != item["result_runner_count"]
            or len({h["horse_number"] for h in runners}) != len(runners)
            or any(h["join_state"] != "MATCHED" or not isinstance(h["result"],dict) for h in runners)):
        out["incomplete_join_races"] += 1
        return
    out["complete_join_races"] += 1
    ranked = []
    for h in runners:
        # Scores use only the received pre-race fields; outcome is used only for comparison.
        v = scores(h["receipt"])
        for k in FIELDS:
            out["known_history_runners"][k] += int(v[k] is not None)
        rank = finish(h["result"].get("着順"))
        if rank is None:
            out["excluded_nonnumeric_finish_runners"] += 1
            continue
        out["numeric_finish_runners"] += 1
        out["all_history_ranked_runners"] += int("equal_mean" in v)
        ranked.append((v,rank))
    pairs_before = out["common_pairs"]
    for (a,ar),(b,br) in combinations(ranked,2):
        out["candidate_pairs"] += 1
        if ar == br:
            out["excluded_actual_tie_pairs"] += 1
            continue
        if "equal_mean" not in a or "equal_mean" not in b:
            out["excluded_missing_feature_pairs"] += 1
            continue
        out["common_pairs"] += 1
        for name in MODELS:
            m = out["models"][name]
            if a[name] == b[name]:
                m["score_ties"] += 1
            elif (a[name] > b[name]) == (ar < br):
                m["concordant"] += 1
            else:
                m["discordant"] += 1
    out["evaluated_races"] += int(out["common_pairs"] > pairs_before)

def reconcile(out):
    assert out["races"] == sum(out[k] for k in ("complete_join_races","missing_result_races","cancelled_races","incomplete_join_races"))
    assert out["candidate_pairs"] == out["excluded_actual_tie_pairs"] + out["excluded_missing_feature_pairs"] + out["common_pairs"]
    assert all(sum(v.values()) == out["common_pairs"] for v in out["models"].values())

def evaluate(joined):
    totals = {d:cohort() for d in ("ORDINARY","BANEI")}
    by_date = {}
    seen = set()
    for item in joined:
        race_id = item["race_id"]
        parts = race_id.split("|")
        if item["usage"] != USAGE or len(parts) != 4 or parts[0] != "NAR" or race_id in seen:
            raise ValueError("invalid or duplicate retrospective context")
        d = "BANEI" if parts[2] == "03" else "ORDINARY"
        if item["discipline"] != d:
            raise ValueError("discipline mismatch")
        seen.add(race_id)
        accumulate(totals[d],item)
        accumulate(by_date.setdefault(parts[1],{}).setdefault(d,cohort()),item)
    for c in list(totals.values()) + [c for day in by_date.values() for c in day.values()]:
        reconcile(c)
    return {"usage":USAGE,"method":"FIXED_TOP3_HISTORY_PAIRWISE_V1",
            "disciplines":totals,"by_date":by_date}

def evaluate_ledgers(receipts, results):
    from research_eligibility import retrospective_join
    return evaluate(retrospective_join(receipts,results))

def self_test():
    from copy import deepcopy
    assert history_score("1-2-3-4") == Fraction(3,5)
    for bad in ("0-0-0-0","","1-2-3","-1-2-3-4",None,1):
        assert history_score(bad) is None
    def runner(n, counts, rank):
        return {"horse_number":n,"receipt":dict.fromkeys(FIELDS.values(),counts),
                "result":{"着順":rank,"人気":"1","全成績":"999-0-0-0"},"join_state":"MATCHED"}
    item = {"race_id":"NAR|2026-12-21|32|01","usage":USAGE,"discipline":"ORDINARY",
            "race_state":"AVAILABLE","result_runner_count":5,
            "runners":[runner(1,"3-0-0-1","1"),runner(2,"1-0-0-3","2"),
                       runner(3,"0-0-0-0","3"),runner(4,"1-0-0-3","2"),
                       runner(5,"1-0-0-3","")]}
    b = deepcopy(item); b["race_id"] = "NAR|2026-12-21|03|01"; b["discipline"]="BANEI"
    c = deepcopy(item); c["race_id"]="NAR|2026-12-22|32|01"; c["race_state"]="CANCELLED"
    m = deepcopy(item); m["race_id"]="NAR|2026-12-22|32|02"; m["race_state"]="MISSING_RESULT"
    u = deepcopy(item); u["race_id"]="NAR|2026-12-22|32|03"; u["runners"][0]["join_state"]="IDENTITY_MISMATCH"
    v = evaluate([item,b,c,m,u])
    for k in ("ORDINARY","BANEI"):
        o=v["disciplines"][k]
        assert o["candidate_pairs"]==6 and o["common_pairs"]==2
        assert o["excluded_actual_tie_pairs"]==1 and o["excluded_missing_feature_pairs"]==3
        assert o["models"]["equal_mean"]=={"concordant":2,"discordant":0,"score_ties":0}
        assert o["excluded_nonnumeric_finish_runners"]==1
    assert v["disciplines"]["ORDINARY"]["cancelled_races"]==1
    assert v["disciplines"]["ORDINARY"]["missing_result_races"]==1
    assert v["disciplines"]["ORDINARY"]["incomplete_join_races"]==1
    changed=deepcopy(item)
    changed["runners"][1]["result"]["全成績"]="0-0-0-999"
    assert evaluate([item])==evaluate([changed])
    changed["runners"][1]["result"]["着順"]="4"
    assert evaluate([changed])["disciplines"]["ORDINARY"]["models"]["career"]["score_ties"]==1
    try:
        evaluate([item,item])
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate accepted")
    assert "race_id" not in json.dumps(v)
    print("RI3_NAR_RETROSPECTIVE_REPLAY_SELF_TEST_OK")

if __name__=="__main__":
    self_test()
