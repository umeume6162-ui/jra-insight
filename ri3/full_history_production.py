"""Owner-approved production adapter. Never print private research or credentials."""
import contextlib
import datetime
import json
import os
import re
import sys
import time
from urllib.parse import quote
from zoneinfo import ZoneInfo

from full_history_reader import FACTOR_NAMES
from full_history_task import run_private_research
from jra_intake import Ledger, cells

TAB = "RI3研究実行管理"
HEADER = ["実行ID", "記録日時", "工程", "区分", "詳細JSON"]
RESEARCH = "研究・改善履歴"

def now():
    return datetime.datetime.now(ZoneInfo("Asia/Tokyo")).isoformat()

def intent(env, event):
    if (env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_EVENT_NAME") not in ("push", "schedule")
            or not env.get("GITHUB_REPOSITORY_OWNER")
            or env.get("GITHUB_ACTOR") != env.get("GITHUB_REPOSITORY_OWNER")):
        raise ValueError("production authorization not established")
    if env["GITHUB_EVENT_NAME"] == "schedule":
        cron = event.get("schedule")
        if cron not in ("30 14 * * *", "30 15 * * *"):
            raise ValueError("unapproved production schedule")
        domain = "JRA" if cron == "30 14 * * *" else "NAR"
        # Rotate the supported factors, not the population. Each invocation reads
        # every source; JRA/NAR share the same methods and conditions. The initial
        # order is not a model weight. Keep a bounded workload in the existing job.
        day = datetime.datetime.now(ZoneInfo("Asia/Tokyo")).date().toordinal()
        offset = 0 if domain == "JRA" else 3
        factors = tuple(FACTOR_NAMES)
        return domain, [factors[(day + offset) % len(factors)]]
    if (event.get("ref") != "refs/heads/main"
            or event.get("after") != env.get("GITHUB_SHA")
            or event.get("head_commit", {}).get("id") != env.get("GITHUB_SHA")):
        raise ValueError("production authorization not established")
    message = event.get("head_commit", {}).get("message", "").splitlines()[0]
    match = re.fullmatch(r"RI3-RESEARCH-PRODUCTION: (JRA|NAR) ([a-z_,]+)", message)
    if not match:
        raise ValueError("explicit production intent required")
    factors = match[2].split(",")
    if len(set(factors)) != len(factors) or any(f not in FACTOR_NAMES for f in factors):
        raise ValueError("unknown or duplicate factor")
    return match[1], factors

def encoded(tab, coords):
    return "/values/" + quote("'" + tab + "'!" + coords, safe="")

class Adapter:
    def __init__(self, ledger, run_id, domain):
        self.ledger = ledger
        self.run_id = run_id
        self.domain = domain
        self.active = False
        self.last_request = 0.0

    def request(self, method, path="", **kwargs):
        # Pace the shared account; never retry an uncertain POST.
        time.sleep(max(0, 1.1 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        return self.ledger.request(method, path, **kwargs)

    def get(self, path, params):
        for attempt in range(5):
            try:
                return self.request("GET", path, params=params)
            except RuntimeError as exc:
                if not re.fullmatch(r"Sheets GET HTTP (429|500|502|503|504)", str(exc)) or attempt == 4:
                    raise
                time.sleep(2 ** attempt)
        raise RuntimeError("read exhausted")

    def batch_get(self, areas):
        return self.get("/values:batchGet", {"ranges":areas,"valueRenderOption":"FORMATTED_VALUE"})["valueRanges"]

    @contextlib.contextmanager
    def writer_context(self):
        # The trusted production workflow holds ri3-jra-single-writer for
        # the entire job, including management writes. No alternate lock.
        if self.active:
            raise RuntimeError("nested writer")
        self.active = True
        try:
            yield
        finally:
            self.active = False

    def ensure_management(self):
        props = self.get("", {"fields":"sheets.properties(sheetId,title,hidden,gridProperties(columnCount))"})["sheets"]
        found = [p["properties"] for p in props if p["properties"]["title"] == TAB]
        if not found:
            # Choose an unused numeric sheet id while holding the existing lock.
            ids = {p["properties"]["sheetId"] for p in props}
            sid = next(i for i in range(73150010,73150100) if i not in ids)
            body = {"requests":[{"addSheet":{"properties":{"sheetId":sid,"title":TAB,"hidden":True,
                        "gridProperties":{"rowCount":1000,"columnCount":5,"frozenRowCount":1}}}},
                        {"updateCells":{"start":{"sheetId":sid,"rowIndex":0,"columnIndex":0},
                        "rows":[cells(HEADER)],"fields":"userEnteredValue"}}]}
            try:
                self.request("POST", ":batchUpdate", json=body)
            except Exception:
                # Independent reconciliation only; no blind resend.
                pass
            props = self.get("", {"fields":"sheets.properties(sheetId,title,hidden,gridProperties(columnCount))"})["sheets"]
            found = [p["properties"] for p in props if p["properties"]["title"] == TAB]
        if len(found) != 1 or not found[0].get("hidden") or found[0]["gridProperties"]["columnCount"] != 5:
            raise RuntimeError("management sheet not confirmed")
        if self.get(encoded(TAB,"A1:E1"),{"valueRenderOption":"UNFORMATTED_VALUE"}).get("values") != [HEADER]:
            raise RuntimeError("management header mismatch")

    def append(self, tab, coords, rows):
        # Exactly two authorized destinations, no official source writes.
        if (tab, coords) not in ((TAB,"A:E"),(RESEARCH,"A:M")):
            raise ValueError("unapproved destination")
        self.request("POST", encoded(tab,coords)+":append",
            params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},
            json={"majorDimension":"ROWS","values":rows})

    def record_progress(self, state):
        # Private canonical state, including coverage and interrupted receipts.
        detail = json.dumps({"domain":self.domain,**state},ensure_ascii=False,sort_keys=True,separators=(",",":"))
        parts = [detail[i:i+12000] for i in range(0,len(detail),12000)]
        stamp = now()
        self.append(TAB,"A:E",[[self.run_id,stamp,state["stage"],f"{i+1}/{len(parts)}",part] for i,part in enumerate(parts)])

    def append_raw(self, row):
        if (not self.active or len(row) != 13 or row[0] != row[12]
                or not re.fullmatch(r"RI3-RESEARCH-[0-9a-f]{64}",row[0])):
            raise ValueError("invalid or unlocked research append")
        self.append(RESEARCH,"A:M",[row])

def execute():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        domain, factors = intent(os.environ, json.load(f))
    adapter = Adapter(Ledger(), os.environ["GITHUB_RUN_ID"] + "/" + os.environ["GITHUB_RUN_ATTEMPT"], domain)
    adapter.ensure_management()
    result = run_private_research(get=adapter.get, batch_get=adapter.batch_get,
        record_progress=adapter.record_progress, clock=now,
        source_url="https://docs.google.com/spreadsheets/d/"+os.environ["JRA_SHEET_ID"]+"/edit",
        factors=factors, writer_context=adapter.writer_context, append_raw=adapter.append_raw, chunk=None)
    receipts = result["receipts"]
    # No IDs, source rows, research content or coverage details in public logs.
    saved = sum(v.startswith("SAVED_VERIFIED") for v in receipts.values())
    already = sum(v == "ALREADY_PRESENT_VERIFIED" for v in receipts.values())
    ok = result["stage"].startswith("research_saved_and_reread") and bool(receipts)
    return ok, saved, already

def self_test():
    from unittest.mock import patch
    env = {"GITHUB_ACTIONS":"true","GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"push",
           "GITHUB_REPOSITORY_OWNER":"owner","GITHUB_ACTOR":"owner","GITHUB_SHA":"abc"}
    evt = {"ref":"refs/heads/main","after":"abc","head_commit":{"id":"abc","message":"RI3-RESEARCH-PRODUCTION: JRA frame"}}
    assert intent(env,evt) == ("JRA",["frame"])
    for key,val in (("GITHUB_ACTOR","other"),("GITHUB_REF","refs/heads/test"),("GITHUB_EVENT_NAME","pull_request")):
        try: intent({**env,key:val},evt)
        except ValueError: pass
        else: raise AssertionError("invalid event accepted")
    for cron, domain in (("30 14 * * *","JRA"),("30 15 * * *","NAR")):
        selected = intent({**env,"GITHUB_EVENT_NAME":"schedule"},{"schedule":cron})
        assert selected[0] == domain and selected[1][0] in FACTOR_NAMES
    try: intent({**env,"GITHUB_EVENT_NAME":"schedule"},{"schedule":"* * * * *"})
    except ValueError: pass
    else: raise AssertionError("unapproved schedule accepted")
    a = Adapter(None,"test","JRA")
    row = ["RI3-RESEARCH-"+"a"*64]+[""]*11+["RI3-RESEARCH-"+"a"*64]
    with patch.object(a,"request") as req:
        try: a.append_raw(row)
        except ValueError: pass
        else: raise AssertionError("unlocked write")
        with a.writer_context(): a.append_raw(row)
        assert req.call_args.args[0] == "POST" and req.call_args.kwargs["params"]["valueInputOption"] == "RAW"
        a.record_progress({"stage":"test","pending_ids":["x"],"detail":"x"*24001})
        rows = req.call_args.kwargs["json"]["values"]
        assert len(rows)==3 and all(len(r)==5 for r in rows)
        try: a.append("RI3_JRA_RESULTS","A:I",[row])
        except ValueError: pass
        else: raise AssertionError("official ledger write accepted")
    print("production adapter synthetic tests passed")

if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    elif sys.argv[1:] == ["run"]:
        try:
            with open(os.devnull,"w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                ok, saved, already = execute()
            print("RI3 research: independently verified saved=%d existing=%d" % (saved,already))
            sys.exit(0 if ok else 1)
        except Exception as exc:
            print("RI3 research incomplete: " + type(exc).__name__)
            sys.exit(1)
    else:
        sys.exit(2)
