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

def career_podium_rate(horse):
    """Observed card W/S/T/other counts. Zero starts and absent fields are unknown."""
    m = re.search(r"\((\d+)\.(\d+)\.(\d+)\.(\d+)\)", horse.get("horse_cell_text", ""))
    if not m:
        return None
    n = tuple(map(int, m.groups()))
    return Fraction(sum(n[:3]), sum(n)) if sum(n) else None


def recent_podium_rate(horse, observed):
    """At least two distinct dated numeric runs strictly before observation day."""
    pattern = re.compile(r"^\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s+.*?\s+(\d+)着\s+(\d+)頭")
    ranks, days = [], set()
    for raw in horse.get("past_runs_text", {}).values():
        m = pattern.match(raw)
        if not m:
            continue
        y, mo, d, rank, size = map(int, m.groups())
        try:
            day = date(y, mo, d)
        except ValueError:
            continue
        if day >= observed.astimezone(JST).date() or day in days or not 1 <= rank <= size:
            continue
        days.add(day)
        ranks.append(rank)
    return Fraction(sum(r <= 3 for r in ranks), len(ranks)) if len(ranks) >= 2 else None


def common_career_recent_audited(cards, results, *, from_date=None, through_date=None):
    """Convert audited JRA rows for the common evaluator; no receipt promotion.

    Experimental equal weights are explicit. Only aggregate results leave this
    adapter. Full-field and observed-pool comparisons are kept separate.
    """
    import hashlib
    from research_metrics import join_observed_field, evaluate_timed_batch
    cards = select_period(cards, from_date, through_date)
    reasons, records = Counter(), []
    joined_heads = joined_races = 0
    for key, before in sorted(cards.items()):
        if key not in results:
            reasons["MISSING_RESULT"] += 1
            continue
        after = results[key]
        try:
            for row in (before, after):
                if len(row) != 9 or row[0] != key or hashlib.sha256(row[7].encode()).hexdigest() != row[8]:
                    raise ValueError("ROW_INTEGRITY")
            p, final = json.loads(before[7]), json.loads(after[7])
            card, t = p["card"], p["timing"]
            if (key.startswith("NAR|") or card["race_id"] != key or t["race_id"] != key
                    or final["race"]["レースID"] != key
                    or any(h.get("レースID") != key for h in final["runners"])):
                raise ValueError("RACE_IDENTITY")
            observed = stamp(before[6])
            checked, post = stamp(t["checked_at"]), stamp(t["scheduled_post_at"])
            if (p["usage"] not in ("PRERACE_PRIOR_DAY_ONLY", "PRERACE_SAME_DAY_SCHEDULED_POST")
                    or t["time_gate"] != "PASS_SCHEDULED_POST_ONLY"
                    or stamp(t["observed_completed_at"]) != observed
                    or not stamp(t["observed_started_at"]) <= observed <= checked < post < stamp(after[6])
                    or post.astimezone(JST).date() != date.fromisoformat(key[:10])):
                raise ValueError("TIME_OR_USAGE")
            if len(card["runners"]) != int(before[4]) or len(final["runners"]) != int(after[4]) or int(before[4]) != int(after[4]):
                raise ValueError("FIELD_COUNT")
            features = [{"number": h["horse_number"], "name": h["horse_name"],
                         "horse_id": h.get("horse_id"),
                         "factors": {"career": career_podium_rate(h), "recent": recent_podium_rate(h, observed)}}
                        for h in card["runners"]]
            outcomes = [{"number": h["馬番"], "name": h["馬名"],
                         "horse_id": h.get("馬ID"), "finish": h["着順"]} for h in final["runners"]]
            joined = join_observed_field(features, outcomes)
            joined_races += 1
            joined_heads += len(features)
            if any(v is None for v in joined["outcomes"].values()) or 1 not in joined["outcomes"].values():
                raise ValueError("UNKNOWN_FINISH_OR_WINNER")
            records.append(dict(joined, race_id=key, usage="PRERACE",
                                scheduled_post_at=t["scheduled_post_at"],
                                feature_observed_at=before[6], prediction_cutoff=t["checked_at"],
                                result_observed_at=after[6]))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            # Preserve known categories; suppress raw row values and horse identities.
            code = str(exc)
            reasons[code if code in {"ROW_INTEGRITY", "RACE_IDENTITY", "TIME_OR_USAGE",
                    "FIELD_COUNT", "UNKNOWN_FINISH_OR_WINNER"} else "INVALID_OR_IDENTITY_MISMATCH"] += 1

    def summarize(items):
        checked = evaluate_timed_batch(items, weights={"career": 1, "recent": 1})
        out = checked["evaluation"]
        out["counterexample_count"] = len(out.pop("counterexamples"))
        out["timing_rejected"] = len(checked["rejected"])
        return out
    complete = [r for r in records if all(all(v is not None for v in x.values())
                                          for x in r["factors"].values())]
    return {"usage": "RETROSPECTIVE_TIMED_CARD_REPLAY_ONLY", "card_races": len(cards),
            "joined_races": joined_races, "joined_heads": joined_heads, "exclusions": dict(reasons),
            "observed_pool": summarize(records), "complete_field": summarize(complete),
            "fixed_weight_authorized": False, "actual_prediction_claim": False}


def common_career_recent_replay(card_rows, result_rows, **period):
    from jra_prerace_ledger import audit as audit_cards
    from jra_intake import audit as audit_results
    return common_career_recent_audited(audit_cards(card_rows), audit_results(result_rows), **period)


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
    assert career_podium_rate({"horse_cell_text":"TEST (1.2.0.3)"}) == Fraction(1,2)
    assert career_podium_rate({"horse_cell_text":"TEST (0.0.0.0)"}) is None
    obs = stamp("2026-12-17T12:00:00+09:00")
    sample = {"past_runs_text":{"1":"2026年12月1日 東京 1勝 1着 8頭", "2":"2026年12月2日 東京 1勝 5着 8頭",
                                  "3":"2026年12月17日 東京 1勝 1着 8頭", "4":"2026年12月1日 東京 1勝 1着 8頭"}}
    assert recent_podium_rate(sample, obs) == Fraction(1,2)
    assert recent_podium_rate({"past_runs_text":{"1":"2026年12月1日 東京 1勝 1着 8頭"}}, obs) is None
    import hashlib
    def sealed(obj, n, observed):
        raw = json.dumps(obj)
        return [key,key[:10],"TEST","01",str(n),"",observed,raw,hashlib.sha256(raw.encode()).hexdigest()]
    rr = {"race_id":key,"runners":[dict(horse_number=n,horse_name=nme,horse_id=hid,
                 horse_cell_text="TEST (1.2.0.3)",past_runs_text=sample["past_runs_text"])
                 for n,nme,hid in [(1,"A","a"),(2,"B","b")]]}
    t = {"race_id":key,"observed_started_at":obs.isoformat(),"observed_completed_at":obs.isoformat(),
         "checked_at":obs.isoformat(),"scheduled_post_at":key[:10]+"T12:00:00+09:00",
         "time_gate":"PASS_SCHEDULED_POST_ONLY"}
    a = sealed({"card":rr,"timing":t,"usage":"PRERACE_PRIOR_DAY_ONLY"},2,obs.isoformat())
    b = sealed({"race":{"レースID":key},"runners":[{"レースID":key,"馬番":n,"馬名":name,"馬ID":hid,"着順":str(n)}
                                                for n,name,hid in [(1,"A","a"),(2,"B","b")]]},2,key[:10]+"T13:00:00+09:00")
    v = common_career_recent_audited({key:a},{key:b})
    assert v["joined_heads"] == 2 and v["complete_field"]["compared"] == 1
    assert v["complete_field"]["methods"]["composite"]["winner"] == Fraction(1,2)
    damaged = b.copy(); damaged[8] = "wrong"
    assert common_career_recent_audited({key:a},{key:damaged})["exclusions"] == {"ROW_INTEGRITY":1}
    late = sealed({"card":rr,"timing":t,"usage":"LIMITED_RECEIPT"},2,obs.isoformat())
    assert common_career_recent_audited({key:late},{key:b})["exclusions"] == {"TIME_OR_USAGE":1}
    print("RI3_JRA_RETROSPECTIVE_REPLAY_SELF_TEST_OK")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cards", type=Path)
    p.add_argument("--results", type=Path)
    p.add_argument("--from-date", type=date.fromisoformat)
    p.add_argument("--through-date", type=date.fromisoformat)
    p.add_argument("--common-career-recent", action="store_true")
    args = p.parse_args()
    if args.cards is None and args.results is None and args.from_date is None and args.through_date is None and not args.common_career_recent:
        self_test()
    elif args.cards is None or args.results is None:
        p.error("both private files are required")
    else:
        if args.from_date and args.through_date and args.from_date > args.through_date:
            p.error("from-date must not exceed through-date")
        fn = common_career_recent_replay if args.common_career_recent else replay
        print(json.dumps(fn(json.loads(args.cards.read_text()),json.loads(args.results.read_text()),
                            from_date=args.from_date,through_date=args.through_date),ensure_ascii=False,sort_keys=True,default=str))
