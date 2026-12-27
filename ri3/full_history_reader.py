"""Private read-only Sheets adapter; output aggregate counts only."""
import json
import os
import time
import random
from urllib.parse import quote
from full_history_foundation import build
from full_history_links import integrate
from full_history_received import join_received, join_jra_prerace
from full_history_metrics import analyze

TABLES = {"RI3_JRA_RESULTS":9,"RI3_NAR_RESULTS":9,"RI3_JRA_PRERACE":9,
          "RI3_NAR_PRERACE":9,"全出走馬成績":27,"全レース台帳":26,
          "馬マスター":13,"出走馬データ":26,"コースマスター":15,
          "騎手マスター":7,"調教師マスター":7,"生産者マスター":6,"血統・関係者分析":17,"コース・馬場分析":16}

def column(n):
    out = ""
    while n:
        n, r = divmod(n-1,26)
        out = chr(65+r)+out
    return out

def range_identity(area):
    """Compare complete A1 coordinates, accepting optional sheet-name quoting."""
    import re
    if not isinstance(area, str) or "!" not in area:
        raise ValueError("missing response range identity")
    sheet, coords = area.rsplit("!", 1)
    if sheet.startswith("'") and sheet.endswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    if not sheet or not re.fullmatch(r"[A-Z]+[1-9][0-9]*:[A-Z]+[1-9][0-9]*", coords):
        raise ValueError("invalid response range identity")
    return sheet, coords

def validated_block(expected, response, *, row_limit, width):
    if not isinstance(response, dict) or range_identity(response.get("range")) != range_identity(expected):
        raise ValueError("response range identity mismatch")
    if response.get("majorDimension", "ROWS") != "ROWS":
        raise ValueError("response is not row-major")
    # Sheets legitimately omits values for an entirely empty range and
    # trailing blank cells. Never truncate a response that exceeds its bounds.
    values = response.get("values", [])
    if (not isinstance(values, list) or len(values) > row_limit
        or any(not isinstance(row, list) or len(row)>width for row in values)):
        raise ValueError("response exceeds requested range bounds")
    return values

def read_all(get, *, chunk=200, progress=None, headers=None, batch_get=None):
    if chunk < 1:
        raise ValueError("invalid chunk")
    meta = get("", {"fields":"sheets.properties(title,gridProperties(rowCount,columnCount))"})
    grids = {s["properties"]["title"]:s["properties"]["gridProperties"] for s in meta["sheets"]}
    data = {}
    coverage = {}
    for name,width in TABLES.items():
        grid = grids[name]
        if grid["columnCount"] < width or grid["rowCount"] < 1:
            raise ValueError("source schema width or row count mismatch")
        coverage[name] = {"total_grid_rows":grid["rowCount"], "processed_grid_rows":0,
                          "nonempty_rows":0, "total_ranges":(grid["rowCount"]+chunk-1)//chunk,
                          "processed_ranges":0}
    total_ranges = sum(v["total_ranges"] for v in coverage.values())
    processed_ranges = 0
    def emit(name=None):
        if progress is not None:
            current = coverage[name] if name is not None else {}
            progress({"table":name, **current, "processed_ranges":processed_ranges,
                      "total_ranges":total_ranges, "remaining_ranges":total_ranges-processed_ranges,
                      "table_coverage":{k:dict(v) for k,v in coverage.items()}})
    emit()
    for name,width in TABLES.items():
        grid = grids[name]
        rows = []
        bounds = [(start, min(start+chunk-1,grid["rowCount"])) for start in range(1,grid["rowCount"]+1,chunk)]
        areas = [f"'{name}'!A{start}:{column(width)}{end}" for start,end in bounds]
        size = 4 if batch_get else 1
        for i in range(0, len(areas), size):
            group = areas[i:i+size]
            limits = bounds[i:i+size]
            if batch_get:
                result = batch_get(group)
                if not isinstance(result, list) or len(result) != len(group):
                    raise ValueError("batch response range count mismatch")
            else:
                result = [get("/values/"+quote(group[0],safe=""),{"valueRenderOption":"FORMATTED_VALUE"})]
            # Validate the entire batch before advancing any coverage.
            blocks = [validated_block(area, response, row_limit=end-start+1, width=width)
                      for area,response,(start,end) in zip(group,result,limits,strict=True)]
            for (start,end), values in zip(limits,blocks,strict=True):
                if start == 1 and (not values or not values[0] or not values[0][0]):
                    raise ValueError("missing source header")
                for offset,row in enumerate(values):
                    if start+offset == 1:
                        if headers is not None:
                            headers[name] = row
                        continue
                    if any(v not in ("",None) for v in row):
                        rows.append(row+[""]*(width-len(row)))
                processed_ranges += 1
                coverage[name].update(processed_grid_rows=end, nonempty_rows=len(rows),
                                      processed_ranges=coverage[name]["processed_ranges"]+1)
                emit(name)
        data[name] = rows
    return data

def summarize(data, headers=None):
    legacy_research_rows = []
    legacy_held = 0
    legacy_held_details = {}
    if headers is not None:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from jra_legacy_migration import inherited_plan
        now = datetime.now(ZoneInfo('Asia/Tokyo'))
        existing = {r[0]: r for r in data['RI3_JRA_RESULTS']}
        candidates, _, held = inherited_plan(
            [headers['全レース台帳']] + data['全レース台帳'],
            [headers['全出走馬成績']] + data['全出走馬成績'],
            existing, now.date(), now.isoformat(), held_details=legacy_held_details)
        legacy_research_rows = list(candidates.values())
        legacy_held = len(held)
    result = build({"JRA":data["RI3_JRA_RESULTS"] + legacy_research_rows,"NAR":data["RI3_NAR_RESULTS"]},
                   data["全出走馬成績"],data["全レース台帳"],legacy_held_keys=legacy_held_details)
    links = integrate(result["records"],data["馬マスター"],data["出走馬データ"])
    received = join_received(result["records"],data["RI3_NAR_PRERACE"])
    jra_cards = join_jra_prerace(result["records"],data["RI3_JRA_PRERACE"])
    from collections import Counter
    legacy_held_reason_counts=dict(Counter(legacy_held_details.values()))
    return {"research":analyze(result["records"]),"received_links":received,"jra_prerace_links":jra_cards,"master_history_links":links,"source_rows":{k:len(v) for k,v in data.items()},
            "result_races":result["race_count"],"legacy_research_only_races":len(legacy_research_rows),"legacy_held_races":legacy_held,"legacy_held_reasons":legacy_held_details,
            "legacy_held_reason_counts":legacy_held_reason_counts,
            "integration":result["counts"],
            "conflicts":len(result["conflicts"]),"prediction_authorized":False,
            "masters_and_prerace_integrated":False}

def research_record(summary, *, observed_at, period, source_digest, source_url):
    """Prepare an A:M research record; no write authority or prediction adoption."""
    import hashlib
    import re
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest) or not period or not observed_at:
        raise ValueError("research provenance required")
    if summary.get("prediction_authorized") is not False:
        raise ValueError("retrospective summary required")
    canonical = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(("RI3-retrospective-v1|" + source_digest + "|" + period + "|" + canonical).encode()).hexdigest()
    record_id = "RI3-RESEARCH-" + key
    row = [record_id, observed_at, "", "全期間事後研究・探索集計",
           "条件別の好走傾向を探索する", canonical,
           "探索研究・固定評価未採用", "独立検証後に採否判定",
           source_url, period, str(summary["result_races"]) + "R",
           "次回研究で適用条件・反例・時点を確認", record_id]
    if any(len(str(v)) > 45000 for v in row):
        raise ValueError("research record exceeds safe cell size; partition required")
    return row

RESEARCH_HEADER = ["記録ID","記録日時","レースID","テーマ","事前仮説","確認事実","検証結果","改善方針","根拠URL","データ期間","サンプル数","次回確認","知見ID"]

def save_research_record(row, read_rows, append_row):
    """Adapter contract: caller must hold existing writer exclusion.
    read_rows must independently fetch the entire A:M range, including header.
    append_row must target only the existing research sheet using RAW values.
    """
    if len(row) != 13 or not row[0].startswith("RI3-RESEARCH-") or row[0] != row[12]:
        raise ValueError("invalid research record")
    def find(*, exact=False):
        rows = read_rows()
        if not rows or rows[0] != RESEARCH_HEADER:
            raise ValueError("research header mismatch")
        matches = [r for r in rows[1:] if r and r[0] == row[0]]
        if len(matches) > 1:
            raise ValueError("duplicate research ID")
        if matches:
            same = (matches[0] == row) if exact else (matches[0][:1] + matches[0][2:] == row[:1] + row[2:])
            if not same:
                raise ValueError("research ID content conflict")
        return bool(matches)
    if find():
        return "ALREADY_PRESENT_VERIFIED"
    append_row(list(row))
    if not find(exact=True):
        raise RuntimeError("research save readback unconfirmed")
    return "SAVED_VERIFIED"

def prepare_snapshot_record(data, headers, summary, *, observed_at, source_url):
    """Bind the record to the actual input snapshot, not merely aggregate counts."""
    import hashlib
    from datetime import date
    dates = []
    for name in ("RI3_JRA_RESULTS", "RI3_NAR_RESULTS"):
        dates.extend(date.fromisoformat(r[1]) for r in data[name])
    # Include the legacy source window, even when some races remain held.
    legacy_header = headers["全レース台帳"]
    index = legacy_header.index("開催日")
    for row in data["全レース台帳"]:
        try:
            dates.append(date.fromisoformat(row[index]))
        except (ValueError, IndexError):
            continue
    if not dates:
        raise ValueError("no dated result source")
    digest = hashlib.sha256(json.dumps({"headers": headers, "data": data},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return research_record(summary, observed_at=observed_at,
        period=f"{min(dates).isoformat()}/{max(dates).isoformat()} (source window)",
        source_digest=digest, source_url=source_url)

def persist_progress(path, event):
    # Aggregate metadata only; never store source rows or credentials.
    import tempfile
    from pathlib import Path
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".progress-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(event, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def prepare_read_only(get, *, batch_get, progress, observed_at, source_url):
    """Return an A:M candidate and aggregate receipt inside the caller process.
    
    Only the authorized official research task may use the candidate with its
    existing private research writer. This function never writes to Sheets,
    emits raw data or authorizes prediction. Public CI must use only receipt.
    """
    headers = {}
    data = read_all(get, progress=progress, headers=headers, batch_get=batch_get)
    summary = summarize(data, headers=headers)
    record = prepare_snapshot_record(data, headers, summary,
        observed_at=observed_at, source_url=source_url)
    return record, acceptance_receipt(summary, record)

def acceptance_receipt(summary, record):
    """Explicit public-CI allowlist: no research values, labels or source URL."""
    if summary.get("prediction_authorized") is not False:
        raise ValueError("retrospective summary required")
    return {"status":"RI3_READ_ONLY_CANDIDATE_PREPARED",
            "prepared_research_id":record[0],
            "source_rows":dict(summary["source_rows"]),
            "result_races":summary["result_races"],
            "legacy_held_races":summary["legacy_held_races"],
            "legacy_held_reason_counts":dict(summary.get("legacy_held_reason_counts",{})),
            "legacy_held_rows_excluded":summary.get("integration",{}).get("legacy_held_rows_excluded",0),
            "jra_prerace_link_counts":dict(summary.get("jra_prerace_links",{})),
            "nar_received_link_counts":dict(summary.get("received_links",{})),
            "conflicts":summary["conflicts"],
            "prediction_authorized":False,"writes":0,
            "official_research_saved":False}

def live():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session = AuthorizedSession(credentials)
    base = "https://sheets.googleapis.com/v4/spreadsheets/"+os.environ["JRA_SHEET_ID"]
    def get(path,params):
        # Pace requests across the shared service-account quota.
        for attempt in range(7):
            time.sleep(1.25)
            response = session.get(base+path,params=params,timeout=60)
            if response.status_code == 200:
                return response.json()
            if response.status_code not in (429,500,502,503,504) or attempt == 6:
                raise RuntimeError("Sheets read failed: "+str(response.status_code))
            retry = response.headers.get("Retry-After","")
            delay = max(2**attempt, int(retry) if retry.isdecimal() else 0)
            time.sleep(delay + random.random())
        raise RuntimeError("unreachable")
    progress_path = os.environ.get('RI3_READ_PROGRESS_PATH')
    latest = {}
    def progress(event):
        import sys
        latest.update(event)
        if progress_path:
            persist_progress(progress_path, {'state': 'reading', **event})
        # Coverage is retained in the artifact; avoid repeating it in the log.
        print(json.dumps({'read_progress': {k:v for k,v in event.items() if k!="table_coverage"}}, ensure_ascii=False), file=sys.stderr, flush=True)
    def batch_get(areas):
        result = get('/values:batchGet', {'ranges': areas, 'valueRenderOption': 'FORMATTED_VALUE'})
        return result['valueRanges']
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        # The public repository's Actions job discards the private candidate.
        # It must not publish the research row or detailed summary as an artifact.
        _, receipt = prepare_read_only(get, batch_get=batch_get, progress=progress,
            observed_at=datetime.now(ZoneInfo('Asia/Tokyo')).isoformat(),
            source_url='https://docs.google.com/spreadsheets/d/' + os.environ['JRA_SHEET_ID'] + '/edit')
    except Exception as exc:
        if progress_path:
            persist_progress(progress_path, {'state':'read_or_summary_incomplete', **latest,
                                             'error_type':type(exc).__name__})
        # Unexpected parser errors can contain cell values. Do not log them
        # verbatim in the public repository.
        reason=str(exc)
        import re
        safe_reason=reason if re.fullmatch(r"Sheets read failed: [1-5][0-9]{2}",reason) else type(exc).__name__
        raise RuntimeError("RI3 read-only candidate incomplete: "+safe_reason) from None
    print(json.dumps(receipt,ensure_ascii=False))
    if progress_path:
        persist_progress(progress_path, {'state':'read_and_summary_complete', **latest, **receipt})

def self_test():
    from urllib.parse import unquote
    def get(path,params):
        if not path:
            return {"sheets":[{"properties":{"title":k,"gridProperties":{"rowCount":5,"columnCount":v}}} for k,v in TABLES.items()]}
        area = unquote(path.removeprefix("/values/"))
        if "A1:" in area:
            values=[["header"],["first"]]
        elif "A3:" in area:
            values=[[],["later"]]
        else:
            values=[["last"]]
        return {"range":area,"majorDimension":"ROWS","values":values}
    events = []
    data = read_all(get,chunk=2,progress=events.append)
    assert len(events) == 1 + 3 * len(TABLES)
    assert events[0]["remaining_ranges"] == 3 * len(TABLES)
    assert events[-1]["remaining_ranges"] == 0
    assert all(v["processed_grid_rows"]==5 and v["processed_ranges"]==3
               for v in events[-1]["table_coverage"].values())
    assert events[-1]['processed_ranges'] == events[-1]['total_ranges']
    assert events[-1]['processed_grid_rows'] == 5
    assert all([r[0] for r in rows]==["first","later","last"] for rows in data.values())
    assert len(data)==len(TABLES)
    calls = []
    def fake_batch(areas):
        calls.append(areas)
        return [get('/values/'+quote(a,safe=''),{}) for a in areas]
    assert read_all(get,chunk=2,batch_get=fake_batch) == data
    assert len(calls) == len(TABLES)
    # Real Sheets responses may omit quotes around a simple tab name.
    assert validated_block("'RI3_JRA_RESULTS'!A1:I2",
        {"range":"RI3_JRA_RESULTS!A1:I2","majorDimension":"ROWS"},
        row_limit=2,width=9)==[]
    # No false progress or accepted rows for wrong order, shape or bounds.
    from copy import deepcopy
    def reject_batch(change):
        observed=[]
        def bad_batch(areas):
            return change(deepcopy(fake_batch(areas)))
        try:
            read_all(get,chunk=2,batch_get=bad_batch,progress=observed.append)
        except ValueError:
            assert len(observed)==1 and observed[0]["processed_ranges"]==0
        else:
            raise AssertionError("invalid batch accepted")
    reject_batch(lambda r:list(reversed(r)))
    reject_batch(lambda r:r[:-1])
    reject_batch(lambda r:[{**r[0],"range":"Other!A1:I2"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"range":"RI3_JRA_RESULTS!A1:I3"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"majorDimension":"COLUMNS"},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[["x"]]*3},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[["x"]*10]},*r[1:]])
    reject_batch(lambda r:[{**r[0],"values":[]},*r[1:]])
    sample = {"prediction_authorized": False, "result_races": 2}
    args = dict(period="2026-01-01/2026-01-02", source_digest="a"*64, source_url="https://www.jra.go.jp/")
    first = research_record(sample, observed_at="2026-01-03", **args)
    second = research_record(sample, observed_at="2026-01-04", **args)
    assert len(first) == 13 and first[0] == second[0] == first[12]
    stored = [RESEARCH_HEADER.copy()]
    read = lambda: [r.copy() for r in stored]
    assert save_research_record(first, read, stored.append) == 'SAVED_VERIFIED'
    assert save_research_record(second, read, stored.append) == 'ALREADY_PRESENT_VERIFIED'
    assert len(stored) == 2
    # New writes require exact A:M readback, while an already-present,
    # identical deterministic ID preserves its original observation time.
    wrong_time=[RESEARCH_HEADER.copy()]
    def alter_time(row):
        row[1]="unexpected time"
        wrong_time.append(row)
    try:
        save_research_record(first,lambda:wrong_time,alter_time)
    except ValueError:
        pass
    else:
        raise AssertionError("altered observation time accepted on new write")
    try:
        save_research_record(first,lambda:[RESEARCH_HEADER.copy()],lambda row:None)
    except RuntimeError:
        pass
    else:
        raise AssertionError("missing readback accepted")
    receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":0,
        "conflicts":0,"research":{"private":"synthetic sensitive research values"}},first)
    assert receipt["writes"]==0 and not receipt["official_research_saved"]
    assert receipt["legacy_held_rows_excluded"] == 0
    assert receipt["nar_received_link_counts"] == {}
    nar_receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":0,
        "conflicts":0,"received_links":{"audited_receipts":1,"joined":2}},first)
    assert nar_receipt["nar_received_link_counts"] == {"audited_receipts":1,"joined":2}
    held_receipt=acceptance_receipt({**sample,"source_rows":{"T":2},"legacy_held_races":1,
        "legacy_held_reason_counts":{"OFFICIAL_RUNNER_IDENTITY_OR_FINISH_MISMATCH":1},
        "legacy_held_reasons":{"private-race-key":"OFFICIAL_RUNNER_IDENTITY_OR_FINISH_MISMATCH"},
        "integration":{"legacy_held_rows_excluded":2},"conflicts":0},first)
    assert held_receipt["legacy_held_rows_excluded"] == 2
    assert "private-race-key" not in json.dumps(held_receipt)
    assert receipt["prepared_research_id"]==first[0]
    assert "synthetic sensitive" not in json.dumps(receipt)
    assert args["source_url"] not in json.dumps(receipt)
    assert first[5] not in json.dumps(receipt)
    conflict = first.copy()
    conflict[5] = 'changed'
    try:
        save_research_record(conflict, read, stored.append)
    except ValueError:
        pass
    else:
        raise AssertionError('conflicting record accepted')
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'progress.json'
        persist_progress(path, events[0])
        persist_progress(path, events[-1])
        assert json.loads(path.read_text(encoding='utf-8')) == events[-1]

if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["self-test"]:
        self_test()
    elif sys.argv[1:] == ["read"]:
        live()
    else:
        raise SystemExit("Specify self-test or read")
