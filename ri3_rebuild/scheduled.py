"""Owner-only scheduled phase recovery using the existing single writer.
A phase marker proves that the original production command exited successfully,
not that a new forecast or new research result exists.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from .core import canonical, digest
from .daily import intent, SCHEDULES
from .registry import Registry

STAGE="scheduled_phase_v1"
PREFIX="RI3-SLOT-"
PHASES=("daily","legacy")
PRIMARY={"JRA":(14,30),"NAR":(15,30)}
RECOVERY={"10 18 * * *","10 19 * * *"}
SCHEMA="ri3.scheduled.phase.v1"

def slot_at(slot, at):
    """Latest nominal primary UTC slot at job start, not a claimed trigger timestamp."""
    if at.tzinfo is None: raise ValueError("timezone required")
    at=at.astimezone(timezone.utc)
    h,m=PRIMARY[slot]
    nominal=at.replace(hour=h,minute=m,second=0,microsecond=0)
    if nominal>at: nominal-=timedelta(days=1)
    return nominal.strftime("%Y-%m-%dT%H:%M:%SZ")

def marker_key(slot, nominal, phase):
    if slot not in PRIMARY or phase not in PHASES:
        raise ValueError("invalid slot or phase")
    stamp=datetime.strptime(nominal,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if slot_at(slot,stamp)!=nominal: raise ValueError("invalid nominal primary time")
    return PREFIX+digest(canonical([slot,nominal,phase]))

class PhaseJournal:
    def __init__(self, registry):
        self.reg=registry
    def find(self, slot, nominal, phase):
        key=marker_key(slot,nominal,phase)
        pos=[i for i,row in enumerate(self.reg.read("A:C"),1)
             if row and row[0]==key]
        if not pos: return None
        if len(pos)!=1: raise ValueError("duplicate scheduled marker")
        rows=self.reg.read(f"A{pos[0]}:E{pos[0]}")
        if len(rows)!=1 or len(rows[0])!=5 or rows[0][0]!=key or rows[0][2:4]!=[STAGE,"1/1"]:
            raise ValueError("scheduled marker row integrity")
        doc=json.loads(rows[0][4])
        if (doc.get("schema")!=SCHEMA or doc.get("domain")!="RI3_SCHEDULE_PHASE"
            or (doc.get("slot"),doc.get("nominal_slot_utc"),doc.get("phase"))!=(slot,nominal,phase)
            or doc.get("status")!="SUCCESS_EXIT_VERIFIED"
            or not re.fullmatch(r"[0-9]+/[0-9]+",doc.get("run_id",""))
            or not ((SCHEDULES.get(doc.get("cron"))==slot and doc.get("origin") in ("PRIMARY","RECOVERY"))
                or (doc.get("cron") is None and doc.get("origin")=="INTAKE_FALLBACK"
                    and type(doc.get("source_run_id")) is int and doc["source_run_id"]>0))):
            raise ValueError("scheduled marker content integrity")
        return doc
    def save(self, slot, nominal, phase, run_id, cron, *, source_run_id=None):
        fallback=cron is None and type(source_run_id) is int and source_run_id>0
        if not (fallback or (SCHEDULES.get(cron)==slot and source_run_id is None)) or not re.fullmatch(r"[0-9]+/[0-9]+",run_id):
            raise ValueError("invalid scheduled marker origin")
        previous=self.find(slot,nominal,phase)
        if previous: return previous
        doc={"schema":SCHEMA,"domain":"RI3_SCHEDULE_PHASE","slot":slot,
             "nominal_slot_utc":nominal,"phase":phase,"run_id":run_id,
             "cron":cron,"status":"SUCCESS_EXIT_VERIFIED",
             "trigger_timestamp_basis":"latest nominal primary slot at gate start",
             "origin":"INTAKE_FALLBACK" if fallback else ("RECOVERY" if cron in RECOVERY else "PRIMARY")}
        if fallback: doc["source_run_id"]=source_run_id
        key=marker_key(slot,nominal,phase)
        row=[key,datetime.now(timezone.utc).isoformat(),STAGE,"1/1",canonical(doc)]
        try:
            r=self.reg.reader.session.post(self.reg.url("A:E")+":append",
                params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},
                json={"values":[row]},timeout=90)
            r.raise_for_status()
        except Exception:
            # One POST only. Reconcile unknown responses independently.
            pass
        if self.find(slot,nominal,phase)!=doc: raise RuntimeError("phase marker not verified")
        return doc
    def needed(self, slot, nominal):
        return {p:self.find(slot,nominal,p) is None for p in PHASES}

def main(args):
    with open(os.environ["GITHUB_EVENT_PATH"],encoding="utf-8") as f:
        event=json.load(f)
    if os.environ.get("GITHUB_EVENT_NAME")!="schedule": raise ValueError("schedule only")
    slot=intent(os.environ,event)
    journal=PhaseJournal(Registry.from_environment())
    if args==["plan"]:
        nominal=slot_at(slot,datetime.now(timezone.utc))
        needed=journal.needed(slot,nominal)
        with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as f:
            f.write("nominal_slot="+nominal+"\n")
            for p,value in needed.items(): f.write(p+"_needed="+str(value).lower()+"\n")
        print("RI3 scheduled gate: "+("WORK_REQUIRED" if any(needed.values()) else "ALREADY_VERIFIED"))
    elif len(args)==3 and args[0]=="record" and args[1] in PHASES:
        nominal=args[2]
        # Gate date is fixed once; both phases may run across midnight.
        stamp=datetime.strptime(nominal,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        now=datetime.now(timezone.utc)
        if not timedelta(0)<=now-stamp<=timedelta(hours=25):
            raise ValueError("nominal slot outside recovery window")
        journal.save(slot,nominal,args[1],os.environ["GITHUB_RUN_ID"]+"/"+os.environ["GITHUB_RUN_ATTEMPT"],event["schedule"])
        print("RI3 scheduled phase independently verified: "+args[1])
    else: raise ValueError("invalid scheduled command")

if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except Exception as e:
        print("RI3 scheduled gate/receipt incomplete: "+type(e).__name__)
        sys.exit(1)
