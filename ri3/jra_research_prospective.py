"""Evaluate pre-registered JRA research rankings without reranking or writing data.

Input: frozen JSON from the private research ledger, current official card and
result row arrays including headers. Output: aggregate metrics only.
This is a research experiment, not a total-model forecast or betting record.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from jra_research_replay import (
    MODELS, stamp, outcome, empty_metrics, add_metrics, empty_pairs, add_pairs,
)

SCHEMA = "RI3_JRA_PROSPECTIVE_RESEARCH_V1"
USAGE = "PROSPECTIVE_BASELINE_EXPERIMENT_ONLY"
SURFACES = ("TURF", "DIRT", "OBSTACLE", "UNKNOWN")


def index_rows(rows):
    out = {}
    for row in rows:
        if not row or row[0] == "race_id":
            continue
        if len(row) != 9 or row[0] in out:
            raise ValueError("invalid or duplicate ledger row")
        out[row[0]] = row
    return out


def checked_payload(row):
    if not isinstance(row[7], str) or hashlib.sha256(row[7].encode()).hexdigest() != row[8]:
        raise ValueError("payload hash mismatch")
    return json.loads(row[7])


def evaluate(frozen, card_rows, result_rows):
    if frozen.get("schema") != SCHEMA or frozen.get("usage") != USAGE or frozen.get("outcome_accessed") is not False:
        raise ValueError("invalid prospective experiment schema")
    if set(frozen.get("methods", [])) != set(MODELS) or frozen.get("candidate_weight") != "1/4":
        raise ValueError("unexpected model specification")
    frozen_at = stamp(frozen["frozen_at"])
    cards, results = index_rows(card_rows), index_rows(result_rows)
    states = Counter(dict.fromkeys(("NO_KNOWN_FORM", "MISSING_CARD", "CARD_CHANGED",
                                    "MISSING_RESULT", "INVALID_TIME", "IDENTITY_MISMATCH",
                                    "NO_RANKED_WINNER", "EVALUATED"), 0))
    metrics = {name:empty_metrics() for name in MODELS}
    surfaces = {s:{name:empty_metrics() for name in MODELS} for s in SURFACES}
    pairs, surface_pairs = empty_pairs(), {s:empty_pairs() for s in SURFACES}
    seen = set()
    for record in frozen["races"]:
        key, count = record["race_id"], record["declared"]
        if key in seen or not isinstance(count,int) or isinstance(count,bool) or not 1 <= count <= 24:
            raise ValueError("duplicate race or invalid field size")
        seen.add(key)
        if key[:10] != frozen["date"] or record["surface"] not in SURFACES:
            raise ValueError("race period or surface mismatch")
        observed, post = stamp(record["observed"]), stamp(record["post"])
        if not observed <= frozen_at < post:
            raise ValueError("ranking was not frozen before post")
        known = record["known_form"]
        unknown = record["unknown_form_numbers"]
        numbers = set(range(1,count+1))
        if not isinstance(known,int) or len(set(unknown)) != len(unknown) or not set(unknown)<=numbers or known != count-len(unknown):
            raise ValueError("invalid known/missing form accounting")
        if record["state"] == "NO_KNOWN_FORM":
            if known or record.get("rankings"):
                raise ValueError("invalid no-form record")
            states["NO_KNOWN_FORM"] += 1
            continue
        if record["state"] != "FROZEN" or not known or set(record["rankings"]) != set(MODELS):
            raise ValueError("incomplete frozen rankings")
        for ranking in record["rankings"].values():
            if len(ranking)!=count or set(ranking)!=numbers:
                raise ValueError("ranking is not a complete permutation")
        if key not in cards:
            states["MISSING_CARD"] += 1
            continue
        card_row = cards[key]
        try:
            raw = checked_payload(card_row)
            card, timing = raw["card"], raw["timing"]
            if (card_row[8]!=record["payload_sha256"] or stamp(card_row[6])!=observed
                    or card["race_id"]!=key or timing["race_id"]!=key
                    or timing["time_gate"]!="PASS_SCHEDULED_POST_ONLY"
                    or not raw["usage"].startswith("PRERACE_")
                    or stamp(timing["observed_completed_at"])!=observed
                    or stamp(timing["scheduled_post_at"])!=post):
                raise ValueError("card identity")
        except (ValueError,KeyError,TypeError):
            states["CARD_CHANGED"] += 1
            continue
        if key not in results:
            states["MISSING_RESULT"] += 1
            continue
        final_row=results[key]
        try:
            if stamp(final_row[6])<=post:
                states["INVALID_TIME"]+=1
                continue
            final=checked_payload(final_row)
            if final["race"]["レースID"]!=key or final["race"]["開催日"]!=frozen["date"]:
                raise ValueError("result identity")
            ranks=outcome(card,final)
        except (ValueError,KeyError,TypeError):
            ranks=None
        if ranks is None or set(ranks)!=numbers:
            states["IDENTITY_MISMATCH"]+=1
            continue
        if 1 not in ranks.values():
            states["NO_RANKED_WINNER"]+=1
            continue
        states["EVALUATED"]+=1
        one={}
        surface=record["surface"]
        for name, order in record["rankings"].items():
            # Only the frozen order is read; current model functions are never called.
            ranking=[{"horse_number":n,"form_score":None if n in unknown else True} for n in order]
            m=empty_metrics()
            add_metrics(m,ranking,ranks)
            one[name]=m
            for target in (metrics[name],surfaces[surface][name]):
                for k,v in m.items():
                    target[k]+=v
        add_pairs(pairs,one)
        add_pairs(surface_pairs[surface],one)
    if len(seen)!=frozen["totals"]["target_races"]:
        raise ValueError("frozen target count mismatch")
    return {"usage":"PROSPECTIVE_FROZEN_RESEARCH_EVALUATION_ONLY",
            "frozen_at":frozen["frozen_at"],"date":frozen["date"],
            "race_states":dict(states),"models":metrics,"surfaces":surfaces,
            "paired":pairs,"paired_surfaces":surface_pairs}


def self_test():
    day="2026-12-26";key=day+"-TEST-01"
    observed=day+"T07:00:00+09:00";post=day+"T12:00:00+09:00";now=day+"T08:00:00+09:00"
    runners=[{"horse_number":n,"horse_name":str(n),"horse_id":str(n)} for n in range(1,5)]
    card={"usage":"PRERACE_FIXTURE","card":{"race_id":key,"runners":runners},"timing":{"race_id":key,"time_gate":"PASS_SCHEDULED_POST_ONLY","observed_completed_at":observed,"scheduled_post_at":post}}
    def row(payload,at):
        s=json.dumps(payload)
        return [key,day,"TEST","01","4","",at,s,hashlib.sha256(s.encode()).hexdigest()]
    before=row(card,observed)
    result={"race":{"レースID":key,"開催日":day},"runners":[{"馬番":n,"馬名":str(n),"馬ID":str(n),"着順":str(n)} for n in range(1,5)]}
    after=row(result,day+"T13:00:00+09:00")
    rec={"race_id":key,"state":"FROZEN","declared":4,"known_form":3,"unknown_form_numbers":[4],"surface":"TURF","post":post,"observed":observed,"payload_sha256":before[8],"rankings":{"reciprocal_rank":[1,2,3,4],"distance_25pct":[2,1,3,4],"field_size_25pct":[1,4,2,3]}}
    frozen={"schema":SCHEMA,"usage":USAGE,"outcome_accessed":False,"candidate_weight":"1/4","methods":list(MODELS),"frozen_at":now,"date":day,"totals":{"target_races":1},"races":[rec]}
    r=evaluate(frozen,[before],[after])
    assert r["race_states"]["EVALUATED"]==1
    assert r["models"]["reciprocal_rank"]["top1_winner_hits"]==1
    assert r["models"]["distance_25pct"]["top1_winner_hits"]==0
    assert r["models"]["field_size_25pct"]["top3_podium_members"]==2
    assert r["paired"]["distance_25pct"]["top1_winner_hits"]["worse"]==1
    assert evaluate(frozen,[before],[])["race_states"]["MISSING_RESULT"]==1
    assert evaluate(frozen,[],[after])["race_states"]["MISSING_CARD"]==1
    assert evaluate(frozen,[before],[row(result,observed)])["race_states"]["INVALID_TIME"]==1
    changed=before.copy();changed[8]="wrong"
    assert evaluate(frozen,[changed],[after])["race_states"]["CARD_CHANGED"]==1
    result["runners"][0]["馬ID"]="wrong"
    assert evaluate(frozen,[before],[row(result,day+"T13:00:00+09:00")])["race_states"]["IDENTITY_MISMATCH"]==1
    for invalid in (dict(frozen,frozen_at=post),dict(frozen,races=[dict(rec,rankings={**rec["rankings"],"reciprocal_rank":[1,1,2,3]})])):
        try:
            evaluate(invalid,[before],[after])
            raise AssertionError("invalid prospective record accepted")
        except ValueError:
            pass
    print("RI3_JRA_PROSPECTIVE_EVALUATION_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ("frozen","cards","results"):
        p.add_argument("--"+flag,type=Path)
    a=p.parse_args()
    if not any((a.frozen,a.cards,a.results)):
        self_test()
    elif not all((a.frozen,a.cards,a.results)):
        p.error("frozen, cards and results files are all required")
    else:
        print(json.dumps(evaluate(*(json.loads(x.read_text()) for x in (a.frozen,a.cards,a.results))),ensure_ascii=False,sort_keys=True))
