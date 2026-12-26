"""Build private, non-scoring history context for current JRA prerace cards.

Uses the existing official ledger audit and exact-ID history index. Card-
snapshot evidence and newly available pre-decision evidence remain distinct.
No ranking or previously frozen forecast is changed. No fetches or writes.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
import unicodedata
from jra_intake import audit as audit_results
from jra_prerace_ledger import audit as audit_cards
from jra_research_history import _index


def stamp(value):
    t=datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone required")
    return t


def integer(value):
    s=unicodedata.normalize("NFKC",str(value or "")).strip()
    return int(s) if re.fullmatch(r"[1-9][0-9]*",s) else None


def course(card):
    """Explicit card course only, not a guessed going or route."""
    text=unicodedata.normalize("NFKC",card.get("course_text",""))
    m=re.search(r"([0-9,]+)メートル\s*\(([^)]+)\)",text)
    if not m:
        return None,None
    dist=integer(m[1].replace(",",""))
    part=m[2]
    if card.get("race_name","").startswith("障害") or "→" in part:
        surface="障害" if card.get("race_name","").startswith("障害") else None
    elif part.startswith("芝"):
        surface="芝"
    elif part.startswith("ダート"):
        surface="ダート"
    else:
        surface=None
    return surface,dist


def history_summary(entries, race_meta, card, old_keys):
    surface,dist=course(card)
    out=[]
    for e in entries:
        meta=race_meta[e["race_id"]]
        runner=e["runner"]
        historical_surface=meta.get("芝ダート障害")
        historical_dist=integer(meta.get("距離m"))
        track_match=bool(card.get("track") and card["track"]==meta.get("競馬場"))
        distance_surface_match=(surface is not None and dist is not None
                                and surface==historical_surface and dist==historical_dist)
        out.append({"race_id":e["race_id"],"race_date":e["race_date"],
                    "observed_at":e["observed_at"],"source_sha256":e["source_sha256"],
                    "source_origin":e["source_origin"],"identity_enriched":e["identity_enriched"],
                    "track":meta.get("競馬場"),"surface":historical_surface,
                    "distance_m":historical_dist,"going":meta.get("馬場状態"),
                    "class":meta.get("クラス"),"finish":runner.get("着順"),
                    "numeric_finish":integer(runner.get("着順")),
                    "same_track":track_match,"same_surface_distance":distance_surface_match,
                    "same_track_surface_distance":track_match and distance_surface_match,
                    "available_at_card_snapshot":e["race_id"] in old_keys})
    numeric=[x["numeric_finish"] for x in out if x["numeric_finish"] is not None]
    same=[x for x in out if x["same_track_surface_distance"]]
    same_numeric=[x["numeric_finish"] for x in same if x["numeric_finish"] is not None]
    return {"history_runs":len(out),"numeric_finishes":len(numeric),
            "top3_finishes":sum(x<=3 for x in numeric),
            "top3_rate":sum(x<=3 for x in numeric)/len(numeric) if numeric else None,
            "same_surface_distance_runs":sum(x["same_surface_distance"] for x in out),
            "same_track_surface_distance_runs":len(same),
            "same_track_surface_distance_numeric_finishes":len(same_numeric),
            "same_track_surface_distance_top3":sum(x<=3 for x in same_numeric),
            "new_after_card_runs":sum(not x["available_at_card_snapshot"] for x in out),
            "latest":out[0] if out else None,"history":out}


def build_verified(cards, results, as_of):
    decision=stamp(as_of)
    race_meta={key:json.loads(row[7])["race"] for key,row in results.items()}
    counters=Counter(); report=[]; cache={}
    def indexed(cutoff,day):
        key=(cutoff,day)
        if key not in cache:
            cache[key]=_index(results,cutoff,day)
        return cache[key]
    for key,row in sorted(cards.items()):
        obj=json.loads(row[7]); card=obj["card"]; t=obj["timing"]
        observed=stamp(t["checked_at"]); post=stamp(t["scheduled_post_at"])
        if observed>decision:
            counters["not_yet_observed_cards"]+=1;continue
        if decision>=post:
            counters["already_posted_cards"]+=1;continue
        earlier=indexed(observed,row[1]); available=indexed(decision,row[1])
        surface,dist=course(card); horses=[]
        for h in card["runners"]:
            horse_id=h.get("horse_id")
            contemporaneous=earlier.get(horse_id,[])
            recent=available.get(horse_id,[])
            context=history_summary(recent,race_meta,card,{e["race_id"] for e in contemporaneous})
            horses.append({"horse_number":h["horse_number"],"card_snapshot_runs":len(contemporaneous),
                           "history_context":context})
            counters["runner_rows"]+=1
            counters["card_snapshot_matched_runners"]+=bool(contemporaneous)
            counters["decision_matched_runners"]+=bool(recent)
            counters["card_snapshot_runs"]+=len(contemporaneous)
            counters["decision_history_runs"]+=len(recent)
            counters["new_after_card_runs"]+=context["new_after_card_runs"]
            counters["same_surface_distance_runners"]+=bool(context["same_surface_distance_runs"])
            counters["same_track_surface_distance_runners"]+=bool(context["same_track_surface_distance_runs"])
            counters["same_track_surface_distance_runs"]+=context["same_track_surface_distance_runs"]
        report.append({"race_id":key,"card_source_sha256":row[8],"card_observed_at":row[6],
                       "scheduled_post_at":t["scheduled_post_at"],"decision_at":as_of,
                       "track":card.get("track"),"surface":surface,"distance_m":dist,
                       "runner_rows":len(horses),"matched_runners":sum(bool(h["history_context"]["history_runs"]) for h in horses),
                       "history_runs":sum(h["history_context"]["history_runs"] for h in horses),
                       "same_track_surface_distance_runners":sum(bool(h["history_context"]["same_track_surface_distance_runs"]) for h in horses),
                       "horses":horses})
    return {"usage":"PRIVATE_HISTORY_CONTEXT_ONLY","as_of":as_of,
            "source_result_races":len(results),"source_result_runner_rows":sum(int(r[4]) for r in results.values()),
            "source_cards":len(cards),"available_cards":len(report),"counts":dict(counters),
            "races":report,"fixed_weight_authorized":False,
            "note":"Partial ledger history is not complete lifetime form. No matches do not imply no previous starts. Use explicit result provenance and timestamps; no past frozen prediction was updated."}


def build_context(card_rows,result_rows,as_of):
    return build_verified(audit_cards(card_rows),audit_results(result_rows),as_of)


def aggregate_only(context):
    """No horse-level evidence in default CLI output, only race totals."""
    return dict(context,races=[{k:v for k,v in r.items() if k!="horses"} for r in context["races"]])


def self_test():
    race="2026-12-27-TEST-01"
    def result(day,observed,finish="2",distance="2000",enriched=False):
        key=day+"-TEST-01"
        m={"RI3_origin":"official_result","競馬場":"TEST","芝ダート障害":"芝","距離m":distance}
        if enriched:
            m["RI3_horse_id_enrichment"]={"filled_numbers":[1],"observed_at":"2026-12-26T20:00:00+09:00","original_payload_sha256":"b"*64}
        return [key,day,"TEST","1","1","",observed,json.dumps({"race":m,"runners":[{"馬ID":"2024100001","馬番":1,"着順":finish}]}),"a"*64]
    card={"race_id":race,"track":"TEST","course_text":"コース:2,000メートル(芝・右)","race_name":"試験",
          "runners":[{"horse_number":1,"horse_id":"2024100001"},{"horse_number":2,"horse_id":"2024100002"}]}
    obs="2026-12-26T10:00:00+09:00";post="2026-12-27T15:00:00+09:00"
    r=[race,"2026-12-27","TEST","1","2","",obs,json.dumps({"card":card,"timing":{"checked_at":obs,"scheduled_post_at":post}}),"c"*64]
    results=[result("2026-12-20","2026-12-20T18:00:00+09:00"),
             result("2026-12-21","2026-12-26T12:00:00+09:00",finish="4",distance="1800"),
             result("2026-12-22","2026-12-26T21:00:00+09:00"),
             result("2026-12-23","2026-12-23T18:00:00+09:00",enriched=True)]
    out=build_verified({race:r},{x[0]:x for x in results},"2026-12-26T19:00:00+09:00")
    h=out["races"][0]["horses"][0]; c=h["history_context"]
    assert h["card_snapshot_runs"]==1 and c["history_runs"]==2 and c["new_after_card_runs"]==1
    assert c["top3_rate"]==0.5 and c["same_track_surface_distance_runs"]==1
    assert c["latest"]["available_at_card_snapshot"] is False
    assert out["races"][0]["horses"][1]["history_context"]["top3_rate"] is None
    assert "horses" not in aggregate_only(out)["races"][0]
    assert build_verified({race:r},{},post)["available_cards"]==0
    assert course({"race_name":"障害3歳以上","course_text":"コース:2,970メートル(芝→ダート)"})==("障害",2970)
    assert not out["fixed_weight_authorized"]
    print("history context: 8 checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cards",type=Path);p.add_argument("--results",type=Path);p.add_argument("--as-of")
    p.add_argument("--private-horse-context",action="store_true")
    a=p.parse_args()
    if not any((a.cards,a.results,a.as_of)):
        self_test()
    elif not all((a.cards,a.results,a.as_of)):
        p.error("cards, results and as-of required together")
    else:
        out=build_context(json.loads(a.cards.read_text()),json.loads(a.results.read_text()),a.as_of)
        print(json.dumps(out if a.private_horse_context else aggregate_only(out),ensure_ascii=False))
