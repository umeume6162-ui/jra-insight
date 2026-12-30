"""Private formal-task orchestration; no CLI, credentials, or writer of its own."""
from urllib.parse import quote
from full_history_reader import (
    column, validated_block, read_all, summarize, snapshot_identity,
    factor_research_records, save_research_records, ResearchBatchIncomplete,
    FACTOR_NAMES, RESEARCH_HEADER,
)
from jra_research_reuse import build_am_research_context
from full_history_incremental import make_holdouts
from full_history_journal import HEADER as JOURNAL_HEADER, outcome_records
from full_history_model import NAME as MODEL_FACTOR, model_records, nar_model_records, card_form_ablation, score_saved_cards, prediction_handoff, stamp, date
from jra_research_prospective import (
    build_verification_queue, PREDICTION_HEADER, VALIDATION_HEADER,
)

def normalized(rows):
    # Only null is a Sheets blank; do not coerce numbers or infer values.
    return [["" if cell is None else cell for cell in row] for row in rows]

def run_private_research(*, get, batch_get=None, record_progress, clock,
                         source_url, factor=None, factors=None, writer_context=None, append_raw=None,
                         append_raw_rows=None, chunk=None):
    """Execute explicit factor(s) over one full source snapshot, inside the formal task.

    Pass factor for backward compatibility or factors for a batch, never both.
    Each selected factor is accounted for even if no observations exist.

    get/batch_get are the authorized private Sheets callbacks. record_progress
    MUST persist to the existing private management record. clock returns an
    aware ISO timestamp. writer_context MUST acquire the existing exclusion
    for the entire independent preflight/append/readback; append_raw must
    append only to research A:M, using RAW. Optional append_raw_rows uses
    the same destination and lock, with byte-bounded request groups. No lock is invented here.
    Returns PRIVATE context/queue/candidates; never log or publish them.
    A local auxiliary validation/timeout failure is recorded by stage.
    Missing research history/context blocks saving; prediction/validation
    context failure only postpones verification. Access denials or incomplete
    core reads stop instead. A verification queue is not authorization to
    validate a forecast.
    """
    if (factor is None) == (factors is None):
        raise ValueError("select factor or factors, not both")
    if factors is not None and not isinstance(factors, (list, tuple)):
        raise ValueError("factors must be an explicit sequence")
    selected = (factor,) if factors is None else tuple(factors)
    if (not selected or any(not isinstance(f, str) or f not in FACTOR_NAMES for f in selected)
            or len(set(selected)) != len(selected) or not callable(record_progress)):
        raise ValueError("explicit distinct factors and private progress callback required")
    if (writer_context is None) != (append_raw is None) or (append_raw_rows is not None and (writer_context is None or not callable(append_raw_rows))):
        raise ValueError("writer requires both exclusion and RAW append")
    state = {}
    def report(stage, **values):
        state.update(stage=stage, **values)
        record_progress(dict(state))
    auxiliary_failures = {}
    def auxiliary(stage, call):
        # A local schema/timeout failure must not prevent independent reads
        # and aggregation. Authorization denials and unclassified transport
        # errors are deliberately not caught. No retry or alternate route.
        try:
            return call()
        except (ValueError, KeyError, TypeError, TimeoutError) as exc:
            auxiliary_failures[stage] = type(exc).__name__
            report("auxiliary_incomplete", auxiliary_failures=dict(auxiliary_failures))
            return None
    report("metadata", selected_factors=list(selected))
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
        history = auxiliary("read_research_history", lambda:source("研究・改善履歴", RESEARCH_HEADER))
        predictions = auxiliary("read_predictions", lambda:source("レース予想", PREDICTION_HEADER))
        validations = auxiliary("read_validations", lambda:source("結果・敗因分析", VALIDATION_HEADER))
        report("read_all")
        headers = {}
        physical = {"RI3_JRA_RESULTS":None, "RI3_NAR_RESULTS":None}
        def cached_get(path, params):
            return get(path, params) if path else meta
        data = read_all(cached_get, chunk=chunk, batch_get=batch_get, headers=headers,
                        physical_rows=physical, progress=lambda e:report("read_all", coverage=e))
        observed_at = clock()
        report("aggregate")
        record_view={}
        summary = summarize(data, headers=headers, private_details=True, record_view=record_view)
        period,digest = snapshot_identity(data,headers)
        rows = []
        factor_counts = {}
        for selected_factor in selected:
            report("prepare_factor", current_factor=selected_factor,
                   factor_candidate_counts=dict(factor_counts))
            if selected_factor == MODEL_FACTOR:
                factor_counts[selected_factor]=0
                continue
            generated = factor_research_records(summary,selected_factor,observed_at=observed_at,
                        period=period,source_digest=digest,source_url=source_url)
            rows.extend(generated)
            factor_counts[selected_factor] = len(generated)
        report("candidate_prepared", candidate_count=len(rows),
               current_factor=None, factor_candidate_counts=dict(factor_counts))
        context = (auxiliary("research_context", lambda:build_am_research_context(history, observed_at))
                   if history is not None else None)
        queue = (auxiliary("verification_queue", lambda:build_verification_queue(predictions,validations,{
            league:normalized(physical["RI3_"+league+"_RESULTS"]) for league in ("JRA","NAR")
        },snapshot_at=observed_at)) if predictions is not None and validations is not None else None)
        # Persist only workflow eligibility counts, not prediction content.
        # The queue remains a review handoff and does not authorize verification.
        if queue is not None and context is not None:
            report("verification_eligibility_review",
                verification_counts=queue["counts"],
                verification_authorized=False,
                research_reference_count=context["reference_count"],
                research_reference_counts=context["counts"],
                actual_prediction_reuse=False)
        if context is not None and MODEL_FACTOR in selected:
            model_result=auxiliary("model_research",lambda:model_records(data,headers,context,observed_at=observed_at,source_url=source_url))
            if model_result is not None:
                model_rows, model_status = model_result
                rows.extend(model_rows)
                factor_counts[MODEL_FACTOR]=len(model_rows)
                report("model_replay_prepared",model_status=model_status,
                       candidate_count=len(rows),factor_candidate_counts=dict(factor_counts))
            nar_result=auxiliary("nar_model_research",lambda:nar_model_records(record_view,context,observed_at=observed_at,source_url=source_url))
            if nar_result is not None:
                nar_rows,nar_status=nar_result
                rows.extend(nar_rows)
                factor_counts[MODEL_FACTOR]+=len(nar_rows)
                report("nar_model_replay_prepared",nar_model_status=nar_status,
                       candidate_count=len(rows),factor_candidate_counts=dict(factor_counts))
            form_result=auxiliary("card_form_ablation",lambda:card_form_ablation(record_view,context,observed_at=observed_at,source_url=source_url))
            if form_result is not None:
                form_rows,form_status=form_result
                rows.extend(form_rows)
                factor_counts[MODEL_FACTOR]=factor_counts.get(MODEL_FACTOR,0)+len(form_rows)
                report("card_form_ablation_prepared",form_status=form_status,
                       candidate_count=len(rows),factor_candidate_counts=dict(factor_counts))
        # Reuse previously saved models on future cards; never use current outcomes.
        card_scores={}
        card_sources={}
        if history is not None:
            def score_future():
                cards=[]
                now=stamp(observed_at)
                for domain in ("JRA","NAR"):
                    for row in data.get("RI3_"+domain+"_PRERACE",[]):
                        try:
                            day=date.fromisoformat(row[1])
                            if day<=now.date() or stamp(row[6])>now: continue
                            payload=__import__("json").loads(row[7])
                            card=payload["card"] if domain=="JRA" else payload["capture"]["payload"]
                            cards.append((domain,row[0],day,card))
                            card_sources[row[0]]={"domain":domain,"target_day":day.isoformat(),
                                "source_observed_at":row[6],"ledger_payload_sha256":row[8],
                                "score_observed_at":observed_at,
                                "temporal_certification":"NOT_INDEPENDENTLY_CERTIFIED_FOR_FORECAST"}
                        except (ValueError,KeyError,TypeError,IndexError):
                            continue
                return score_saved_cards(history,cards,now)
            card_scores=auxiliary("saved_model_card_scoring",score_future) or {}
            report("saved_model_card_scoring",
                model_card_count=len(card_scores),
                model_scored_card_count=sum(x["state"]=="SCORED" for x in card_scores.values()),
                model_scored_runner_count=sum(x.get("scored_runners",0) for x in card_scores.values()))
        prediction_evidence={key:prediction_handoff(value) for key,value in card_scores.items()}
        report("prediction_evidence_prepared",
            model_evidence_ready=sum(x["state"]=="MODEL_EVIDENCE_READY" for x in prediction_evidence.values()),
            model_evidence_full_field=sum(x.get("full_field",False) for x in prediction_evidence.values()))
        ordinary=[f for f in selected if f!=MODEL_FACTOR]
        if context is not None and record_view and ordinary:
            later = auxiliary("later_period_research", lambda:make_holdouts(context,record_view,ordinary,
                period=period,source_digest=digest,observed_at=observed_at,source_url=source_url))
            if later is not None:
                extra, statuses=later
                rows.extend(extra)
                report("later_period_research_prepared", later_period_status=statuses, candidate_count=len(rows))
        if context is not None and MODEL_FACTOR in selected:
            journal = auxiliary("read_candidate_journal",lambda:source("RI3研究実行管理",JOURNAL_HEADER))
            if journal is not None:
                review = auxiliary("candidate_outcome_research",lambda:outcome_records(journal,data,
                    observed_at=observed_at,source_url=source_url))
                if review is not None:
                    extra, status = review
                    rows.extend(extra)
                    report("candidate_outcome_research_prepared",candidate_outcome_status=status,
                           candidate_count=len(rows))
        receipts = {}
        if context is None:
            # History/corrections must be established before independent
            # research can be saved. Verification context is a separate gate.
            report("candidate_prepared_auxiliary_incomplete",
                   auxiliary_failures=dict(auxiliary_failures))
        elif not rows:
            report("no_eligible_factor_observations")
        elif writer_context is None:
            report("context_and_queue_prepared" if queue is not None else "verification_context_incomplete")
            report("save_blocked_no_existing_writer")
        else:
            report("context_and_queue_prepared" if queue is not None else "verification_context_incomplete")
            report("writer_exclusion")
            with writer_context():
                report("save_and_independent_reread")
                receipts = save_research_records(rows,
                    lambda:source("研究・改善履歴",RESEARCH_HEADER,fresh=True),append_raw,append_rows=append_raw_rows)
            report("research_saved_and_reread" if queue is not None else
                   "research_saved_and_reread_verification_pending", receipts=receipts)
        return {"stage":state["stage"],"research_context":context,
                "verification_queue":queue,"verification_queue_prepared":queue is not None,
                "prediction_evidence":prediction_evidence,"model_card_sources":card_sources,"saved_model_card_scores":card_scores,"candidates":rows,"receipts":receipts,"factor_candidate_counts":factor_counts,
                "auxiliary_failures":dict(auxiliary_failures),
                "prediction_authorized":False,"verification_authorized":False}
    except ResearchBatchIncomplete as exc:
        report("save_incomplete", receipts=exc.receipts, pending_ids=exc.pending_ids)
        raise
    except Exception as exc:
        report("incomplete", failed_stage=state["stage"], error_type=type(exc).__name__)
        raise

def self_test():
    from full_history_model import self_test as model_self_test
    model_self_test()
    from full_history_journal import self_test as journal_self_test
    journal_self_test()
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
        for tab, failure in (("研究・改善履歴","read_research_history"),
                             ("レース予想","read_predictions"),
                             ("結果・敗因分析","read_validations")):
            original=tables[tab][0]
            tables[tab][0]=["invalid header"]
            result=run_private_research(**kwargs,writer_context=lock,append_raw=append)
            tables[tab][0]=original
            assert result["auxiliary_failures"]=={failure:"ValueError"}
            assert result["candidates"]==[record] and not result["verification_authorized"]
            if tab=="研究・改善履歴":
                assert result["stage"]=="candidate_prepared_auxiliary_incomplete"
                assert not result["receipts"]
            else:
                assert result["stage"]=="research_saved_and_reread_verification_pending"
                assert not result["verification_queue_prepared"]
                assert result["receipts"][record[0]]=="SAVED_VERIFIED"
                tables["研究・改善履歴"].pop()
            assert len(tables["研究・改善履歴"])==1 and not locked
        for fn, stage in (("build_am_research_context","research_context"),
                          ("build_verification_queue","verification_queue")):
            with patch.object(sys.modules[__name__],fn,side_effect=ValueError("invalid synthetic context")):
                result=run_private_research(**kwargs,writer_context=lock,append_raw=append)
                assert result["auxiliary_failures"]=={stage:"ValueError"}
                assert result["candidates"]==[record] and not result["verification_authorized"]
                if stage=="research_context":
                    assert result["stage"]=="candidate_prepared_auxiliary_incomplete"
                    assert not result["receipts"]
                else:
                    assert result["stage"]=="research_saved_and_reread_verification_pending"
                    assert not result["verification_queue_prepared"]
                    assert result["receipts"][record[0]]=="SAVED_VERIFIED"
                    tables["研究・改善履歴"].pop()
        def timed_out(path,params):
            if path and "レース予想" in unquote(path):
                raise TimeoutError("synthetic auxiliary timeout")
            return get(path,params)
        result=run_private_research(**{**kwargs,"get":timed_out},writer_context=lock,append_raw=append)
        assert result["stage"]=="research_saved_and_reread_verification_pending"
        assert result["auxiliary_failures"]=={"read_predictions":"TimeoutError"}
        assert result["receipts"][record[0]]=="SAVED_VERIFIED"
        assert not result["verification_queue_prepared"] and not result["verification_authorized"]
        tables["研究・改善履歴"].pop()
        result=run_private_research(**{**kwargs,"get":timed_out})
        assert result["stage"]=="save_blocked_no_existing_writer"
        assert not result["receipts"] and len(tables["研究・改善履歴"])==1
        def core_timeout(path,params):
            if path and "RI3_JRA_RESULTS" in unquote(path):
                raise TimeoutError("synthetic core timeout")
            return get(path,params)
        try:
            run_private_research(**{**kwargs,"get":core_timeout},writer_context=lock,append_raw=append)
        except TimeoutError:
            assert events[-1]["stage"]=="incomplete"
            assert events[-1]["failed_stage"]=="read_all"
            assert events[-1]["coverage"]["remaining_ranges"]>0
            assert not locked and len(tables["研究・改善履歴"])==1
        else:
            raise AssertionError("incomplete core read accepted")
        def denied(path,params):
            if path: raise PermissionError("simulated access denial")
            return get(path,params)
        try:
            run_private_research(**{**kwargs,"get":denied},writer_context=lock,append_raw=append)
        except PermissionError:
            assert events[-1]["stage"]=="incomplete" and not locked
        else:
            raise AssertionError("explicit access denial swallowed")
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
        # Several factors share one physical read and one locked save batch.
        record2=record.copy()
        record2[0]=record2[12]="RI3-RESEARCH-"+"b"*64
        def factor_fixture(summary,factor,**kwargs):
            return {"frame":[record],"sire":[record2],"dam":[]}[factor]
        before=len(calls)
        batch_kwargs={k:v for k,v in kwargs.items() if k!="factor"}
        with patch.object(sys.modules[__name__],"factor_research_records",side_effect=factor_fixture):
            result=run_private_research(**batch_kwargs,factors=["frame","sire","dam"],
                         writer_context=lock,append_raw=append)
            assert result["factor_candidate_counts"]=={"frame":1,"sire":1,"dam":0}
            assert result["receipts"]=={record[0]:"SAVED_VERIFIED",record2[0]:"SAVED_VERIFIED"}
            assert calls[before:].count("RI3_JRA_RESULTS")==calls[before:].count("RI3_NAR_RESULTS")==1
            assert calls[before:].count("研究・改善履歴")==3
            assert not locked and not result["prediction_authorized"]
            result=run_private_research(**batch_kwargs,factors=["frame","sire","dam"],
                         writer_context=lock,append_raw=append)
            assert result["receipts"]=={record[0]:"ALREADY_PRESENT_VERIFIED",record2[0]:"ALREADY_PRESENT_VERIFIED"}
            assert len(tables["研究・改善履歴"])==3
            del tables["研究・改善履歴"][1:]
        for invalid in ([],["frame","frame"],["unknown"],"frame"):
            try:
                run_private_research(**batch_kwargs,factors=invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid multi-factor request accepted")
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

