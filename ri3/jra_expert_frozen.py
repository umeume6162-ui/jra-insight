"""Read-only evaluation of a frozen expert ranking against official JRA rows."""
import json
import argparse
import re
from pathlib import Path
from jra_research_prospective import checked_payload
from jra_research_replay import stamp, outcome

def evaluate(frozen, card_row, result_row=None):
    key = frozen["race_id"]
    observed, post, fixed = map(stamp, (frozen["observed"], frozen["post"], frozen["frozen_at"]))
    if not observed <= fixed < post or frozen.get("outcome_accessed") is not False:
        raise ValueError("invalid freeze time or provenance")
    raw = checked_payload(card_row)
    card, timing = raw["card"], raw["timing"]
    if (card_row[0] != key or card["race_id"] != key or timing["race_id"] != key
        or card_row[8] != frozen["payload_sha256"] or stamp(card_row[6]) != observed
        or stamp(timing["observed_completed_at"]) != observed
        or stamp(timing["scheduled_post_at"]) != post
        or timing["time_gate"] != "PASS_SCHEDULED_POST_ONLY"
        or not raw["usage"].startswith("PRERACE_")):
        raise ValueError("card mismatch")
    order = frozen["ranking"]
    numbers = {int(h["horse_number"]) for h in card["runners"]}
    if len(order) != len(numbers) or len(numbers) != len(card["runners"]) or set(order) != numbers:
        raise ValueError("incomplete ranking")
    if result_row is None:
        return {"state":"MISSING_RESULT"}
    final = checked_payload(result_row)
    if (result_row[0] != key or final["race"]["レースID"] != key
        or final["race"]["開催日"] != key[:10] or stamp(result_row[6]) <= post):
        raise ValueError("result mismatch")
    ranks = outcome(card, final)
    if ranks is None:
        return {"state":"IDENTITY_MISMATCH"}
    if any(list(ranks.values()).count(i) != 1 for i in (1,2,3)):
        return {"state":"NONSTANDARD_PODIUM"}
    top = order[:3]
    return {"state":"EVALUATED","top1_winner_hits":int(ranks[order[0]] == 1),
            "top3_winner_hits":int(any(ranks[n] == 1 for n in top)),
            "top3_podium_members":sum(ranks[n] in (1,2,3) for n in top),
            "top3_nonfinish_selections":sum(ranks[n] is None for n in top)}

def evaluate_research_rows(rows, record_id, card_row, result_row=None):
    """Resolve an existing V1 expert freeze from private research history.

    Require the original ranked text and structured derivative to agree.
    Only the caller-supplied official result is evaluated; no writes or fetches.
    """
    suffix = "-EXPERT-STRUCTURED-V1"
    if not isinstance(record_id, str) or not record_id.endswith(suffix):
        raise ValueError("unsupported structured record ID")
    parent_id = record_id[:-len(suffix)] + "-EXPERT-FROZEN-V1"
    selected = {}
    for row in rows:
        if row and row[0] in (parent_id, record_id):
            if row[0] in selected:
                raise ValueError("duplicate research record")
            selected[row[0]] = row
    if set(selected) != {parent_id, record_id}:
        raise ValueError("missing original or structured research record")
    parent, structured = selected[parent_id], selected[record_id]
    if len(parent) < 13 or len(structured) < 18 or parent[12] != parent_id or structured[12] != record_id:
        raise ValueError("research knowledge ID mismatch")
    try:
        frozen = json.loads(structured[17])
        match = re.fullmatch(r"順位・点数: ([0-9]+:[0-9]+(?:,[0-9]+:[0-9]+)*)。.*", parent[6])
        hashes = re.findall(r"原本SHA ([a-f0-9]{64})(?:。|\s|$)", parent[5])
        if not match or hashes != [frozen["payload_sha256"]]:
            raise ValueError("unrecognized original ranking or source hash")
        ranking = [int(entry.split(":")[0]) for entry in match[1].split(",")]
        if ranking != frozen["ranking"] or parent[1] != structured[1]:
            raise ValueError("structured ranking or record date changed")
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("invalid structured research record") from exc
    result = evaluate(frozen, card_row, result_row)
    return {"record_id":record_id,"original_record_id":parent_id,
            "usage":"EXPERT_FROZEN_EVALUATION_ONLY","input_verified":True, **result}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--frozen", type=Path)
    source.add_argument("--research-rows", type=Path)
    p.add_argument("--record-id")
    p.add_argument("--card", required=True, type=Path)
    p.add_argument("--result", type=Path)
    a = p.parse_args()
    if bool(a.research_rows) != bool(a.record_id):
        p.error("--research-rows and --record-id must be supplied together")
    card = json.loads(a.card.read_text())
    result = json.loads(a.result.read_text()) if a.result else None
    report = (evaluate_research_rows(json.loads(a.research_rows.read_text()), a.record_id, card, result)
              if a.research_rows else evaluate(json.loads(a.frozen.read_text()), card, result))
    print(json.dumps(report, ensure_ascii=False))

