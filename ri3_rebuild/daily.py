"""Existing daily research job integration and verified private run receipts."""
import json
import os
from datetime import datetime, timezone
from .core import canonical,digest
from .registry import Registry,CardRegistry,ReplayRegistry
from .formal import FormalWriter,make_row

STAGE="rebuild_daily_receipt_v1"
PREFIX="RI3-REBUILD-DAILY-"
SCHEDULES={"30 14 * * *":"JRA","30 15 * * *":"NAR","10 18 * * *":"JRA","10 19 * * *":"NAR"}
ACCEPTANCE="RI3-REBUILD-DAILY: ACCEPTANCE"

def intent(env,event):
    repo=env.get("GITHUB_REPOSITORY")
    if not (repo and env.get("GITHUB_ACTIONS")=="true" and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_ACTOR")==env.get("GITHUB_REPOSITORY_OWNER") and env.get("GITHUB_ACTOR")
            and env.get("GITHUB_WORKFLOW_REF")==repo+"/.github/workflows/ri3-research-production.yml@refs/heads/main"):
        raise ValueError("owner production only")
    if env.get("GITHUB_EVENT_NAME")=="workflow_run":
        from .recovery import fallback_intent
        return fallback_intent(env,event)
    if env.get("GITHUB_EVENT_NAME")=="schedule":
        return SCHEDULES[event["schedule"]]
    if env.get("GITHUB_EVENT_NAME")=="push" and event.get("ref")=="refs/heads/main" and event.get("after")==env.get("GITHUB_SHA"):
        msg=event.get("head_commit",{}).get("message","")
        if ACCEPTANCE in msg.splitlines(): return "ACCEPTANCE"
    raise ValueError("unapproved daily trigger")

def from_environment():
    with open(os.environ["GITHUB_EVENT_PATH"],encoding="utf-8") as f:
        return intent(os.environ,json.load(f))

class Receipts:
    def __init__(self,registry):
        self.registry=registry
    def positions(self):
        return [(i,r[0]) for i,r in enumerate(self.registry.read("A:C"),1)
                if len(r)==3 and r[2]==STAGE and r[0].startswith(PREFIX)]
    def get(self,i,key):
        rows=self.registry.read(f"A{i}:E{i}")
        if len(rows)!=1 or len(rows[0])!=5 or rows[0][0]!=key or rows[0][2:4]!=[STAGE,"1/1"]:
            raise RuntimeError("receipt row integrity")
        doc=json.loads(rows[0][4])
        if doc.get("schema")!="ri3.rebuild.daily.v1" or key!=PREFIX+digest(doc["run_id"]):
            raise RuntimeError("receipt ID integrity")
        return doc
    def last(self):
        pos=self.positions()
        return self.get(*pos[-1]) if pos else None
    def save(self,doc):
        key=PREFIX+digest(doc["run_id"])
        found=[i for i,k in self.positions() if k==key]
        if not found:
            row=[key,datetime.now(timezone.utc).isoformat(),STAGE,"1/1",canonical(doc)]
            try:
                r=self.registry.reader.session.post(self.registry.url("A:E")+":append",
                    params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},json={"values":[row]},timeout=90)
                r.raise_for_status()
            except Exception:
                pass
            found=[i for i,k in self.positions() if k==key]
        if len(found)!=1 or self.get(found[0],key)!=doc:
            raise RuntimeError("daily receipt not verified")

def input_fingerprint(result):
    return digest(canonical(result))

def check_previous(registry,previous,result,source):
    if not previous or previous.get("status")!="COMPLETE" or previous.get("input_sha")!=input_fingerprint(result):
        return None
    refs=previous["references"]
    for reg,key in [(registry,refs["result_model"]), (CardRegistry(registry.reader),refs["card_model"]),
                    (ReplayRegistry(registry.reader),refs["replay"])]:
        stored=reg.restore(key,reg.index()[key])
    row=make_row(stored,source)
    if row[0]!=refs["research"]: raise ValueError("receipt research identity")
    # An independent exact read of the existing official study; no new model fit.
    if FormalWriter(registry.reader).save(row)!="RESEARCH_ALREADY_VERIFIED":
        print("DAILY_RECOVERED_MISSING_STUDY")
    return refs

def record(receipts,slot,run_id,result,refs,status):
    doc={"schema":"ri3.rebuild.daily.v1","domain":"RI3_REBUILD_DAILY","slot":slot,"run_id":run_id,
         "input_sha":input_fingerprint(result),"input_inventory":result,"references":refs,"status":status}
    receipts.save(doc)
    print("DAILY_RECEIPT_"+status+"_VERIFIED")
