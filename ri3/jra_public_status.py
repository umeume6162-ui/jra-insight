"""Publish only counts from audited RI3 ledgers, never private race rows."""
import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import jra_intake as result
import jra_prerace_ledger as prerace

TZ = ZoneInfo("Asia/Tokyo")
DEST = Path(__file__).with_name("public-status.json")


def counts(rows):
    return {"verified_races":len(rows),
            "verified_runners":sum(int(row[4]) for row in rows.values())}


def status(results, cards, observed):
    if observed.utcoffset() is None:
        raise ValueError("timezone required")
    return {"schema":"ri3.jra.audit-status.v1",
            "audited_at":observed.astimezone(TZ).isoformat(timespec="seconds"),
            "results":counts(results),
            "prerace":counts(cards),
            "scope":"RI3_VERIFIED_LEDGER_COUNTS_ONLY",
            "scheduled_acquisition_proven":False}


def require_tab(ledger, name, tab_id):
    props = [x["properties"] for x in ledger.metadata()]
    matches = [p for p in props if p["title"] == name or p["sheetId"] == tab_id]
    if len(matches)!=1 or matches[0]["title"]!=name or matches[0]["sheetId"]!=tab_id:
        raise RuntimeError("RI3 ledger identity mismatch")


def publish():
    r = result.Ledger()
    c = prerace.PreraceLedger()
    require_tab(r,result.TAB,result.TAB_ID)
    require_tab(c,prerace.TAB,prerace.TAB_ID)
    results = r.read()
    cards = c.read()
    obj = status(results,cards,datetime.now(TZ))
    # Fixed allowlisted fields, no arbitrary source payload, URLs, IDs or secrets.
    text = json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2)+"\n"
    tmp=DEST.with_suffix(".tmp")
    tmp.write_text(text,encoding="utf-8")
    tmp.replace(DEST)
    assert json.loads(DEST.read_text(encoding="utf-8")) == obj
    print(result.canonical({"status":"RI3_PUBLIC_AUDIT_STATUS_READY",**obj}),flush=True)


def self_test():
    r={"PRIVATE_RACE_ID":["","","","","8","PRIVATE_SOURCE","PRIVATE_TIME","PRIVATE_PAYLOAD","PRIVATE_HASH"]}
    obj=status(r,{},datetime(2026,12,15,23,0,tzinfo=TZ))
    assert obj["results"]=={"verified_races":1,"verified_runners":8}
    assert obj["prerace"]=={"verified_races":0,"verified_runners":0}
    assert "PRIVATE" not in json.dumps(obj)
    assert not obj["scheduled_acquisition_proven"]
    assert set(obj)=={"schema","audited_at","results","prerace","scope","scheduled_acquisition_proven"}
    print("RI3_PUBLIC_STATUS_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","publish"])
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        # Failed audit never overwrites the last verified snapshot.
        publish()
