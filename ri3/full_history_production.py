"""Owner-approved production adapter. Never print private research or credentials."""
import contextlib
import datetime
import json
import os
import re
import sys
import time
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

from full_history_reader import FACTOR_NAMES, validated_block
from full_history_task import run_private_research
from full_history_operations import run_operations, self_test as operations_self_test
from jra_intake import Ledger, cells

TAB = "RI3研究実行管理"
HEADER = ["実行ID", "記録日時", "工程", "区分", "詳細JSON"]
RESEARCH = "研究・改善履歴"

def now():
    return datetime.datetime.now(ZoneInfo("Asia/Tokyo")).isoformat()

def intent(env, event):
    if (env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_EVENT_NAME") not in ("push", "schedule", "workflow_run")
            or not env.get("GITHUB_REPOSITORY_OWNER")
            or env.get("GITHUB_ACTOR") != env.get("GITHUB_REPOSITORY_OWNER")):
        raise ValueError("production authorization not established")
    if env["GITHUB_EVENT_NAME"] in ("schedule", "workflow_run"):
        if env["GITHUB_EVENT_NAME"] == "workflow_run":
            from ri3_rebuild.recovery import fallback_intent
            domain = fallback_intent(env,event)
        else:
            cron = event.get("schedule")
            if cron not in ("30 14 * * *", "30 15 * * *", "10 18 * * *", "10 19 * * *"):
                raise ValueError("unapproved production schedule")
            domain = "JRA" if cron in ("30 14 * * *", "10 18 * * *") else "NAR"
        # Rotate the supported factors, not the population. Each invocation reads
        # every source; JRA/NAR share the same methods and conditions. The initial
        # order is not a model weight. Keep a bounded workload in the existing job.
        day = datetime.datetime.now(ZoneInfo("Asia/Tokyo")).date().toordinal()
        offset = 0 if domain == "JRA" else 3
        factors = tuple(FACTOR_NAMES)
        selected=factors[(day + offset) % len(factors)]
        # Continue ordinary rotating research, and learn on the same existing
        # daily execution when eligible timed card/outcome pairs exist.
        return domain, list(dict.fromkeys([selected,"learned_card_model"]))
    if (event.get("ref") != "refs/heads/main"
            or event.get("after") != env.get("GITHUB_SHA")
            or event.get("head_commit", {}).get("id") != env.get("GITHUB_SHA")):
        raise ValueError("production authorization not established")
    message = event.get("head_commit", {}).get("message", "").splitlines()[0]
    match = re.fullmatch(r"RI3-RESEARCH-PRODUCTION: (JRA|NAR) ([a-z_,]+)", message)
    if not match:
        raise ValueError("explicit production intent required")
    factors = match[2].split(",")
    if factors == ["operation"]:
        return match[1], factors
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
        self.latest = {}
        self.resume_info = {}

    def request(self, method, path="", **kwargs):
        # Pace the shared account; never retry an uncertain POST.
        time.sleep(max(0, 1.1 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        return self.ledger.request(method, path, **kwargs)

    def _get(self, path, params):
        for attempt in range(5):
            try:
                return self.request("GET", path, params=params)
            except RuntimeError as exc:
                match = re.fullmatch(r"Sheets GET HTTP (429|500|502|503|504)", str(exc))
                if not match or attempt == 4:
                    raise
                # The shared Sheets per-minute quota needs a genuine recovery
                # window. Never retry an uncertain POST.
                time.sleep(20*(attempt+1) if match[1]=="429" else 2**attempt)
        raise RuntimeError("read exhausted")

    def get(self, path, params):
        # Read payload-heavy rows in bounded pages, not a fixed population cap.
        # Preserve physical row positions and verify each returned A1 range.
        if not path.startswith("/values/"):
            return self._get(path, params)
        area = unquote(path[len("/values/"):])
        match = re.fullmatch(r"'([^']+)'!A([0-9]*):([A-Z]+)([0-9]*)",area)
        if not match:
            return self._get(path, params)
        tab, first, last_col, last = match.groups()
        # The largest official ledger has already exhausted single-request
        # capacity in earlier runs. Management JSON is also payload-heavy.
        heavy = tab in ("RI3_NAR_RESULTS", TAB, RESEARCH) and last_col!="A"
        if not heavy:
            return self._get(path, params)
        start = int(first or "1")
        if last:
            end = int(last)
        else:
            meta = self._get("",{"fields":"sheets.properties(title,gridProperties(rowCount))"})
            end = next(s["properties"]["gridProperties"]["rowCount"] for s in meta["sheets"]
                       if s["properties"]["title"]==tab)
        page = 200 if tab=="RI3_NAR_RESULTS" else 250
        if end-start+1 <= page:
            return self._get(path, params)
        width = 0
        for ch in last_col:
            width=width*26+ord(ch)-64
        rows=[]
        for lo in range(start,end+1,page):
            hi=min(end,lo+page-1)
            sub=f"'{tab}'!A{lo}:{last_col}{hi}"
            response=self._get("/values/"+quote(sub,safe=""),params)
            values=validated_block(sub,response,row_limit=hi-lo+1,width=width)
            rows.extend(values+[[] for _ in range(hi-lo+1-len(values))])
        while rows and not rows[-1]:
            rows.pop()
        return {"range":f"'{tab}'!A{start}:{last_col}{end}","majorDimension":"ROWS","values":rows}

    def batch_get(self, areas):
        # Delegate heavy ranges to the verified paging adapter. Normal
        # ranges retain the existing batch endpoint and range validation.
        if any(any(a.startswith("'"+tab+"'!") for tab in ("RI3_NAR_RESULTS",TAB,RESEARCH)) for a in areas):
            return [self.get("/values/"+quote(area,safe=""),{"valueRenderOption":"FORMATTED_VALUE"})
                    for area in areas]
        return self._get("/values:batchGet", {"ranges":areas,"valueRenderOption":"FORMATTED_VALUE"})["valueRanges"]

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
        # Existing single writer, only explicit non-source destinations.
        if (tab, coords) not in ((TAB,"A:E"),(RESEARCH,"A:M"),("レース予想","A:S"),("結果・敗因分析","A:P")):
            raise ValueError("unapproved destination")
        if tab in ("レース予想","結果・敗因分析") and not self.active:
            raise ValueError("unapproved destination")
        return self.request("POST", encoded(tab,coords)+":append",
            params={"valueInputOption":"RAW","insertDataOption":"INSERT_ROWS"},
            json={"majorDimension":"ROWS","values":rows})

    def append_operation(self, tab, coords, rows):
        width={"レース予想":19,"結果・敗因分析":16}.get(tab)
        if not self.active or not width or any(len(r)!=width for r in rows):
            raise ValueError("invalid or unlocked operation")
        rows=[[str(v) for v in r] for r in rows]
        receipt=self.append(tab,coords,rows)
        area=receipt["updates"]["updatedRange"]
        match=re.fullmatch(r"(?:'"+re.escape(tab)+r"'|"+re.escape(tab)+r")!A([1-9][0-9]*):"+coords[-1]+r"([1-9][0-9]*)",area)
        if not match or int(match[2])-int(match[1])+1!=len(rows):
            raise RuntimeError("invalid operation receipt")
        rr=self.get(encoded(tab,"A"+match[1]+":"+coords[-1]+match[2]),{"valueRenderOption":"UNFORMATTED_VALUE"})
        if rr.get("values")!=rows:raise RuntimeError("operation reread mismatch")

    def record_progress(self, state, *, verify=False):
        self.latest = dict(state)
        # Private canonical state, including coverage and interrupted receipts.
        detail = json.dumps({"domain":self.domain,**self.resume_info,**state},ensure_ascii=False,sort_keys=True,separators=(",",":"))
        parts = [detail[i:i+12000] for i in range(0,len(detail),12000)]
        stamp = now()
        rows = [[self.run_id,stamp,state["stage"],f"{i+1}/{len(parts)}",part] for i,part in enumerate(parts)]
        receipt = self.append(TAB,"A:E",rows)
        if verify:
            # Exact independent read of the appended journal event; never resend
            # an uncertain write. The response is not itself readback evidence.
            area = receipt["updates"]["updatedRange"]
            match = re.fullmatch(r"(?:'RI3研究実行管理'|RI3研究実行管理)!A([1-9][0-9]*):E([1-9][0-9]*)",area)
            if not match or int(match[2])-int(match[1])+1 != len(rows):
                raise RuntimeError("invalid evidence journal receipt")
            reread = self.get(encoded(TAB,f"A{match[1]}:E{match[2]}"),{"valueRenderOption":"UNFORMATTED_VALUE"})
            if reread.get("values") != rows:
                raise RuntimeError("model evidence independent reread mismatch")

    def persist_model_evidence(self, result):
        evidence = result["prediction_evidence"]
        if not evidence:
            return
        sources = result["model_card_sources"]
        if not set(evidence) <= set(sources):
            raise ValueError("model evidence missing card provenance")
        final = dict(self.latest)
        self.record_progress({**final,"stage":"model_evidence_journal_pending"})
        private = {key:{"source":sources[key],"evidence":value,
                        "prediction_authorized":False}
                   for key,value in evidence.items()}
        # Candidate evidence only: no official prediction/verification writes.
        self.record_progress({**final,"stage":"model_evidence_journal",
            "model_evidence":private,"prediction_authorized":False},verify=True)
        self.record_progress({**final,"model_evidence_independent_reread":True,
            "model_evidence_journal_count":len(private)})

    def append_raw(self, row):
        self.append_raw_rows([row])

    def append_raw_rows(self, rows):
        if (not self.active or not rows or any(len(row)!=13 or row[0]!=row[12]
                or not isinstance(row[0],str) or not re.fullmatch(r"RI3-RESEARCH-[0-9a-f]{64}",row[0]) for row in rows)
                or len({row[0] for row in rows})!=len(rows)):
            raise ValueError("invalid or unlocked research append")
        self.append(RESEARCH,"A:M",rows)

def last_domain_state(rows, domain):
    """Use the latest complete journal event for this domain, not a partial chunk."""
    if not rows or rows[0] != HEADER:
        raise ValueError("management header mismatch")
    end = len(rows)
    while end > 1:
        row = rows[end-1]
        if len(row) != 5:
            raise ValueError("invalid management journal row")
        match = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)",row[3])
        if not match:
            raise ValueError("invalid journal partition")
        index, total = map(int,match.groups())
        if index != total or total >= end:
            raise ValueError("incomplete journal event")
        parts = rows[end-total:end]
        if any(len(p)!=5 or p[:3]!=row[:3] or p[3]!=f"{i+1}/{total}" for i,p in enumerate(parts)):
            raise ValueError("journal partition mismatch")
        # Independent rebuild checkpoints use one JSON envelope per part.
        if row[0].startswith("RI3-REBUILD-") and row[2] in (
                "rebuild_retrospective_model_v1","rebuild_card_model_v1","rebuild_replay_v1"):
            end -= total
            continue
        state = json.loads("".join(p[4] for p in parts))
        if state.get("domain")==domain:
            return row[0],state
        end -= total
    return None

def resume_factors(adapter, default):
    if os.environ.get("GITHUB_EVENT_NAME") not in ("schedule","workflow_run"):
        return default
    rows = adapter.get(encoded(TAB,"A:E"), {"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
    previous = last_domain_state(rows,adapter.domain)
    if not previous:
        return default
    key, state = previous
    stage = state.get("stage","")
    if stage.startswith("research_saved_and_reread") or stage=="no_eligible_factor_observations":
        return default
    selected = state.get("selected_factors")
    if not selected or not isinstance(selected,list) or len(set(selected))!=len(selected) or any(f not in FACTOR_NAMES for f in selected):
        # A resume record itself may have been interrupted before a new source read.
        selected = state.get("resume_selected_factors")
    if not selected or not isinstance(selected,list) or len(set(selected))!=len(selected) or any(f not in FACTOR_NAMES for f in selected):
        return default
    pending = state.get("pending_ids", state.get("resume_pending_ids", []))
    adapter.resume_info = {"resume_from_run":key,"resume_from_stage":stage,
        "resume_selected_factors":selected,"resume_pending_ids":pending,
        "resume_method":"fresh full source and deterministic ID preflight; changed snapshot IDs remain unconfirmed"}
    return selected

def execute():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        domain, factors = intent(os.environ, json.load(f))
    adapter = Adapter(Ledger(), os.environ["GITHUB_RUN_ID"] + "/" + os.environ["GITHUB_RUN_ATTEMPT"], domain)
    adapter.ensure_management()
    if factors == ["operation"]:
        op=run_operations(adapter,now())
        return True, op["forecast_runners"]+op["verification_runners"], 0
    factors = resume_factors(adapter, factors)
    if os.environ.get("GITHUB_EVENT_NAME") in ("schedule","workflow_run"):
        run_operations(adapter,now())
    result = run_private_research(get=adapter.get, batch_get=adapter.batch_get,
        record_progress=adapter.record_progress, clock=now,
        source_url="https://docs.google.com/spreadsheets/d/"+os.environ["JRA_SHEET_ID"]+"/edit",
        factors=factors, writer_context=adapter.writer_context, append_raw=adapter.append_raw,
        append_raw_rows=adapter.append_raw_rows, chunk=None)
    if result["stage"].startswith("research_saved_and_reread"):
        adapter.persist_model_evidence(result)
    receipts = result["receipts"]
    if adapter.resume_info:
        pending = adapter.resume_info["resume_pending_ids"]
        adapter.record_progress({**adapter.latest,"prior_pending_verified_ids":[k for k in pending if k in receipts],
            "prior_pending_unconfirmed_ids":[k for k in pending if k not in receipts]})
    # No IDs, source rows, research content or coverage details in public logs.
    saved = sum(v.startswith("SAVED_VERIFIED") for v in receipts.values())
    already = sum(v == "ALREADY_PRESENT_VERIFIED" for v in receipts.values())
    ok = result["stage"].startswith("research_saved_and_reread") and bool(receipts)
    return ok, saved, already


INTAKE_JOBS={
    "RI3 independent JRA intake":("JRA",{"scheduled","backfill"}),
    "RI3 JRA prerace boundary":("JRA",{"scheduled","capture"}),
    "RI3 NAR CSV local acceptance tests":("NAR",{"owner-archive-save","owner-prerace-save","bulletin"}),
}
INTAKE_SUMMARIES={
    "RI3_RUN_SUMMARY":"saved","RI3_BACKFILL_SUMMARY":"saved","RI3_PRERACE_RUN_SUMMARY":"saved",
    "NAR_OWNER_ARCHIVE_SAVED":"saved","NAR_PRERACE_LIMITED_ACCEPTED":"saved","NAR_BULLETIN_COMPLETE":"writes",
}
def intake_has_new_saves(lines):
    for line in lines:
        try:d=json.loads(line)
        except (ValueError,TypeError):continue
        if not isinstance(d,dict):continue
        key=INTAKE_SUMMARIES.get(d.get("status"))
        if key and type(d.get(key)) is int and d[key]>0:return True
        if d.get("receipt") in ("VERIFIED_SAVED","VERIFIED_AFTER_UNKNOWN_RESPONSE"):return True
    return False

def after_intake(domain,path):
    env=os.environ
    config=INTAKE_JOBS.get(env.get("GITHUB_WORKFLOW"))
    if (env.get("GITHUB_ACTIONS")!="true" or env.get("GITHUB_REF")!="refs/heads/main"
            or env.get("GITHUB_EVENT_NAME") not in ("push","schedule","workflow_dispatch")
            or not env.get("GITHUB_REPOSITORY_OWNER") or env.get("GITHUB_ACTOR")!=env.get("GITHUB_REPOSITORY_OWNER")
            or not config or config[0]!=domain or env.get("GITHUB_JOB") not in config[1]):
        raise ValueError("intake handoff not authorized")
    # Called inside the existing intake job, which already owns the common
    # concurrency lock. No second workflow, credentials or new schedule.
    with open(path,encoding="utf-8") as receipt:
        if not intake_has_new_saves(receipt):return None
    adapter=Adapter(Ledger(),env["GITHUB_RUN_ID"]+"/"+env["GITHUB_RUN_ATTEMPT"],domain)
    adapter.ensure_management()
    return run_operations(adapter,now())

def safe_error(exc):
    # Only whitelisted method/status codes may be logged; no private cell
    # contents, URL, credentials or arbitrary exception text.
    message = str(exc)
    if re.fullmatch(r"Sheets (GET|POST) HTTP [1-5][0-9]{2}",message):
        return message
    return type(exc).__name__

def self_test():
    operations_self_test()
    assert intake_has_new_saves(['{"status":"RI3_BACKFILL_SUMMARY","saved":2}'])
    assert not intake_has_new_saves(['{"status":"RI3_RUN_SUMMARY","saved":0}','{"receipt":"ALREADY_PRESENT_VERIFIED"}'])
    assert intake_has_new_saves(['{"receipt":"VERIFIED_AFTER_UNKNOWN_RESPONSE"}'])
    from unittest.mock import patch
    env = {"GITHUB_ACTIONS":"true","GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"push",
           "GITHUB_REPOSITORY_OWNER":"owner","GITHUB_ACTOR":"owner","GITHUB_SHA":"abc"}
    evt = {"ref":"refs/heads/main","after":"abc","head_commit":{"id":"abc","message":"RI3-RESEARCH-PRODUCTION: JRA frame"}}
    assert intent(env,evt) == ("JRA",["frame"])
    # Every registered theme must be accepted by the existing explicit owner intent grammar.
    for factor in FACTOR_NAMES:
        one={**evt,"head_commit":{"id":"abc","message":"RI3-RESEARCH-PRODUCTION: NAR "+factor}}
        assert intent(env,one)==("NAR",[factor])
    for key,val in (("GITHUB_ACTOR","other"),("GITHUB_REF","refs/heads/test"),("GITHUB_EVENT_NAME","pull_request")):
        try: intent({**env,key:val},evt)
        except ValueError: pass
        else: raise AssertionError("invalid event accepted")
    for cron, domain in (("30 14 * * *","JRA"),("30 15 * * *","NAR"),("10 18 * * *","JRA"),("10 19 * * *","NAR")):
        selected = intent({**env,"GITHUB_EVENT_NAME":"schedule"},{"schedule":cron})
        assert selected[0] == domain and selected[1][0] in FACTOR_NAMES
    try: intent({**env,"GITHUB_EVENT_NAME":"schedule"},{"schedule":"* * * * *"})
    except ValueError: pass
    else: raise AssertionError("unapproved schedule accepted")
    a = Adapter(None,"test","JRA")
    old = ["old","stamp","save_incomplete","1/1",json.dumps({"domain":"JRA","stage":"save_incomplete","selected_factors":["frame"],"pending_ids":["id"]})]
    other = ["other","stamp","done","1/1",json.dumps({"domain":"NAR","stage":"research_saved_and_reread"})]
    assert last_domain_state([HEADER,old,other],"JRA")[0] == "old"
    independent=[["RI3-REBUILD-MODEL-synthetic","stamp","rebuild_retrospective_model_v1",f"{i}/2","{}"] for i in (1,2)]
    assert last_domain_state([HEADER,old,other]+independent,"JRA")[0] == "old"
    with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"schedule"}), patch.object(a,"get",return_value={"values":[HEADER,old,other]}):
        assert resume_factors(a,["sire"]) == ["frame"] and a.resume_info["resume_pending_ids"] == ["id"]
    a.resume_info = {}
    # Synthetic pages with a missing trailing row in a middle range prove
    # exact physical positions, full population and final partial page.
    def page_get(path, params):
        area=unquote(path[len("/values/"):])
        lo,hi=map(int,re.search(r"!A([0-9]+):I([0-9]+)",area).groups())
        data=[[str(i)] for i in range(lo,hi+1)]
        if lo==1:data.pop()
        return {"range":area,"majorDimension":"ROWS","values":data}
    with patch.object(a,"_get",side_effect=page_get) as p:
        area="'RI3_NAR_RESULTS'!A1:I450"
        result=a.batch_get([area])[0]
        assert result["range"]==area and len(result["values"])==450
        assert result["values"][199]==[] and result["values"][200]==["201"]
        assert result["values"][-1]==["450"] and p.call_count==3
    with patch.object(a,"request",side_effect=[RuntimeError("Sheets GET HTTP 429"),{"ok":True}]),patch("time.sleep") as sleep:
        assert a._get("",{})=={"ok":True}
        sleep.assert_called_once_with(20)
    assert safe_error(RuntimeError("Sheets GET HTTP 403"))=="Sheets GET HTTP 403"
    assert safe_error(RuntimeError("private sensitive string"))=="RuntimeError"
    row = ["RI3-RESEARCH-"+"a"*64]+[""]*11+["RI3-RESEARCH-"+"a"*64]
    with patch.object(a,"request") as req:
        try: a.append_raw(row)
        except ValueError: pass
        else: raise AssertionError("unlocked write")
        with a.writer_context(): a.append_raw(row)
        assert req.call_args.args[0] == "POST" and req.call_args.kwargs["params"]["valueInputOption"] == "RAW"
        second = ["RI3-RESEARCH-"+"b"*64]+[""]*11+["RI3-RESEARCH-"+"b"*64]
        with a.writer_context():
            a.append_raw_rows([row,second])
            assert req.call_args.kwargs["json"]["values"]==[row,second]
            try: a.append_raw_rows([row,row])
            except ValueError: pass
            else: raise AssertionError("duplicate in multi-row append")
        a.record_progress({"stage":"test","pending_ids":["x"],"detail":"x"*24001})
        rows = req.call_args.kwargs["json"]["values"]
        assert len(rows)==3 and all(len(r)==5 for r in rows)
        try: a.append("RI3_JRA_RESULTS","A:I",[row])
        except ValueError: pass
        else: raise AssertionError("official ledger write accepted")
    synthetic={"prediction_evidence":{"race":{"state":"MODEL_EVIDENCE_READY",
        "ranked":[(1,0.7)],"research_ids":["synthetic"],"prediction_authorized":False}},
        "model_card_sources":{"race":{"domain":"NAR","ledger_payload_sha256":"synthetic"}}}
    a.latest={"stage":"research_saved_and_reread","selected_factors":["frame"]}
    written=[]
    def append_event(tab,coords,rows):
        assert (tab,coords)==(TAB,"A:E")
        written.append(rows)
        return {"updates":{"updatedRange":f"'{TAB}'!A2:E{len(rows)+1}"}}
    with patch.object(a,"append",side_effect=append_event),patch.object(a,"get",side_effect=lambda *args:{"values":written[-1]}):
        a.persist_model_evidence(synthetic)
        assert len(written)==3 and a.latest["model_evidence_independent_reread"]
        assert "model_evidence" not in a.latest
        stored=json.loads("".join(r[4] for r in written[1]))
        assert stored["model_evidence"]["race"]["evidence"]["ranked"]==[[1,0.7]]
        assert not stored["prediction_authorized"]
    with patch.object(a,"append",side_effect=append_event),patch.object(a,"get",return_value={"values":[]}):
        try: a.persist_model_evidence(synthetic)
        except RuntimeError: pass
        else: raise AssertionError("mismatched model evidence accepted")
    print("production adapter synthetic tests passed")

if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    elif len(sys.argv)==4 and sys.argv[1]=="after-intake":
        try:
            with open(os.devnull,"w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                result=after_intake(sys.argv[2],sys.argv[3])
            print("RI3 intake handoff: completed" if result is not None else "RI3 intake handoff: no new verified save")
        except Exception as exc:
            print("RI3 intake handoff incomplete: "+safe_error(exc))
            sys.exit(1)
    elif sys.argv[1:] == ["run"]:
        try:
            with open(os.devnull,"w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                ok, saved, already = execute()
            print("RI3 research: independently verified saved=%d existing=%d" % (saved,already))
            sys.exit(0 if ok else 1)
        except Exception as exc:
            print("RI3 research incomplete: " + safe_error(exc))
            sys.exit(1)
    else:
        sys.exit(2)
