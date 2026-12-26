"""Offline retrospective model replay; not an actual saved forecast or live input.
Pass private Sheets row arrays (including headers). Emit aggregate counts only.
"""
import argparse
import json
import re
import unicodedata
from collections import Counter
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo
from research_metrics import compare_direction, selection_credit
from jra_research_baseline import rank_card
from jra_research_distance import rank_distance
from jra_research_field import rank_field_normalized

JST = ZoneInfo("Asia/Tokyo")
USAGE = "RETROSPECTIVE_CARD_REPLAY_ONLY"
MODELS = {
    "reciprocal_rank": rank_card,
    "distance_25pct": lambda card: rank_distance(card, Fraction(1,4)),
    "field_size_25pct": lambda card: rank_field_normalized(card, Fraction(1,4)),
}
PAIRED_METRICS = ("top1_winner_hits", "top3_winner_hits", "top3_podium_members")
CANDIDATES = tuple(k for k in MODELS if k != "reciprocal_rank")
DATE = re.compile(r"^\s*(\d{4})年(\d{1,2})月(\d{1,2})日")
FINISH = re.compile(r"[1-9][0-9]*")

def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone required")
    return t

def norm(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip()

def date_filtered_card(card, observed, target_day):
    """Discard undated, invalid and subsequent runs; never consult result rows."""
    clean = dict(card, runners=[])
    kept = dropped = 0
    for h in card["runners"]:
        horse = dict(h, past_runs_text={})
        for slot, raw in h.get("past_runs_text", {}).items():
            if not str(raw).strip():
                continue
            m = DATE.match(str(raw))
            try:
                day = date(*map(int, m.groups())) if m else None
            except ValueError:
                day = None
            if day is not None and day < target_day and day <= observed.astimezone(JST).date():
                horse["past_runs_text"][slot] = raw
                kept += 1
            else:
                dropped += 1
        clean["runners"].append(horse)
    return clean, kept, dropped

def outcome(card, final):
    """Use race/number/name; available official IDs must agree. No inferred identity."""
    original = card["runners"]
    runners = final["runners"]
    expected = {int(h["horse_number"]): h for h in original}
    actual = {int(h["馬番"]): h for h in runners}
    if not expected or len(expected) != len(original) or len(actual) != len(runners) or expected.keys() != actual.keys():
        return None
    ranks = {}
    for n, h in expected.items():
        y = actual[n]
        if not norm(h.get("horse_name")) or norm(h["horse_name"]) != norm(y.get("馬名")):
            return None
        a, b = h.get("horse_id"), y.get("馬ID")
        if a and b and str(a) != str(b):
            return None
        place = str(y.get("着順","")).strip()
        ranks[n] = int(place) if FINISH.fullmatch(place) else None
    return ranks

def empty_metrics():
    return dict(evaluated_races=0, known_form_runners=0, declared_runners=0,
                top1_winner_hits=0, top3_winner_hits=0, top3_podium_members=0,
                top3_selection_count=0, actual_podium_members=0, top3_nonfinish_selections=0)

def add_metrics(m, ranking, ranks):
    ordered = [r["horse_number"] for r in ranking]
    selected = ordered[:3]
    winners = {n for n,v in ranks.items() if v == 1}
    podium = {n for n,v in ranks.items() if v is not None and v <= 3}
    m["evaluated_races"] += 1
    m["known_form_runners"] += sum(r["form_score"] is not None for r in ranking)
    m["declared_runners"] += len(ordered)
    m["top1_winner_hits"] += int(selection_credit(ordered[:1], winners))
    m["top3_winner_hits"] += bool(winners.intersection(selected))
    m["top3_podium_members"] += int(selection_credit(selected, podium) * len(selected))
    m["top3_selection_count"] += len(selected)
    m["actual_podium_members"] += len(podium)
    m["top3_nonfinish_selections"] += sum(ranks[n] is None for n in selected)

def empty_pairs():
    return {k:{m:dict(better=0, tied=0, worse=0, gain=0, loss=0)
               for m in PAIRED_METRICS} for k in CANDIDATES}

def add_pairs(pairs, race_metrics):
    """Compare candidates with baseline on the exact same race, not independent totals."""
    baseline = race_metrics["reciprocal_rank"]
    for candidate in CANDIDATES:
        for metric in PAIRED_METRICS:
            delta = race_metrics[candidate][metric] - baseline[metric]
            q = pairs[candidate][metric]
            q[{1: "better", -1: "worse", 0: "tied"}[compare_direction(delta, 0)]] += 1
            q["gain"] += max(delta, 0)
            q["loss"] += max(-delta, 0)

def select_period(cards, from_date=None, through_date=None):
    """Explicit inclusive date window for independent chronological cohorts."""
    if from_date is not None and through_date is not None and from_date > through_date:
        raise ValueError("from_date must not exceed through_date")
    return {k:v for k,v in cards.items()
            if (from_date is None or date.fromisoformat(k[:10]) >= from_date)
            and (through_date is None or date.fromisoformat(k[:10]) <= through_date)}

def replay_audited(cards, results, *, from_date=None, through_date=None):
    """Use existing audited row maps; no sources, Sheets writes or result-informed scores."""
    cards = select_period(cards, from_date, through_date)
    pairs = empty_pairs()
    surface_pairs = {s:empty_pairs() for s in ("TURF","DIRT","OBSTACLE","UNKNOWN")}
    states = Counter(dict.fromkeys(("MISSING_RESULT","IDENTITY_MISMATCH","INVALID_TIME",
                                   "NO_KNOWN_FORM","NO_RANKED_WINNER","EVALUATED"),0))
    metrics = {k: empty_metrics() for k in MODELS}
    surfaces = {s:{k:empty_metrics() for k in MODELS} for s in ("TURF","DIRT","OBSTACLE","UNKNOWN")}
    kept = dropped = 0
    for key, row in sorted(cards.items()):
        if key not in results:
            states["MISSING_RESULT"] += 1
            continue
        raw = json.loads(row[7])
        final_row = results[key]
        timing = raw["timing"]
        observed = stamp(timing["checked_at"])
        post = stamp(timing["scheduled_post_at"])
        if not observed < post < stamp(final_row[6]):
            states["INVALID_TIME"] += 1
            continue
        card, n, d = date_filtered_card(raw["card"], observed, date.fromisoformat(key[:10]))
        kept += n
        dropped += d
        ranked = {name: model(card) for name,model in MODELS.items()}
        if not any(x["form_score"] is not None for x in ranked["reciprocal_rank"]):
            states["NO_KNOWN_FORM"] += 1
            continue
        # Result payload is consumed only after the rankings are frozen.
        ranks = outcome(card, json.loads(final_row[7]))
        if ranks is None:
            states["IDENTITY_MISMATCH"] += 1
            continue
        if 1 not in ranks.values():
            states["NO_RANKED_WINNER"] += 1
            continue
        states["EVALUATED"] += 1
        course = card.get("course_text","")
        surface = ("OBSTACLE" if "障害" in course or ("芝" in course and "ダート" in course)
                   else "TURF" if "芝" in course else "DIRT" if "ダート" in course else "UNKNOWN")
        race_metrics = {}
        for name, ranking in ranked.items():
            one = empty_metrics()
            add_metrics(one, ranking, ranks)
            race_metrics[name] = one
            for target in (metrics[name], surfaces[surface][name]):
                for metric, count in one.items():
                    target[metric] += count
        add_pairs(pairs, race_metrics)
        add_pairs(surface_pairs[surface], race_metrics)
    return {"usage":USAGE,"card_races":len(cards),"race_states":dict(states),
            "dated_form_entries":kept,"excluded_form_entries":dropped,
            "models":metrics,"surfaces":surfaces,
            "paired":pairs,"paired_surfaces":surface_pairs}

def replay(card_rows, result_rows, **period):
    from jra_prerace_ledger import audit as audit_cards
    from jra_intake import audit as audit_results
    return replay_audited(audit_cards(card_rows), audit_results(result_rows), **period)

def self_test():
    key = "2026-12-19-TEST-01"
    card = {"course_text":"コース:1,400メートル(ダート・左)","runners":[
        {"horse_number":1,"horse_name":"A","horse_id":"a","past_runs_text":{
            "1":"2026年12月1日 2着 12頭 1400ダ 良","2":"2026年12月19日 1着 12頭 1400ダ 良",
            "3":"unknown 1着 12頭","4":"2026年12月18日 1着 12頭 1400芝 良"}},
        {"horse_number":2,"horse_name":"B","horse_id":"b","past_runs_text":{"1":"2026年12月1日 6着 8頭 1400ダ 良"}},
        {"horse_number":3,"horse_name":"C","horse_id":"c","past_runs_text":{}},
        {"horse_number":4,"horse_name":"D","horse_id":"d","past_runs_text":{"1":"2026年12月1日 8着 12頭 1400ダ 良"}}]}
    timing = {"checked_at":"2026-12-17T12:00:00+09:00","scheduled_post_at":"2026-12-19T12:00:00+09:00"}
    def row(payload, observed):
        return [key,"2026-12-19","","","4","",observed,json.dumps(payload),"hash"]
    before = row({"card":card,"timing":timing},timing["checked_at"])
    final = {"runners":[{"馬番":n,"馬名":name,"馬ID":hid,"着順":rank} for n,name,hid,rank in
                         [(1,"A","a","1"),(2,"B","b","2"),(3,"C","c","2"),(4,"D","d","取消")]]}
    after = row(final,"2026-12-19T15:00:00+09:00")
    r = replay_audited({key:before},{key:after})
    assert r["race_states"]["EVALUATED"] == 1 and r["excluded_form_entries"] == 3
    assert all(v["top1_winner_hits"] == 1 and v["actual_podium_members"] == 3 and v["known_form_runners"] == 3 
               for v in r["models"].values())
    assert r["surfaces"]["DIRT"]["reciprocal_rank"]["evaluated_races"] == 1
    assert replay_audited({key:before},{})["race_states"]["MISSING_RESULT"] == 1
    early = after.copy(); early[6] = timing["checked_at"]
    assert replay_audited({key:before},{key:early})["race_states"]["INVALID_TIME"] == 1
    final["runners"][0]["馬ID"] = "wrong"
    assert replay_audited({key:before},{key:row(final,after[6])})["race_states"]["IDENTITY_MISMATCH"] == 1
    final["runners"][0]["馬ID"] = ""
    assert replay_audited({key:before},{key:row(final,after[6])})["race_states"]["EVALUATED"] == 1
    for h in card["runners"]: h["past_runs_text"] = {}
    assert replay_audited({key:row({"card":card,"timing":timing},before[6])},{key:after})["race_states"]["NO_KNOWN_FORM"] == 1
    assert replay_audited({}, {})["card_races"] == 0
    assert r["paired"]["distance_25pct"]["top1_winner_hits"] == dict(better=0,tied=1,worse=0,gain=0,loss=0)
    pairs = empty_pairs()
    baseline = dict(top1_winner_hits=0,top3_winner_hits=1,top3_podium_members=1)
    candidate = dict(top1_winner_hits=1,top3_winner_hits=1,top3_podium_members=3)
    add_pairs(pairs, {"reciprocal_rank":baseline,"distance_25pct":candidate,"field_size_25pct":baseline})
    add_pairs(pairs, {"reciprocal_rank":candidate,"distance_25pct":baseline,"field_size_25pct":candidate})
    assert pairs["distance_25pct"]["top3_podium_members"] == dict(better=1,tied=0,worse=1,gain=2,loss=2)
    assert pairs["distance_25pct"]["top1_winner_hits"] == dict(better=1,tied=0,worse=1,gain=1,loss=1)
    assert pairs["distance_25pct"]["top3_winner_hits"]["tied"] == 2
    assert select_period({key:before}, date(2026,12,20)) == {}
    assert select_period({key:before}, through_date=date(2026,12,19)) == {key:before}
    assert replay_audited({key:before},{key:after},from_date=date(2026,12,20))["card_races"] == 0
    try:
        select_period({}, date(2026,12,20), date(2026,12,19))
    except ValueError:
        pass
    else:
        raise AssertionError("inverted dates accepted")
    print("RI3_JRA_RETROSPECTIVE_REPLAY_SELF_TEST_OK")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cards", type=Path)
    p.add_argument("--results", type=Path)
    p.add_argument("--from-date", type=date.fromisoformat)
    p.add_argument("--through-date", type=date.fromisoformat)
    args = p.parse_args()
    if args.cards is None and args.results is None and args.from_date is None and args.through_date is None:
        self_test()
    elif args.cards is None or args.results is None:
        p.error("both private files are required")
    else:
        if args.from_date and args.through_date and args.from_date > args.through_date:
            p.error("from-date must not exceed through-date")
        print(json.dumps(replay(json.loads(args.cards.read_text()),json.loads(args.results.read_text()),
                                from_date=args.from_date,through_date=args.through_date),ensure_ascii=False,sort_keys=True))
