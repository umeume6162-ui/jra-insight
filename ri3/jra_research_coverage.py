"""Read-only field coverage for RI3 pre-race research sources, not a new intake gate.

Input: official ledger row arrays. Report raw field availability by research
usage and discipline. No ranking, model promotion, forecast-feature approval,
network requests or writes. A nonempty field is not validation of that value.
"""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

PEDIGREE = re.compile(r"父[:：]\s*(.+?)\s+母[:：]\s*(.+?)\s*\(母の父[:：]\s*([^()]+)\)\s*$")
NAR_FIELDS = {"pedigree_sire": "父馬名", "pedigree_dam": "母馬名",
              "pedigree_damsire": "母父馬名", "jockey": "騎手名",
              "trainer": "調教師", "breeder": "生産牧場名",
              "declared_weight": "負担重量", "bodyweight": "馬体重",
              "career_record": "全成績", "distance_record": "うち当距離成績",
              "track_record": "当競馬場成績", "jockey_record": "騎手成績"}
JRA_FIELDS = ("horse_id", "frame", "past_run_text", "explicit_pedigree",
              "jockey_weight_text")
NAR_NAMES = tuple(NAR_FIELDS)


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("timezone is required")
    return dt


def present(value):
    return value is not None and str(value).strip() not in ("", "-", "--", "未定", "不明")


def checked(row):
    if len(row) != 9 or not isinstance(row[7], str):
        raise ValueError("invalid shape")
    if hashlib.sha256(row[7].encode()).hexdigest() != row[8]:
        raise ValueError("payload mismatch")
    return json.loads(row[7])


def jra_flags(horse):
    past = horse.get("past_runs_text") or {}
    return {"horse_id": present(horse.get("horse_id")),
            "frame": present(horse.get("frame")),
            "past_run_text": any(present(v) for v in past.values()),
            "explicit_pedigree": bool(PEDIGREE.search(horse.get("horse_cell_text", ""))),
            "jockey_weight_text": present(horse.get("jockey_cell_text"))}


def nar_flags(horse):
    return {key: present(horse.get(field)) for key, field in NAR_FIELDS.items()}


def coverage(jra_rows, nar_rows, as_of):
    cutoff = stamp(as_of)
    buckets = {}
    statuses = Counter()
    for league, rows in (("JRA", jra_rows), ("NAR", nar_rows)):
        candidates = [r for r in rows if r and r[0] != "race_id"]
        ids = Counter(r[0] for r in candidates)
        for row in candidates:
            key = row[0]
            if ids[key] != 1:
                statuses[league + "_duplicate_rows"] += 1
                continue
            try:
                p = checked(row)
                if league == "JRA":
                    card, timing = p["card"], p["timing"]
                    if card["race_id"] != key or timing["race_id"] != key:
                        raise ValueError("identity mismatch")
                    observed = stamp(row[6])
                    post = stamp(timing["scheduled_post_at"])
                    checked_at = stamp(timing["checked_at"])
                    if (timing["time_gate"] != "PASS_SCHEDULED_POST_ONLY" or
                        not p["usage"].startswith("PRERACE_") or
                        observed != stamp(timing["observed_completed_at"]) or
                        not observed <= checked_at < post):
                        usage = "TIMING_UNCONFIRMED"
                    elif cutoff < checked_at:
                        usage = "NOT_YET_OBSERVED_AT_CUTOFF"
                    elif cutoff >= post:
                        usage = "HISTORICAL_CARD"
                    else:
                        usage = "AVAILABLE_PRERACE_CARD"
                    group = league + "_" + usage
                    runners = card["runners"]
                    flagger, names = jra_flags, JRA_FIELDS
                else:
                    if p["race_id"] != key:
                        raise ValueError("identity mismatch")
                    capture = p["capture"]["payload"]
                    if capture.get("race_id") not in (None, key):
                        raise ValueError("capture identity mismatch")
                    discipline = "BANEI" if capture.get("banei") is True else "ORDINARY_OR_UNKNOWN"
                    if (p.get("research_eligible") is True and
                        p.get("direct_provider_acquisition_proven") is True and
                        capture.get("prerace_observation_proven") is True and
                        capture.get("result_fields_present") is False and
                        capture.get("roster_complete") is True):
                        usage = "TIMING_ADAPTER_REQUIRED"
                    else:
                        usage = "LIMITED_RECEIPT_RETROSPECTIVE"
                    group = league + "_" + usage + "_" + discipline
                    runners = capture["runners"]
                    flagger, names = nar_flags, NAR_NAMES
                if len(runners) != int(row[4]):
                    raise ValueError("roster count mismatch")
                counts = Counter(dict.fromkeys(names, 0))
                for horse in runners:
                    counts.update(k for k, yes in flagger(horse).items() if yes)
                bucket = buckets.setdefault(group, {"races": 0, "runner_rows": 0,
                                                    "raw_field_present": Counter(dict.fromkeys(names, 0))})
                bucket["races"] += 1
                bucket["runner_rows"] += len(runners)
                bucket["raw_field_present"].update(counts)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
                statuses[league + "_unclassified_rows"] += 1
    return {"usage": "RAW_FIELD_COVERAGE_ONLY", "as_of": as_of, "groups": buckets,
            "unclassified": dict(statuses), "forecast_feature_approval": False,
            "note": "Counts are source presence, not feature eligibility. NAR limited receipts are retrospective only; unavailable rows are not zero-field records."}


def self_test():
    before = "2026-12-26T09:00:00+09:00"
    post = "2026-12-27T15:00:00+09:00"
    cutoff = "2026-12-26T18:00:00+09:00"
    def row(key, p, n):
        raw = json.dumps(p)
        return [key, "", "", "", str(n), "", before, raw, hashlib.sha256(raw.encode()).hexdigest()]
    j = row("J", {"card":{"race_id":"J","runners":[{"horse_id":"1","frame":1,
             "past_runs_text":{"1":"recent"}, "horse_cell_text":"父: A 母: B (母の父: C)",
             "jockey_cell_text":"jockey"}]},
             "timing":{"race_id":"J","observed_completed_at":before,"checked_at":before,
                       "scheduled_post_at":post,"time_gate":"PASS_SCHEDULED_POST_ONLY"},
             "usage":"PRERACE_FIXTURE"}, 1)
    n = row("N", {"race_id":"N","research_eligible":False,"capture":{"payload":{
            "race_id":"N","banei":True,"runners":[{"父馬名":"A","母馬名":"","負担重量":"610"}]}}}, 1)
    out = coverage([j],[n],cutoff)
    a = out["groups"]["JRA_AVAILABLE_PRERACE_CARD"]
    b = out["groups"]["NAR_LIMITED_RECEIPT_RETROSPECTIVE_BANEI"]
    assert a["races"] == a["runner_rows"] == 1 and all(a["raw_field_present"].values())
    assert b["raw_field_present"]["declared_weight"] == 1 and b["raw_field_present"]["pedigree_dam"] == 0
    assert coverage([j],[],post)["groups"]["JRA_HISTORICAL_CARD"]["races"] == 1
    assert coverage([j],[],"2026-12-26T08:00:00+09:00")["groups"]["JRA_NOT_YET_OBSERVED_AT_CUTOFF"]["races"] == 1
    assert coverage([j,j],[],cutoff)["unclassified"]["JRA_duplicate_rows"] == 2
    bad = j.copy(); bad[8] = "bad"
    assert coverage([bad],[],cutoff)["unclassified"]["JRA_unclassified_rows"] == 1
    assert not out["forecast_feature_approval"]
    print("field coverage: 7 checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jra", type=Path)
    parser.add_argument("--nar", type=Path)
    parser.add_argument("--as-of")
    args = parser.parse_args()
    if not any((args.jra,args.nar,args.as_of)):
        self_test()
    elif not all((args.jra,args.nar,args.as_of)):
        parser.error("--jra, --nar and --as-of are required together")
    else:
        print(json.dumps(coverage(json.loads(args.jra.read_text()),
                                 json.loads(args.nar.read_text()),args.as_of),
                         ensure_ascii=False,sort_keys=True))
