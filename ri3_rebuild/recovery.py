"""Intake-completion fallback: public run evidence + private phase receipts.
No new schedule, credential, or writer. Network ambiguity fails closed.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

INTAKE_NAME = "RI3 independent JRA intake"
INTAKE_ID = 455131184
RESEARCH_PATH = ".github/workflows/ri3-research-production.yml"
CRONS = {"30 14 * * *":"JRA", "30 15 * * *":"NAR",
         "10 18 * * *":"JRA", "10 19 * * *":"NAR"}

def timestamp(s):
    return datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(timezone.utc)

def fallback_intent(env, event):
    repo = env.get("GITHUB_REPOSITORY")
    owner = env.get("GITHUB_REPOSITORY_OWNER")
    slot = env.get("RI3_RECOVERY_SLOT")
    upstream = event.get("workflow_run", {})
    if not (repo and owner and slot in ("JRA","NAR")
            and env.get("GITHUB_ACTIONS") == "true"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_WORKFLOW_REF") == repo+"/"+RESEARCH_PATH+"@refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") == "workflow_run"
            and env.get("GITHUB_ACTOR") == owner
            and event.get("action") == "completed"
            and upstream.get("name") == INTAKE_NAME
            and upstream.get("workflow_id") == INTAKE_ID
            and upstream.get("event") == "schedule"
            and upstream.get("head_branch") == "main"
            and upstream.get("head_repository", {}).get("full_name") == repo
            and upstream.get("actor", {}).get("login") == owner
            and upstream.get("status") == "completed"
            and upstream.get("conclusion") == "success"
            and isinstance(upstream.get("id"), int)):
        raise ValueError("unapproved intake fallback")
    return slot

def fallback_window(at, finished):
    from .scheduled import slot_at
    # Give both supplemental slots another 30 minutes; never cross into next primary.
    n = timestamp(slot_at("NAR",at))
    j = timestamp(slot_at("JRA",at))
    return (j.date() == n.date() and n+timedelta(hours=4,minutes=10) <= finished <= at
            and at < j+timedelta(days=1))

def scheduled_started(runs, slot, nominal):
    """Unknown old/ambiguous schedule titles block recovery, rather than guess."""
    for run in runs:
        if run.get("event") != "schedule" or run.get("path") != RESEARCH_PATH:
            raise ValueError("unexpected run list")
        if timestamp(run["created_at"]) < timestamp(nominal):
            continue
        title = run.get("display_title","")
        if not title.startswith("RI3 scheduled: "):
            return True
        cron = title.removeprefix("RI3 scheduled: ")
        if cron not in CRONS or CRONS[cron] == slot:
            return True
    return False

def public_get(repo, endpoint, params=None):
    import requests
    # Repository is public; do not send Google credentials or change token permissions.
    r = requests.get("https://api.github.com/repos/"+repo+endpoint,params=params,
                     headers={"Accept":"application/vnd.github+json"},timeout=30)
    r.raise_for_status()
    return r.json()

def complete_list(data, key):
    items=data[key]
    if not isinstance(items,list) or data["total_count"] != len(items):
        raise ValueError("incomplete GitHub run evidence")
    return items

def public_candidates(env, event, at):
    """Public-only eligibility gate: never touches credentials, Sheets or writer."""
    from .scheduled import slot_at
    fallback_intent({**env,"RI3_RECOVERY_SLOT":"JRA"},event)
    repo=env["GITHUB_REPOSITORY"]
    upstream=event["workflow_run"]
    if not fallback_window(at,timestamp(upstream["updated_at"])):
        return ()
    jobs=complete_list(public_get(repo,f"/actions/runs/{upstream['id']}/jobs",{"per_page":100}),"jobs")
    if not any(j.get("name")=="scheduled" and j.get("conclusion")=="success" for j in jobs):
        raise ValueError("successful scheduled intake job not verified")
    eligible=[]
    for slot in ("JRA","NAR"):
        nominal=slot_at(slot,at)
        runs=complete_list(public_get(repo,"/actions/workflows/ri3-research-production.yml/runs",
             {"event":"schedule","branch":"main","created":nominal+".."+at.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "per_page":100}),"workflow_runs")
        if not scheduled_started(runs,slot,nominal):
            eligible.append(slot)
    return tuple(eligible)

def read_event():
    with open(os.environ["GITHUB_EVENT_PATH"],encoding="utf-8") as f:
        return json.load(f)

def preflight():
    eligible=public_candidates(os.environ,read_event(),datetime.now(timezone.utc))
    with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as f:
        f.write("eligible="+str(bool(eligible)).lower()+"\n")
    print("RI3 intake fallback preflight: "+("CANDIDATE" if eligible else "NOT_ELIGIBLE"))
    return 0

def run():
    from .scheduled import PhaseJournal, slot_at
    from .registry import Registry
    event=read_event()
    # Repeat public checks inside the existing writer group; a late schedule
    # or next nominal window can invalidate an earlier preflight.
    eligible=public_candidates(os.environ,event,datetime.now(timezone.utc))
    if not eligible:
        print("RI3 intake fallback: NOT_ELIGIBLE")
        return 0
    repo=os.environ["GITHUB_REPOSITORY"]
    upstream=event["workflow_run"]
    journal=PhaseJournal(Registry.from_environment())
    failed=False
    for slot in eligible:
        env={**os.environ,"RI3_RECOVERY_SLOT":slot,
             "PYTHONPATH":str(Path.cwd())+os.pathsep+os.environ.get("PYTHONPATH",""),
             "PYTHONUNBUFFERED":"1"}
        fallback_intent(env,event)
        now=datetime.now(timezone.utc)
        if not fallback_window(now,timestamp(upstream["updated_at"])):
            print("RI3 intake fallback: OUTSIDE_WINDOW")
            break
        nominal=slot_at(slot,now)
        needed=journal.needed(slot,nominal)
        if not any(needed.values()):
            print("RI3 intake fallback: "+slot+" ALREADY_VERIFIED")
            continue
        runs=complete_list(public_get(repo,"/actions/workflows/ri3-research-production.yml/runs",
             {"event":"schedule","branch":"main","created":nominal+".."+now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "per_page":100}),"workflow_runs")
        if scheduled_started(runs,slot,nominal):
            print("RI3 intake fallback: "+slot+" SCHEDULE_RUN_PRESENT")
            continue
        run_id=env["GITHUB_RUN_ID"]+"/"+env["GITHUB_RUN_ATTEMPT"]
        for phase,needed_phase in needed.items():
            if not needed_phase:
                continue
            if phase=="daily":
                db=Path(env["RUNNER_TEMP"])/("ri3-fallback-"+slot+".sqlite")
                cmd=[sys.executable,"-m","ri3_rebuild.run","--daily","--private-db",str(db),
                     "--run-id",run_id+"/"+slot]
                limit=12*60
            else:
                cmd=[sys.executable,"ri3/full_history_production.py","run"]
                limit=20*60
            try:
                result=subprocess.run(cmd,env=env,timeout=limit,check=False)
                if result.returncode:
                    failed=True
                    continue
                journal.save(slot,nominal,phase,run_id,None,source_run_id=upstream["id"])
                print("RI3 intake fallback: "+slot+" "+phase+" independently verified")
            except Exception as exc:
                print("RI3 intake fallback incomplete: "+type(exc).__name__)
                failed=True
    return int(failed)

if __name__=="__main__":
    try:
        if sys.argv[1:]==["preflight"]:
            sys.exit(preflight())
        if sys.argv[1:]:
            raise ValueError("unknown recovery command")
        sys.exit(run())
    except Exception as exc:
        print("RI3 intake fallback blocked: "+type(exc).__name__)
        sys.exit(1)
