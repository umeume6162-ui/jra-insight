"""Join NAR received records for retrospective research only."""
import json
from collections import Counter
from full_history_foundation import norm, number

def join_received(records, rows):
    counts = Counter()
    seen = set()
    for row in rows:
        obj = json.loads(row[7])
        payload = obj.get("capture", {}).get("payload", {})
        if payload.get("race_id") != row[0] or not payload.get("roster_complete"):
            counts["unusable_races"] += 1
            continue
        for runner in payload.get("runners", []):
            counts["received_runners"] += 1
            key = (row[0], number(runner.get("馬番")))
            if key in seen:
                counts["duplicate_received"] += 1
                continue
            seen.add(key)
            target = records.get(key)
            if target is None:
                counts["no_result"] += 1
                continue
            if target["domain"] != "NAR" or norm(runner.get("馬名")) != target["name"]:
                counts["identity_conflict"] += 1
                continue
            target["received_retrospective"] = {"raw":runner,"source":row[5],"observed_at":row[6],"banei":payload.get("banei"),"prediction_authorized":False}
            counts["joined"] += 1
            if all(runner.get(k) for k in ("父馬名","母馬名","母父馬名")):
                counts["pedigree_complete"] += 1
    return dict(counts)

def join_jra_prerace(records, rows):
    """Retrospective links only; reuse the official ledger integrity/time gate."""
    from jra_prerace_ledger import HEADER, audit
    counts = Counter()
    frequencies = Counter(row[0] for row in rows if row)
    for row in rows:
        counts["card_rows"] += 1
        if not row or frequencies[row[0]] != 1:
            counts["duplicate_or_empty_cards"] += 1
            continue
        try:
            audit([HEADER, row])
            obj = json.loads(row[7])
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            counts["invalid_cards"] += 1
            continue
        card = obj["card"]
        counts["audited_cards"] += 1
        for runner in card["runners"]:
            counts["card_runners"] += 1
            key = (row[0], runner["horse_number"])
            target = records.get(key)
            if target is None:
                counts["no_result"] += 1
                continue
            if target["domain"] != "JRA" or norm(runner["horse_name"]) != target["name"]:
                counts["identity_conflict"] += 1
                continue
            if not target.get("official_id"):
                counts["result_id_missing"] += 1
                continue
            if str(target["official_id"]) != runner["horse_id"]:
                counts["identity_conflict"] += 1
                continue
            target["jra_card_retrospective"] = {
                "raw": runner, "source": row[5], "observed_at": row[6],
                "source_hash": row[8], "timing": obj["timing"],
                "usage": obj["usage"], "prediction_authorized": False}
            counts["joined"] += 1
    return dict(counts)

def self_test():
    records = {("r",1):{"domain":"NAR","name":"馬"}}
    obj = {"capture":{"payload":{"race_id":"r","roster_complete":True,"runners":[{"馬番":"1","馬名":"馬","父馬名":"父","母馬名":"母","母父馬名":"母父"}]}}}
    row = ["r","","","","","source","time",json.dumps(obj)]
    assert join_received(records,[row])["pedigree_complete"] == 1
    assert not records[("r",1)]["received_retrospective"]["prediction_authorized"]
    from datetime import datetime
    from jra_prerace import SAMPLE, TZ, card_identity, time_gate
    from jra_prerace_ledger import row_for
    key = card_identity(SAMPLE)
    start = datetime(2026,12,11,12,0,tzinfo=TZ)
    post = datetime(2026,12,12,16,15,tzinfo=TZ)
    timing = time_gate(SAMPLE,expected_key=key,started=start,completed=start,scheduled_post=post,checked_at=start)
    card = {"race_id":key,"source_url":SAMPLE,"scheduled_post":post.isoformat(),
            "document_sha256":"a"*64,"runners":[{"horse_id":"2024100001",
            "horse_number":1,"horse_name":"TEST","frame":1,"jockey_cell_text":"TEST"}]}
    row = row_for(card,timing)
    target = {"domain":"JRA","name":"TEST","official_id":"2024100001"}
    matches = {(key,1):dict(target)}
    assert join_jra_prerace(matches,[row])["joined"] == 1
    link = matches[(key,1)]["jra_card_retrospective"]
    assert link["source_hash"] == row[8] and not link["prediction_authorized"]
    for changed, reason in (({"official_id":""},"result_id_missing"),
                            ({"official_id":"2024100002"},"identity_conflict"),
                            ({"name":"OTHER"},"identity_conflict"),
                            ({"domain":"NAR"},"identity_conflict")):
        matches = {(key,1):{**target,**changed}}
        assert join_jra_prerace(matches,[row])[reason] == 1
        assert "jra_card_retrospective" not in matches[(key,1)]
    matches = {(key,1):dict(target)}
    assert join_jra_prerace(matches,[row,row])["duplicate_or_empty_cards"] == 2
    bad = list(row); bad[8] = "0"*64
    assert join_jra_prerace(matches,[bad])["invalid_cards"] == 1
    assert join_jra_prerace({},[row])["no_result"] == 1
    assert "jra_card_retrospective" not in matches[(key,1)]
if __name__ == "__main__":
    self_test()
