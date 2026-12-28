"""Private formal-task orchestration; no CLI, credentials, or writer of its own."""
from urllib.parse import quote
from full_history_reader import (
    column, validated_block, read_all, summarize, snapshot_identity,
    factor_research_records, save_research_records, ResearchBatchIncomplete,
    FACTOR_NAMES, RESEARCH_HEADER,
)
from jra_research_reuse import build_am_research_context
from jra_research_prospective import (
    build_verification_queue, PREDICTION_HEADER, VALIDATION_HEADER,
)

def normalized(rows):
    # Only null is a Sheets blank; do not coerce numbers or infer values.
    return [["" if cell is None else cell for cell in row] for row in rows]

def run_private_research(*, get, batch_get=None, record_progress, clock,
                         source_url, factor, writer_context=None, append_raw=None,
                         chunk=None):
    """Execute one explicit factor over all sources, inside the formal task.

    get/batch_get are the authorized private Sheets callbacks. record_progress
    MUST persist to the existing private management record. clock returns an
    aware ISO timestamp. writer_context MUST acquire the existing exclusion
    for the entire independent preflight/append/readback; append_raw must
    append only to research A:M, using RAW. No lock is invented here.
    Returns PRIVATE context/queue/candidates; never log or publish them.
    A verification queue is not authorization to validate a forecast.
    """
    if factor not in FACTOR_NAMES or not callable(record_progress):
        raise ValueError("explicit factor and private progress callback required")
    if (writer_context is None) != (append_raw is None):
        raise ValueError("writer requires both exclusion and RAW append")
    state = {}
    def report(stage, **values):
        state.update(stage=stage, **values)
        record_progress(dict(state))
    report("metadata")
    try:
        meta = get("", {"fields":"sheets.properties(title,gridProperties(rowCount,columnCount))"})
        grids = {s["properties"]["title"]:s["properties"]["gridProperties"] for s in meta["sheets"]}
        def source(name, header, *, fresh=False):
            # Refresh bounds for every independent ledger reread.
            bounds = grids
            if fresh:
                m = get("", {"fields":"sheets.properties(title,gridProperties(rowCount,columnCount))"})
                bounds = {s["properties"]["title"]:s["properties"]["gridProperties"] for s in m["sheets"]}
            grid = bounds[name]
            width = len(header)
            if grid["columnCount"] < width or grid["rowCount"] < 1:
                raise ValueError("auxiliary source schema mismatch")
            area = f"'{name}'!A1:{column(width)}{grid['rowCount']}"
            r = get("/values/"+quote(area,safe=""),{"valueRenderOption":"FORMATTED_VALUE"})
            rows = normalized(validated_block(area,r,row_limit=grid["rowCount"],width=width))
            if not rows or rows[0] != header:
                raise ValueError("auxiliary source header mismatch")
            return rows
        report("read_auxiliary")
        history = source("研究・改善履歴", RESEARCH_HEADER)
        predictions = source("レース予想", PREDICTION_HEADER)
        validations = source("結果・敗因分析", VALIDATION_HEADER)
        report("read_all")
        headers = {}
        physical = {"RI3_JRA_RESULTS":None, "RI3_NAR_RESULTS":None}
        def cached_get(path, params):
            return get(path, params) if path else meta
        data = read_all(cached_get, chunk=chunk, batch_get=batch_get, headers=headers,
                        physical_rows=physical, progress=lambda e:report("read_all", coverage=e))
        observed_at = clock()
        report("aggregate")
        summary = summarize(data, headers=headers, private_details=True)
        period,digest = snapshot_identity(data,headers)
        rows = factor_research_records(summary,factor,observed_at=observed_at,
                  period=period,source_digest=digest,source_url=source_url)
        report("candidate_prepared", candidate_count=len(rows))
        context = build_am_research_context(history, observed_at)
        queue = build_verification_queue(predictions,validations,{
            league:normalized(physical["RI3_"+league+"_RESULTS"]) for league in ("JRA","NAR")
        },snapshot_at=observed_at)
        report("context_and_queue_prepared")
        receipts = {}
        if not rows:
            report("no_eligible_factor_observations")
        elif writer_context is None:
            report("save_blocked_no_existing_writer")
        else:
            report("writer_exclusion")
            with writer_context():
                report("save_and_independent_reread")
                receipts = save_research_records(rows,
                    lambda:source("研究・改善履歴",RESEARCH_HEADER,fresh=True),append_raw)
            report("research_saved_and_reread", receipts=receipts)
        return {"stage":state["stage"],"research_context":context,
                "verification_queue":queue,"candidates":rows,"receipts":receipts,
                "prediction_authorized":False,"verification_authorized":False}
    except ResearchBatchIncomplete as exc:
        report("save_incomplete", receipts=exc.receipts, pending_ids=exc.pending_ids)
        raise
    except Exception as exc:
        report("incomplete", failed_stage=state["stage"], error_type=type(exc).__name__)
        raise

def self_test():
    from contextlib import contextmanager
    from unittest.mock import patch
    from urllib.parse import unquote
    from full_history_reader import TABLES
    from jra_research_prospective import JRA_LEDGER_HEADER, NAR_LEDGER_HEADER
    import re
    tables={name:[["header"]] for name in TABLES}
    tables.update({"RI3_JRA_RESULTS":[JRA_LEDGER_HEADER], "RI3_NAR_RESULTS":[NAR_LEDGER_HEADER],
        "研究・改善履歴":[RESEARCH_HEADER.copy()], "レース予想":[PREDICTION_HEADER.copy()],
        "結果・敗因分析":[VALIDATION_HEADER.copy()]})
    # Real connector blank shape (null) must not cancel all research.
    pred=[""]*19
    pred[0]="unknown"; pred[14]=None; pred[15]=None
    tables["レース予想"].append(pred)
    record=["RI3-RESEARCH-"+"a"*64,"2026-01-01T12:00:00+09:00","","theme","hyp",
        "evidence","finding","improve","https://example.invalid/","2026-01-01","1","review","RI3-RESEARCH-"+"a"*64]
    calls=[]; events=[]; locked=False
    def get(path, params):
        if not path:
            return {"sheets":[{"properties":{"title":name,"gridProperties":{
                "rowCount":max(2,len(rows)),"columnCount":TABLES.get(name,len(rows[0]))}}}
                for name,rows in tables.items()]}
        area=unquote(path.removeprefix("/values/"))
        name,start,end=re.fullmatch(r"'(.+)'!A(\d+):[A-Z]+(\d+)",area).groups()
        calls.append(name)
        return {"range":area,"majorDimension":"ROWS","values":[r.copy() for r in tables[name][int(start)-1:int(end)]]}
    @contextmanager
    def lock():
        nonlocal locked
        assert not locked
        locked=True
        try:yield
        finally:locked=False
    def append(row):
        assert locked
        tables["研究・改善履歴"].append(row.copy())
    kwargs=dict(get=get,record_progress=events.append,clock=lambda:"2026-01-02T12:00:00+09:00",
                source_url="https://example.invalid/",factor="frame")
    # The real reader, actual context/queue, save/readback and exclusion run;
    # factor calculation is covered by full_history_reader.self_test.
    import sys
    with patch.object(sys.modules[__name__],"summarize",return_value={}), \
         patch.object(sys.modules[__name__],"snapshot_identity",return_value=("period","a"*64)), \
         patch.object(sys.modules[__name__],"factor_research_records",return_value=[record]):
        result=run_private_research(**kwargs)
        assert result["stage"]=="save_blocked_no_existing_writer" and len(tables["研究・改善履歴"])==1
        assert not result["verification_authorized"]
        assert calls.count("RI3_JRA_RESULTS")==1 and calls.count("RI3_NAR_RESULTS")==1
        result=run_private_research(**kwargs,writer_context=lock,append_raw=append)
        assert result["receipts"][record[0]]=="SAVED_VERIFIED" and not locked
        result=run_private_research(**kwargs,writer_context=lock,append_raw=append)
        assert result["receipts"][record[0]]=="ALREADY_PRESENT_VERIFIED"
        assert len(tables["研究・改善履歴"])==2
        tables["研究・改善履歴"].pop()
        def uncertain(row):
            append(row)
            raise TimeoutError("unknown")
        result=run_private_research(**kwargs,writer_context=lock,append_raw=uncertain)
        assert result["receipts"][record[0]]=="SAVED_VERIFIED_AFTER_UNKNOWN_RESPONSE"
        assert events[-1]["stage"]=="research_saved_and_reread"
        tables["研究・改善履歴"].pop()
        # Direct saver failure receipt tested below without altering callbacks.
        stored=[RESEARCH_HEADER.copy()]
        reads=0
        def failed_read():
            nonlocal reads
            reads+=1
            if reads>1: raise TimeoutError("unknown readback")
            return stored
        try:
            save_research_records([record],failed_read,stored.append)
        except ResearchBatchIncomplete as exc:
            assert exc.receipts=={} and exc.pending_ids==[record[0]]
        else:
            raise AssertionError("unknown readback reported complete")

if __name__ == "__main__":
    self_test()
