"""Chronological retrospective holdout for RI3 historical frame associations.

Earlier-race cohorts select a direction from their allocation-adjusted excess
podium count; later-race cohorts test that direction. An optional recorded-
availability mode also requires training observations before the split. This is
not a pre-registered forecast, causal claim, or permission to alter model weights.
Unknown condition records remain counted, not guessed.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
from fractions import Fraction
import json
from pathlib import Path
from zoneinfo import ZoneInfo
from jra_research_historical_frame import add, blank, normalize, norm, race_class, stamp

JST = ZoneInfo("Asia/Tokyo")


def cohort(r):
    return (race_class(r),norm(r.get("track")),norm(r.get("surface")),
            norm(r.get("distance")),norm(r.get("going")))


def holdout(rows, splits, minimum=5, require_observed=True):
    if type(minimum) is not int or minimum < 1:
        raise ValueError("minimum must be a positive integer")
    days={league:date.fromisoformat(d) for league,d in splits.items()}
    cutoffs={league:datetime.combine(day,datetime.min.time(),tzinfo=JST)
             for league,day in days.items()}
    ids=Counter(r["id"] for r in rows)
    training=defaultdict(blank); testing=defaultdict(blank)
    phase=Counter(); states=Counter()
    for r in rows:
        league=r["league"]
        if ids[r["id"]]!=1:
            states[league+"|duplicate_rows"]+=1;continue
        if not r["identityMatch"] or len(r["runners"])!=r["declared"]:
            states[league+"|unclassified_rows"]+=1;continue
        day=date.fromisoformat(r["date"])
        key=cohort(r)
        if day<days[league]:
            phase[league+"|earlier_races"]+=1
            if require_observed:
                try:
                    if stamp(r["observed"])>=cutoffs[league]:
                        states[league+"|training_observed_late"]+=1;continue
                except (ValueError,TypeError):
                    states[league+"|training_time_unknown"]+=1;continue
            phase[league+"|training_races"]+=1
            add(training[key],r["runners"])
        else:
            phase[league+"|later_races"]+=1
            add(testing[key],r["runners"])
    group=defaultdict(lambda:{"test_races":0,"paired_test_races":0,"matched_test_races":0,
       "matched_paired_test_races":0,"matched_cohorts":0,"favorable_cohorts":0,
       "unfavorable_cohorts":0,"neutral_cohorts":0,"chosen_runners":0,
       "chosen_podium":0,"chosen_expected":Fraction(0),
       "unmatched_paired_races":0,"unknown_condition_races":0})
    comparisons=[]
    for key,t in sorted(testing.items()):
        g=group[key[0]]
        g["test_races"]+=t["races"]
        g["paired_test_races"]+=t["paired_races"]
        # Exact condition only. Unknown fields are retained in test totals,
        # but never leveraged as a transferable condition-specific direction.
        if "UNKNOWN" in key[1:]:
            g["unknown_condition_races"]+=t["races"]
            g["unmatched_paired_races"]+=t["paired_races"];continue
        train=training.get(key)
        if not train or train["paired_races"]<minimum or not t["paired_races"]:
            g["unmatched_paired_races"]+=t["paired_races"];continue
        diff=Fraction(train["inner_podium"])-train["inner_expected"]
        if diff==0:
            g["unmatched_paired_races"]+=t["paired_races"];continue
        choice="inner" if diff>0 else "outer"
        actual=t[choice+"_podium"]
        expected=t[choice+"_expected"]
        effect=Fraction(actual)-expected
        g["matched_test_races"]+=t["races"];g["matched_paired_test_races"]+=t["paired_races"]
        g["matched_cohorts"]+=1
        g[("favorable" if effect>0 else "unfavorable" if effect<0 else "neutral")+"_cohorts"]+=1
        g["chosen_runners"]+=t[choice+"_starts"];g["chosen_podium"]+=actual
        g["chosen_expected"]+=expected
        comparisons.append({"condition":"|".join(key),
            "training_paired_races":train["paired_races"],"training_choice":choice,
            "training_excess_podium":round(float(abs(diff)),6),
            "test_paired_races":t["paired_races"],"test_chosen_runners":t[choice+"_starts"],
            "test_chosen_podium":actual,"test_chosen_expected":round(float(expected),6),
            "test_excess_podium":round(float(effect),6)})
    for g in group.values():
        g["chosen_excess_podium"]=(round(float(g["chosen_podium"]-g["chosen_expected"]),6)
                                   if g["matched_paired_test_races"] else None)
        g["chosen_expected"]=round(float(g["chosen_expected"]),6)
    return {"usage":"CHRONOLOGICAL_RETROSPECTIVE_HOLDOUT_ONLY","splits":splits,
            "minimum_training_paired_races":minimum,
            "recorded_training_availability_required":require_observed,
            "source_races":len(rows),"phase_counts":dict(phase),"states":dict(states),
            "groups":dict(group),"comparisons":comparisons,
            "fixed_weight_authorized":False,
            "note":"All results are known at research time; date holdout is not a prospective forecast. Observed-time mode is a recorded availability restriction, not independent proof. Exact cohorts and minimum training size are exploratory design choices, not calibrated thresholds."}


def self_test():
    def race(key,day,at,inner_wins,going="良",track="中山"):
        runners=[[1,1 if inner_wins else 4,1],[2,2 if inner_wins else 3,2],
                 [5,3 if inner_wins else 2,3],[6,4 if inner_wins else 1,4]]
        return dict(id=key,league="JRA",track=track,surface="芝",distance="2000",
                    going=going,date=day,observed=at,declared=4,identityMatch=True,runners=runners)
    splits={"JRA":"2026-12-20"}
    before="2026-12-19T17:00:00+09:00";late="2026-12-20T19:00:00+09:00"
    a=race("a","2026-12-19",before,True)
    b=race("b","2026-12-19",late,True)
    c=race("c","2026-12-20",late,False)
    d=race("d","2026-12-20",late,True,going="不良")
    x=holdout([a,b,c,d],splits,minimum=1)
    g=x["groups"]["JRA_FLAT"]
    assert x["states"]=={"JRA|training_observed_late":1}
    assert g["matched_paired_test_races"]==1 and g["unfavorable_cohorts"]==1
    assert g["unmatched_paired_races"]==1 and g["chosen_excess_podium"]==-0.5
    assert holdout([a,b,c],splits,minimum=2)["groups"]["JRA_FLAT"]["matched_cohorts"]==0
    assert holdout([a,b,c],splits,minimum=2,require_observed=False)["groups"]["JRA_FLAT"]["matched_cohorts"]==1
    e=race("e","2026-12-20",late,True,going=None)
    assert holdout([a,e],splits,minimum=1)["groups"]["JRA_FLAT"]["unknown_condition_races"]==1
    assert holdout([a,c],splits,minimum=1)["comparisons"][0]["training_choice"]=="inner"
    assert not x["fixed_weight_authorized"]
    print("historical frame holdout: 8 checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--normalized",type=Path);p.add_argument("--jra",type=Path);p.add_argument("--nar",type=Path)
    p.add_argument("--jra-split");p.add_argument("--nar-split");p.add_argument("--minimum",type=int,default=5)
    p.add_argument("--date-only",action="store_true")
    a=p.parse_args()
    if not any((a.normalized,a.jra,a.nar)):
        self_test()
    else:
        if not (a.jra_split and a.nar_split):
            p.error("explicit split dates required")
        if a.normalized and not (a.jra or a.nar):
            rows=json.loads(a.normalized.read_text())
        elif a.jra and a.nar and not a.normalized:
            rows=[normalize(r,l) for l,f in (("JRA",a.jra),("NAR",a.nar))
                  for r in json.loads(f.read_text()) if r and r[0]!="race_id"]
        else:
            p.error("use normalized rows OR both ledger files")
        print(json.dumps(holdout(rows,{"JRA":a.jra_split,"NAR":a.nar_split},a.minimum,
                                 require_observed=not a.date_only),ensure_ascii=False,sort_keys=True))
