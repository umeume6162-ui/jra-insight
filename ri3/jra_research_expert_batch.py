"""Batch evaluation of existing expert predictions, never generating new forecasts.

Inputs are private research history and official ledger row arrays. Each frozen
record is evaluated independently by the existing expert evaluator. Different
versions of the same race are reported separately; no pooled accuracy or model
promotion is inferred. Missing outcomes are not losses. No fetches or writes.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from jra_expert_frozen import evaluate_research_rows
from jra_research_prospective import index_rows

STRUCTURED = "-EXPERT-STRUCTURED-V1"
ORIGINAL = "-EXPERT-FROZEN-V1"


def evaluate_batch(research_rows, card_rows, result_rows):
    cards, results = index_rows(card_rows), index_rows(result_rows)
    candidates = {}
    original_ids = set()
    for row in research_rows:
        if not row or not isinstance(row[0], str):
            continue
        key = row[0]
        if key.endswith(STRUCTURED):
            candidates.setdefault(key, []).append(row)
        elif key.endswith(ORIGINAL):
            original_ids.add(key)
    reports = []
    for key in sorted(candidates):
        rows = candidates[key]
        report = {"record_id": key, "input_verified": False}
        try:
            if len(rows) != 1:
                raise ValueError("duplicate structured record")
            row = rows[0]
            if len(row) < 18:
                raise ValueError("missing structured payload")
            frozen = json.loads(row[17])
            race = frozen["race_id"]
            if not isinstance(race, str) or not race:
                raise ValueError("invalid race identity")
            report["race_id"] = race
            # Preserve absence as a separate state; only the original evaluator
            # is allowed to declare a verified freeze.
            if race not in cards:
                report["state"] = "MISSING_CARD"
            else:
                report.update(evaluate_research_rows(research_rows, key,
                              cards[race], results.get(race)))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
            report["state"] = "INVALID_RECORD"
        reports.append(report)
    for key in sorted(original_ids):
        if key[:-len(ORIGINAL)] + STRUCTURED not in candidates:
            reports.append({"record_id": key, "input_verified": False,
                            "state": "MISSING_STRUCTURED"})
    versions = Counter(r["race_id"] for r in reports if r.get("race_id"))
    return {"usage": "EXPERT_FROZEN_BATCH_EVALUATION_ONLY",
            "records": reports,
            "state_counts": dict(Counter(r["state"] for r in reports)),
            "verified_records": sum(r.get("input_verified") is True for r in reports),
            "distinct_linked_races": len(versions),
            "races_with_multiple_versions": sum(n > 1 for n in versions.values()),
            "pooled_accuracy": None,
            "model_promotion_authorized": False}


def self_test():
    from test_jra_expert_frozen import ExpertFrozenTest
    fixture = ExpertFrozenTest()
    fixture.setUp()
    rows, key = fixture.research_rows()
    card = fixture.card
    result = fixture.row(fixture.final, fixture.after)
    a = evaluate_batch(rows, [card], [])
    assert a["state_counts"] == {"MISSING_RESULT": 1}
    assert a["verified_records"] == 1 and a["pooled_accuracy"] is None
    b = evaluate_batch(rows, [card], [result])
    assert b["state_counts"] == {"EVALUATED": 1}
    assert b["records"][0]["top3_podium_members"] == 2
    assert evaluate_batch(rows, [], [])["state_counts"] == {"MISSING_CARD": 1}
    assert evaluate_batch(rows[:1], [card], [])["state_counts"] == {"MISSING_STRUCTURED": 1}
    assert evaluate_batch(rows + rows[1:], [card], [])["state_counts"] == {"INVALID_RECORD": 1}
    assert evaluate_batch(rows[1:], [card], [])["state_counts"] == {"INVALID_RECORD": 1}
    changed = [r.copy() for r in rows]
    changed[1][17] = json.dumps(dict(fixture.frozen, ranking=[1,2,4,3]))
    assert evaluate_batch(changed, [card], [result])["state_counts"] == {"INVALID_RECORD": 1}
    versions = [r.copy() for r in rows]
    for r in versions:
        r[0] = r[12] = r[0].replace("RI3-TEST-", "RI3-SECOND-")
    c = evaluate_batch(rows + versions, [card], [result])
    assert c["state_counts"] == {"EVALUATED": 2}
    assert c["distinct_linked_races"] == c["races_with_multiple_versions"] == 1
    assert c["pooled_accuracy"] is None and not c["model_promotion_authorized"]
    mixed = evaluate_batch(rows + [versions[1]], [card], [result])
    assert mixed["state_counts"] == {"INVALID_RECORD": 1, "EVALUATED": 1}
    bad = card.copy()
    bad[8] = "bad"
    assert evaluate_batch(rows, [bad], [result])["state_counts"] == {"INVALID_RECORD": 1}
    for ledger in ([card, card],):
        try:
            evaluate_batch(rows, ledger, [])
        except ValueError:
            pass
        else:
            raise AssertionError("duplicate ledger not blocked")
    assert evaluate_batch([], [], [])["state_counts"] == {}
    print("expert batch: 12 checks passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--research-rows", type=Path)
    p.add_argument("--cards", type=Path)
    p.add_argument("--results", type=Path)
    args = p.parse_args()
    paths = [args.research_rows, args.cards, args.results]
    if all(x is None for x in paths):
        self_test()
    elif any(x is None for x in paths):
        p.error("--research-rows, --cards and --results are required together")
    else:
        print(json.dumps(evaluate_batch(*(json.loads(x.read_text()) for x in paths)),
                         ensure_ascii=False, sort_keys=True))
