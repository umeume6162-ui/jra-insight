"""Compare available NAR retrospective signals on the exact same candidate pool.

No official horse-ID link or prospective feature is authorized. All methods
are exploratory, including simple equal-weight blends. Current results are
used only for outcome evaluation, never to build the prior-history scores.
"""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import json
from pathlib import Path
import re
from research_metrics import compare_direction, selection_credit, complete_score_pool, career_distance_candidates
from nar_research_history_candidates import (build_index, usable, candidate,
    discipline, outcome_map, norm, stamp, normalize)

METHODS=("career","distance","prior_candidate","career_distance_mean","all_three_mean")


def rate_count(raw):
    """Official CSV W-S-T-other record; 0 starts is unknown, not 0 percent."""
    m=re.fullmatch(r"([0-9]+)-([0-9]+)-([0-9]+)-([0-9]+)",norm(raw))
    if not m:
        return None, 0
    a=list(map(int,m.groups()))
    return (Fraction(sum(a[:3]),sum(a)) if sum(a) else None), sum(a)


def rate(raw):
    return rate_count(raw)[0]


def receipt_distance_candidates(runners, *, strength):
    """Adapt limited receipt records for retrospective common scoring only."""
    rows = {}
    for h in runners:
        key = norm(h["number"])
        if key in rows:
            raise ValueError("duplicate runner number")
        distance, count = rate_count(h.get("distanceRecord"))
        rows[key] = {"career": rate(h.get("careerRecord")),
                     "distance": distance, "distance_count": count}
    return career_distance_candidates(rows, strength=strength)


def prior_rate(entries,r,recorded):
    marks=[]
    for old,day,observed,finish in entries:
        if old==r["id"] or day>=r["date"] or finish is None:
            continue
        if recorded:
            try:
                if stamp(observed)>stamp(r["observed"]):
                    continue
            except (TypeError,ValueError):
                continue
        marks.append(finish)
    return Fraction(sum(n<=3 for n in marks),len(marks)) if marks else None


def blank():
    return {"receipt_races":0,"receipt_runner_rows":0,"same_race_outcome_joined":0,
            "candidate_pool_runner_rows":0,"compared_winner_races":0,"winner_in_pool":0,
            "compared_podium_races":0,"missing_or_conflicting_history":0,
            "unknown_career_record":0,"unknown_distance_record":0,
            "random_winner_credit":Fraction(0),"random_podium_credit":Fraction(0),
            "methods":{m:{"winner_credit":Fraction(0),"podium_credit":Fraction(0)} for m in METHODS},
            "all_three_vs_career_distance_winner":Counter({"improved":0,"worse":0,"equal":0}),
            "all_three_vs_career_distance_podium":Counter({"improved":0,"worse":0,"equal":0})}


def tie_top(scores,method):
    high=max(v[method] for v in scores.values())
    return [k for k,v in scores.items() if v[method]==high]


def direction(a,b):
    return {1: "improved", -1: "worse", 0: "equal"}[compare_direction(a, b)]


def compare(results,receipts,recorded=False):
    states=Counter()
    official,index,conflicts,complete,_=build_index(results,states)
    result_map={r["id"]:r for r in official}
    groups=defaultdict(blank)
    for r in usable(receipts,states,"receipt"):
        g=groups[discipline(r)]
        g["receipt_races"]+=1;g["receipt_runner_rows"]+=len(r["runners"])
        scored={}
        for h in r["runners"]:
            key=candidate(h);bucket=(discipline(r),key)
            hist=prior_rate(index.get(bucket,[]),r,recorded) if key and bucket not in conflicts else None
            career=rate(h.get("careerRecord"));distance=rate(h.get("distanceRecord"))
            g["missing_or_conflicting_history"]+=hist is None
            g["unknown_career_record"]+=career is None
            g["unknown_distance_record"]+=distance is None
            scored[norm(h["number"])]={"career":career,"distance":distance,"prior_candidate":hist}
        scored=complete_score_pool(scored, ("career","distance","prior_candidate"))
        for values in scored.values():
            career,distance,hist=(values[k] for k in ("career","distance","prior_candidate"))
            values.update(career_distance_mean=(career+distance)/2,all_three_mean=(career+distance+hist)/3)
        g["candidate_pool_runner_rows"]+=len(scored)
        # Scores are frozen in this retrospective calculation before outcome read.
        outcome=outcome_map(r,result_map.get(r["id"]))
        if outcome is None:
            continue
        g["same_race_outcome_joined"]+=1
        if len(scored)<2:
            continue
        winners=[k for k,n in outcome.items() if n==1]
        if len(winners)!=1:
            states[discipline(r)+"_winner_unknown_or_tied"]+=1;continue
        winner=winners[0]
        g["compared_winner_races"]+=1
        g["winner_in_pool"]+=winner in scored
        if winner in scored:
            g["random_winner_credit"]+=Fraction(1,len(scored))
        tops={m:tie_top(scored,m) for m in METHODS}
        win={m:selection_credit(top, {winner}) for m,top in tops.items()}
        for m,v in win.items():
            g["methods"][m]["winner_credit"]+=v
        g["all_three_vs_career_distance_winner"][direction(win["all_three_mean"],win["career_distance_mean"])]+=1
        # Unknown finish is not assigned a zero podium probability.
        if any(outcome[k] is None for k in scored):
            states[discipline(r)+"_podium_comparison_unknown_finish"]+=1;continue
        g["compared_podium_races"]+=1
        g["random_podium_credit"]+=Fraction(sum(outcome[k]<=3 for k in scored),len(scored))
        podium={m:selection_credit(top, {k for k in scored if outcome[k]<=3}) for m,top in tops.items()}
        for m,v in podium.items():
            g["methods"][m]["podium_credit"]+=v
        g["all_three_vs_career_distance_podium"][direction(podium["all_three_mean"],podium["career_distance_mean"])]+=1
    for g in groups.values():
        for k in ("random_winner_credit","random_podium_credit"):
            g[k]=round(float(g[k]),6)
        for m in METHODS:
            for k in ("winner_credit","podium_credit"):
                g["methods"][m][k]=round(float(g["methods"][m][k]),6)
    return {"usage":"RETROSPECTIVE_COMMON_POOL_COMPARISON_ONLY",
            "recorded_before_receipt":recorded,"source_result_races":len(results),
            "source_receipt_races":len(receipts),"source_result_rows":sum(len(r["runners"]) for r in results),
            "source_receipt_rows":sum(len(r["runners"]) for r in receipts),
            "result_complete_candidate_rows":complete,"groups":dict(groups),"states":dict(states),
            "prospective_feature_authorized":False,"fixed_weight_authorized":False,
            "note":"All methods use identical eligible runners and race outcomes. Winner credit is fractional for tied top scores; podium credit only on complete numeric pool. Composite histories are research candidates, and limited receipts are not actual pre-race forecasts. Equal blends are hypothetical, not approved."}


def self_test():
    def horse(n,name,finish,career="1-0-0-3",distance="1-0-0-3"):
        return dict(number=str(n),name=name,birth="20200101",sire="父",dam="母",damsire="母父",
                    finish=finish,careerRecord=career,distanceRecord=distance)
    def race(key,day,at,rs):
        return dict(id=key,date=day,observed=at,track="名古屋",declared=len(rs),identityMatch=True,runners=rs)
    old=race("old","2026-12-01","2026-12-01T18:00:00+09:00",[horse(1,"A","1"),horse(2,"B","4")])
    final=race("target","2026-12-21","2026-12-22T18:00:00+09:00",[horse(1,"A","1"),horse(2,"B","2")])
    card=race("target","2026-12-21","2026-12-20T18:00:00+09:00",[horse(1,"A",""),horse(2,"B","")])
    g=compare([old,final],[card])["groups"]["ORDINARY"]
    assert g["candidate_pool_runner_rows"]==2 and g["compared_winner_races"]==1
    assert g["methods"]["career"]["winner_credit"]==.5 and g["methods"]["prior_candidate"]["winner_credit"]==1
    assert g["methods"]["all_three_mean"]["winner_credit"]==1 and g["all_three_vs_career_distance_winner"]["improved"]==1
    assert g["compared_podium_races"]==1 and g["methods"]["prior_candidate"]["podium_credit"]==1
    assert rate("0-0-0-0") is None and rate("0-0-0-4")==0 and rate("0-1-2-1")==Fraction(3,4)
    bad=race("target","2026-12-21","2026-12-20T18:00:00+09:00",[horse(1,"A","",distance="0-0-0-0"),horse(2,"B","")])
    g2=compare([old,final],[bad])["groups"]["ORDINARY"]
    assert g2["candidate_pool_runner_rows"]==1 and g2["compared_winner_races"]==0
    late=dict(old,observed="2026-12-22T18:00:00+09:00")
    assert compare([late,final],[card],True)["groups"]["ORDINARY"]["candidate_pool_runner_rows"]==0
    assert not compare([old,final],[card])["fixed_weight_authorized"]
    candidates = receipt_distance_candidates(card["runners"], strength=1)
    assert candidates["adjusted_equal"] == {"1": Fraction(1,4), "2": Fraction(1,4)}
    assert receipt_distance_candidates(bad["runners"], strength=1)["equal"]["1"] is None
    print("NAR common pool signals: 10 checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",type=Path);p.add_argument("--receipts",type=Path);p.add_argument("--normalized",type=Path)
    a=p.parse_args()
    if not any((a.results,a.receipts,a.normalized)):
        self_test()
    else:
        if a.normalized and not (a.results or a.receipts):
            d=json.loads(a.normalized.read_text());results,receipts=d["results"],d["receipts"]
        elif a.results and a.receipts and not a.normalized:
            results=[normalize(r) for r in json.loads(a.results.read_text()) if r and r[0]!="race_id"]
            receipts=[normalize(r,True) for r in json.loads(a.receipts.read_text()) if r and r[0]!="race_id"]
        else:
            p.error("use normalized inputs OR both ledger files")
        print(json.dumps({"date_only":compare(results,receipts),
                         "recorded_availability":compare(results,receipts,True)},ensure_ascii=False,sort_keys=True))
