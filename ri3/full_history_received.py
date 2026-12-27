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

def self_test():
    records = {("r",1):{"domain":"NAR","name":"馬"}}
    obj = {"capture":{"payload":{"race_id":"r","roster_complete":True,"runners":[{"馬番":"1","馬名":"馬","父馬名":"父","母馬名":"母","母父馬名":"母父"}]}}}
    row = ["r","","","","","source","time",json.dumps(obj)]
    assert join_received(records,[row])["pedigree_complete"] == 1
    assert not records[("r",1)]["received_retrospective"]["prediction_authorized"]
if __name__ == "__main__":
    self_test()
