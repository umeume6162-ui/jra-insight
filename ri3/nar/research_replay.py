"""Private NAR retrospective receipt replay. Never a saved/live prediction.

The input is the existing audited retrospective_join adapter, not result rows as
features. Compare only identical pairs with all four histories observed, and
separate ordinary racing and ban-ei. Scores are fixed, not trained or optimized.
"""
import json
import argparse
from pathlib import Path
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

def top1_cohort():
    keys = ("races", "runners", "complete_join_races", "missing_result_races",
            "cancelled_races", "incomplete_join_races", "nonstandard_races",
            "standard_races", "missing_career_runners", "missing_distance_runners",
            "incomplete_history_races", "compared_races", "paired_unique_races",
            "paired_career_wins", "paired_distance_wins", "paired_career_only",
            "paired_distance_only")
    out = dict.fromkeys(keys, 0)
    out["random_expected_hits"] = Fraction(0)
    out["models"] = {k: {"fractional_hits": Fraction(0), "tie_races": 0,
                         "unique_top_races": 0, "unique_top_wins": 0,
                         "unique_top_podium": 0} for k in ("career", "distance")}
    return out


def accumulate_top1(out, item):
    """Same complete-case race comparison as research record R384."""
    runners = item["runners"]
    out["races"] += 1
    out["runners"] += len(runners)
    state = item["race_state"]
    if state in ("MISSING_RESULT", "CANCELLED"):
        out["missing_result_races" if state == "MISSING_RESULT" else "cancelled_races"] += 1
        return
    if (state != "AVAILABLE" or not runners or len(runners) != item["result_runner_count"]
            or len({h["horse_number"] for h in runners}) != len(runners)
            or any(h["join_state"] != "MATCHED" or not isinstance(h["result"], dict) for h in runners)):
        out["incomplete_join_races"] += 1
        return
    out["complete_join_races"] += 1
    ranks = [finish(h["result"].get("着順")) for h in runners]
    if None in ranks or sorted(ranks) != list(range(1, len(runners)+1)):
        out["nonstandard_races"] += 1
        return
    out["standard_races"] += 1
    features = [{k: history_score(h["receipt"].get(FIELDS[k]))
                 for k in ("career", "distance")} for h in runners]
    for k in ("career", "distance"):
        out[f"missing_{k}_runners"] += sum(v[k] is None for v in features)
    if any(None in v.values() for v in features):
        out["incomplete_history_races"] += 1
        return
    out["compared_races"] += 1
    out["random_expected_hits"] += Fraction(1,len(runners))
    winner = ranks.index(1)
    top = {}
    for k in ("career", "distance"):
        high = max(v[k] for v in features)
        candidates = [i for i,v in enumerate(features) if v[k] == high]
        m = out["models"][k]
        m["fractional_hits"] += Fraction(int(winner in candidates),len(candidates))
        if len(candidates) == 1:
            m["unique_top_races"] += 1
            m["unique_top_wins"] += int(winner in candidates)
            m["unique_top_podium"] += int(ranks[candidates[0]] <= 3)
        else:
            m["tie_races"] += 1
        top[k] = candidates
    if all(len(v) == 1 for v in top.values()):
        out["paired_unique_races"] += 1
        c,d = (int(winner in top[k]) for k in ("career","distance"))
        out["paired_career_wins"] += c
        out["paired_distance_wins"] += d
        out["paired_career_only"] += int(c>d)
        out["paired_distance_only"] += int(d>c)


def evaluate_top1(joined):
    """Aggregate only. Stratify by discipline, date and track; never train."""
    totals = {d:top1_cohort() for d in ("ORDINARY","BANEI")}
    by_date, by_track = {}, {}
    seen = set()
    for item in joined:
        key = item["race_id"]
        parts = key.split("|")
        if item["usage"] != USAGE or len(parts) != 4 or parts[0] != "NAR" or key in seen:
            raise ValueError("invalid or duplicate retrospective context")
        d = "BANEI" if parts[2] == "03" else "ORDINARY"
        if item["discipline"] != d:
            raise ValueError("discipline mismatch")
        seen.add(key)
        for target in (totals[d], by_date.setdefault(parts[1],{}).setdefault(d,top1_cohort()),
                       by_track.setdefault(parts[2],{}).setdefault(d,top1_cohort())):
            accumulate_top1(target,item)
    for c in list(totals.values()) + [c for group in (by_date,by_track) for values in group.values() for c in values.values()]:
        if (c["races"] != sum(c[k] for k in ("complete_join_races","missing_result_races","cancelled_races","incomplete_join_races"))
                or c["complete_join_races"] != c["nonstandard_races"] + c["standard_races"]
                or c["standard_races"] != c["incomplete_history_races"] + c["compared_races"]
                or any(m["tie_races"]+m["unique_top_races"] != c["compared_races"] for m in c["models"].values())):
            raise ValueError("top1 counts do not reconcile")
    return {"usage":USAGE,"method":"FIXED_CAREER_DISTANCE_TOP1_V1",
            "disciplines":totals,"by_date":by_date,"by_track":by_track}


def evaluate_top1_ledgers(receipts,results):
    from research_eligibility import retrospective_join
    return evaluate_top1(retrospective_join(receipts,results))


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
    # Top-one analysis keeps nonstandard results, missing history and ties distinct.
    ordinary = deepcopy(item)
    ordinary["runners"] = [runner(1,"3-0-0-1","1"),runner(2,"1-0-0-3","2")]
    ordinary["result_runner_count"] = 2
    q = evaluate_top1([ordinary])["disciplines"]["ORDINARY"]
    assert q["compared_races"] == 1 and q["models"]["career"]["fractional_hits"] == 1
    assert q["random_expected_hits"] == Fraction(1,2)
    assert q["paired_unique_races"] == q["paired_career_wins"] == q["paired_distance_wins"] == 1
    tied = deepcopy(ordinary)
    tied["runners"][1]["receipt"]["うち当距離成績"] = "3-0-0-1"
    q = evaluate_top1([tied])["disciplines"]["ORDINARY"]
    assert q["models"]["distance"]["fractional_hits"] == Fraction(1,2)
    assert q["models"]["distance"]["tie_races"] == 1 and q["paired_unique_races"] == 0
    tied["runners"][1]["result"]["全成績"] = "99-0-0-0"
    assert evaluate_top1([tied])["disciplines"]["ORDINARY"]["models"]["distance"]["fractional_hits"] == Fraction(1,2)
    missing = deepcopy(ordinary); missing["runners"][1]["receipt"]["うち当距離成績"] = "0-0-0-0"
    assert evaluate_top1([missing])["disciplines"]["ORDINARY"]["incomplete_history_races"] == 1
    nonstandard = deepcopy(ordinary); nonstandard["runners"][1]["result"]["着順"] = "1"
    assert evaluate_top1([nonstandard])["disciplines"]["ORDINARY"]["nonstandard_races"] == 1
    assert evaluate_top1([ordinary])["by_track"]["32"]["ORDINARY"]["compared_races"] == 1
    q = evaluate_top1([ordinary,b,c,m,u])
    assert q["disciplines"]["ORDINARY"]["cancelled_races"] == 1
    assert q["disciplines"]["ORDINARY"]["missing_result_races"] == 1
    assert q["disciplines"]["ORDINARY"]["incomplete_join_races"] == 1
    assert q["disciplines"]["BANEI"]["nonstandard_races"] == 1
    assert q["disciplines"]["ORDINARY"]["compared_races"] == 1
    assert "horse_number" not in json.dumps(q,default=str)
    assert evaluate_top1([ordinary])["by_date"]["2026-12-21"]["ORDINARY"]["compared_races"] == 1
    try:
        evaluate_top1([ordinary,ordinary])
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate top1 race accepted")
    print("RI3_NAR_RETROSPECTIVE_REPLAY_SELF_TEST_OK")

if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts",type=Path)
    parser.add_argument("--results",type=Path)
    parser.add_argument("--method",choices=("pairwise","top1"),default="pairwise")
    args = parser.parse_args()
    if args.receipts is None and args.results is None:
        self_test()
    elif args.receipts is None or args.results is None:
        parser.error("both private ledger exports are required")
    else:
        fn = evaluate_top1_ledgers if args.method == "top1" else evaluate_ledgers
        print(json.dumps(fn(json.loads(args.receipts.read_text()),json.loads(args.results.read_text())),
                         ensure_ascii=False,sort_keys=True,default=str))

