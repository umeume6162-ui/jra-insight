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


def evaluate_snapshot_history(cards, results):
    """Historical card-by-card exact-ID coverage and same-pool score comparison.

    Each card uses its recorded check time; never a later result observation or
    later ID enrichment. Comparisons are retrospective, not original forecasts.
    No historical result is used as the current race's scoring input.
    """
    from fractions import Fraction
    from research_metrics import evaluate_observed_scores, complete_score_pool
    from jra_research_replay import career_podium_rate, recent_podium_rate, outcome
    counters = Counter()
    by_date = {}
    by_pool = {}
    for label in ("any_history", "two_history"):
        by_pool[label] = {"compared_races": 0, "pool_runners": 0,
                          "winner_in_pool": 0, "models": {
                              k: {"winner_credit": Fraction(0), "podium_credit": Fraction(0)}
                              for k in ("career", "recent", "ledger", "equal_mean")}}
    for key, row in sorted(cards.items()):
        p = json.loads(row[7])
        card, t = p["card"], p["timing"]
        check, post = stamp(t["checked_at"]), stamp(t["scheduled_post_at"])
        if not stamp(row[6]) <= check < post:
            raise ValueError("invalid snapshot boundary")
        ctx = build_verified({key:row}, results, t["checked_at"])
        if ctx["available_cards"] != 1:
            raise ValueError("snapshot unavailable")
        ctx = ctx["races"][0]
        day = by_date.setdefault(row[1], Counter())
        factors = {}
        numeric_counts = {}
        for horse, detail in zip(card["runners"], ctx["horses"], strict=True):
            n = int(horse["horse_number"])
            if n != int(detail["horse_number"]):
                raise ValueError("snapshot runner identity mismatch")
            h = detail["history_context"]
            numeric = h["numeric_finishes"]
            numeric_counts[n] = numeric
            factors[n] = {"career":career_podium_rate(horse),
                          "recent":recent_podium_rate(horse, stamp(row[6])),
                          "ledger":Fraction(h["top3_finishes"], numeric) if numeric else None}
            for group in (counters, day):
                group["runners"] += 1
                group["official_id_runners"] += bool(horse.get("horse_id"))
                group["history_matched"] += bool(h["history_runs"])
                group["history_runs"] += h["history_runs"]
                group["numeric_history"] += numeric > 0
                group["two_numeric_history"] += numeric >= 2
                group["same_surface_distance"] += bool(h["same_surface_distance_runs"])
                group["same_track_surface_distance"] += bool(h["same_track_surface_distance_runs"])
        for group in (counters, day):
            group["cards"] += 1
        if key not in results:
            counters["missing_result"] += 1
            continue
        row_after = results[key]
        ranks = outcome(card, json.loads(row_after[7]))
        if ranks is None or stamp(row_after[6]) <= post:
            counters["identity_or_time_mismatch"] += 1
            continue
        counters["joined_result"] += 1
        if any(v is None for v in ranks.values()) or 1 not in ranks.values():
            counters["unknown_finish_or_winner"] += 1
            continue
        pool = complete_score_pool(factors, ("career", "recent", "ledger"))
        for label, target in by_pool.items():
            selected = {n:f for n,f in pool.items()
                        if numeric_counts[n] >= (2 if label == "two_history" else 1)}
            if len(selected) < 2:
                continue
            target["compared_races"] += 1
            target["pool_runners"] += len(selected)
            target["winner_in_pool"] += any(ranks[n] == 1 for n in selected)
            for name, aggregate in target["models"].items():
                scores = {n:None for n in ranks}
                for n, vals in selected.items():
                    scores[n] = (sum(vals.values(), Fraction(0))/3
                                 if name == "equal_mean" else vals[name])
                metric = evaluate_observed_scores(scores, ranks)
                aggregate["winner_credit"] += metric["winner_credit"]
                aggregate["podium_credit"] += metric["podium_credit"]
    return {"usage":"RETROSPECTIVE_HISTORY_SNAPSHOT_REPLAY_ONLY",
            "counts":dict(counters), "by_date":{k:dict(v) for k,v in by_date.items()},
            "pools":by_pool, "fixed_weight_authorized":False, "actual_prediction_claim":False}


def snapshot_replay(card_rows, result_rows):
    return evaluate_snapshot_history(audit_cards(card_rows), audit_results(result_rows))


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
    from copy import deepcopy
    replay_card = deepcopy(card)
    for i, h in enumerate(replay_card["runners"]):
        h["horse_name"] = "A" if i == 0 else "B"
        h["horse_cell_text"] = "(1.1.1.1)" if i == 0 else "(0.0.0.4)"
        h["past_runs_text"] = {"a":"2026年12月20日 東京 1着 10頭" if i == 0 else "2026年12月20日 東京 8着 10頭",
                               "b":"2026年12月19日 東京 2着 10頭" if i == 0 else "2026年12月19日 東京 7着 10頭"}
    replay_row = r.copy()
    replay_row[7] = json.dumps({"card":replay_card,"timing":{"checked_at":obs,"scheduled_post_at":post}})
    old = results[0].copy()
    old_obj = json.loads(old[7])
    old_obj["runners"].append({"馬ID":"2024100002","馬番":2,"着順":"5"})
    old[7] = json.dumps(old_obj)
    late = results[1].copy()
    final = result("2026-12-27","2026-12-27T16:00:00+09:00")
    final_obj = json.loads(final[7])
    final_obj["runners"] = [{"馬ID":"2024100001","馬番":1,"馬名":"A","着順":"1"},
                            {"馬ID":"2024100002","馬番":2,"馬名":"B","着順":"2"}]
    final[7] = json.dumps(final_obj)
    eval_rows = {x[0]:x for x in (old, late, final)}
    replay = evaluate_snapshot_history({race:replay_row},eval_rows)
    assert replay["counts"]["history_runs"] == 2 and replay["counts"]["joined_result"] == 1
    assert replay["counts"]["two_numeric_history"] == 0
    assert replay["pools"]["any_history"]["compared_races"] == 1
    assert replay["pools"]["any_history"]["pool_runners"] == 2
    assert replay["pools"]["any_history"]["models"]["ledger"]["winner_credit"] == 1
    assert replay["pools"]["two_history"]["compared_races"] == 0
    assert not replay["actual_prediction_claim"]
    pending = evaluate_snapshot_history({race:replay_row},{old[0]:old})
    assert pending["counts"]["missing_result"] == 1 and pending["pools"]["any_history"]["compared_races"] == 0
    print("history context and snapshot replay checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cards",type=Path);p.add_argument("--results",type=Path);p.add_argument("--as-of")
    p.add_argument("--private-horse-context",action="store_true")
    p.add_argument("--snapshot-replay",action="store_true")
    a=p.parse_args()
    if a.snapshot_replay:
        if not a.cards or not a.results or a.as_of or a.private_horse_context:
            p.error("snapshot replay requires cards and results only")
        print(json.dumps(snapshot_replay(json.loads(a.cards.read_text()),json.loads(a.results.read_text())),ensure_ascii=False,default=str))
    elif not any((a.cards,a.results,a.as_of)):
        self_test()
    elif not all((a.cards,a.results,a.as_of)):
        p.error("cards, results and as-of required together")
    else:
        out=build_context(json.loads(a.cards.read_text()),json.loads(a.results.read_text()),a.as_of)
        print(json.dumps(out if a.private_horse_context else aggregate_only(out),ensure_ascii=False))
