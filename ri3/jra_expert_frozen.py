"""Read-only evaluation of a frozen expert ranking against official JRA rows."""
import json
import argparse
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

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--frozen", required=True, type=Path)
    p.add_argument("--card", required=True, type=Path)
    p.add_argument("--result", type=Path)
    a = p.parse_args()
    print(json.dumps(evaluate(json.loads(a.frozen.read_text()), json.loads(a.card.read_text()),
          json.loads(a.result.read_text()) if a.result else None), ensure_ascii=False))
