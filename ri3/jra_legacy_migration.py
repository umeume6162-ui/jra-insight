"""Bounded, explicitly gated RI3 migration from the private JRA ledgers.

No raw ledger rows leave Sheets/runner. This is not a prerace backfill.
"""
import argparse
import json
import re
from datetime import date
from time import sleep
from unicodedata import normalize
from urllib.parse import quote
from jra_intake import Ledger, TAB, TAB_ID, now, row_for, canonical, legacy_alternate_result_url
from jra_source import (
    TRACKS, NONSTARTERS, validate_past_result_write, result_race_token,
    retrieve_result, parse_result, SourceRetrievalError,
)

RACE_TAB = "全レース台帳"
RUNNER_TAB = "全出走馬成績"
RACE_REQUIRED = ("レースID", "開催日", "競馬場", "R", "頭数", "取得日", "出典URL")
RUN_REQUIRED = ("レースID", "馬ID", "馬番", "馬名", "着順", "走破時計", "取得日", "出典URL")
MAX_RACES = 3
KEY_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[A-Z]+-[0-9]{2}"
MARKER = re.compile(rf"^RI3-Legacy-JRA-(Probe|Save): ({KEY_PATTERN}(?:,{KEY_PATTERN}){{0,{MAX_RACES-1}}})$")

def parse_intent(message):
    lines = [line for line in message.splitlines() if "RI3-Legacy-JRA-" in line]
    if len(lines) != 1 or re.search(r"\[ri3-[^\]]+\]|(?:^|\n)JRA-(?:Save|Replay|Accept)", message, re.I):
        raise ValueError("MIXED_OR_MISSING_MIGRATION_INTENT")
    match = MARKER.fullmatch(lines[0])
    if not match:
        raise ValueError("INVALID_MIGRATION_INTENT")
    keys = tuple(match[2].split(","))
    if len(set(keys)) != len(keys):
        raise ValueError("DUPLICATE_MIGRATION_INTENT")
    return match[1].lower(), keys

def records(rows, required):
    if not rows or not isinstance(rows[0], list):
        raise ValueError("LEGACY_HEADER_MISSING")
    head = rows[0]
    if not head or head[0] != "レースID" or len(set(head)) != len(head) or not set(required) <= set(head):
        raise ValueError("LEGACY_HEADER_MISMATCH")
    result = []
    for row in rows[1:]:
        if not any(str(v).strip() for v in row):
            continue
        if len(row) > len(head) or not row or not row[0]:
            raise ValueError("LEGACY_ROW_INVALID")
        result.append(dict(zip(head, [str(v) if v is not None else "" for v in row] + [""] * (len(head)-len(row)))))
    return result

def integer(value):
    value = normalize("NFKC", str(value)).strip()
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError("INVALID_NUMBER")
    return int(value)

def name(value):
    return re.sub(r"\s+", "", normalize("NFKC", str(value)))

def finish(value):
    value = name(value)
    aliases = {"出走取消": "取消", "競走除外": "除外", "発走除外": "除外"}
    return aliases.get(value, value)

def observed_day(value, event, today):
    stamp = date.fromisoformat(value)
    if not event <= stamp <= today:
        raise ValueError("LEGACY_OBSERVATION_DATE_INVALID")

def select_legacy(race_rows, runner_rows, key, today, *, allow_missing_ids=False):
    validate_past_result_write(key, today=today)
    matches = [r for r in records(race_rows, RACE_REQUIRED) if r["レースID"] == key]
    if len(matches) != 1:
        raise ValueError("LEGACY_RACE_NOT_UNIQUE")
    race = matches[0]
    day, track, number = key.rsplit("-", 2)
    event = date.fromisoformat(day)
    if race["開催日"] != day or TRACKS.get(race["競馬場"]) != track or integer(race["R"]) != int(number):
        raise ValueError("LEGACY_RACE_IDENTITY_MISMATCH")
    token = result_race_token(race["出典URL"])
    code = tuple(TRACKS).index(race["競馬場"])+1
    if not token.startswith(f"{code:02d}{event.year:04d}") or token[10:12] != number or token[-8:] != event.strftime("%Y%m%d"):
        raise ValueError("LEGACY_SOURCE_KEY_MISMATCH")
    observed_day(race["取得日"], event, today)
    runners = [r for r in records(runner_rows, RUN_REQUIRED) if r["レースID"] == key]
    ids = set()
    numbers = set()
    starters = 0
    for r in runners:
        try:
            same_source = result_race_token(r["出典URL"]) == token
        except ValueError:
            same_source = False
        if not same_source:
            if not allow_missing_ids or not legacy_alternate_result_url(r["出典URL"]):
                raise ValueError("LEGACY_RUNNER_SOURCE_MISMATCH")
            r["RI3_source_linkage_pending"] = True
        observed_day(r["取得日"], event, today)
        num = integer(r["馬番"])
        horse_id = r["馬ID"]
        if ((not horse_id and not allow_missing_ids) or (horse_id and (not re.fullmatch(r"[0-9]{10}", horse_id) or horse_id in ids))) or num in numbers or not name(r["馬名"]) or not finish(r["着順"]):
            raise ValueError("LEGACY_RUNNER_IDENTITY_INCOMPLETE")
        if horse_id:
            ids.add(horse_id)
        numbers.add(num)
        starters += finish(r["着順"]) not in ("取消", "除外")
    if not 1 <= len(runners) <= 18 or numbers != set(range(1, len(runners)+1)) or starters != integer(race["頭数"]) or not any(finish(r["着順"]) == "1" for r in runners):
        raise ValueError("LEGACY_RUNNER_COVERAGE_MISMATCH")
    return race, sorted(runners, key=lambda r: integer(r["馬番"]))

def compare(legacy, race, runners):
    old_race, old_runners = legacy
    if any(old_race[f] != race.get(f) for f in ("レースID","開催日","競馬場")) or integer(old_race["R"]) != integer(race["R"]) or integer(old_race["頭数"]) != integer(race["頭数"]):
        raise ValueError("OFFICIAL_RACE_MISMATCH")
    by_num = {integer(r["馬番"]): r for r in runners}
    if len(by_num) != len(runners) or len(by_num) != len(old_runners) or set(by_num) != {integer(r["馬番"]) for r in old_runners}:
        raise ValueError("OFFICIAL_RUNNER_COVERAGE_MISMATCH")
    for old in old_runners:
        got = by_num[integer(old["馬番"])]
        if old["馬ID"] != got.get("馬ID") or name(old["馬名"]) != name(got.get("馬名", "")) or finish(old["着順"]) != finish(got.get("着順", "")):
            raise ValueError("OFFICIAL_RUNNER_IDENTITY_OR_FINISH_MISMATCH")
        if name(old["走破時計"]) and name(old["走破時計"]) != name(got.get("走破時計", "")):
            raise ValueError("OFFICIAL_RUNNER_CLOCK_MISMATCH")

def read_legacy(ledger, key, today):
    def values(tab, cols):
        path = "/values/" + quote("'" + tab + "'!" + cols, safe="")
        return ledger.request("GET", path, params={"valueRenderOption": "FORMATTED_VALUE"}).get("values", [])
    return select_legacy(values(RACE_TAB, "A:Z"), values(RUNNER_TAB, "A:AA"), key, today)

# Only fixed codes are emitted: never publish exception text or source data.
PARSE_DIAGNOSTICS = {
    "Unexpected JRA result structure": "RESULT_STRUCTURE_UNSUPPORTED",
    "JRA horse weight format is unsupported": "HORSE_WEIGHT_FORMAT_UNSUPPORTED",
    "JRA horse profile link is unsupported": "HORSE_PROFILE_LINK_UNSUPPORTED",
    "JRA page is missing the expected race identity": "RACE_IDENTITY_MISSING",
    "JRA URL, page and requested race do not match": "RACE_IDENTITY_MISMATCH",
    "JRA course format is unsupported": "COURSE_FORMAT_UNSUPPORTED",
    "JRA result has a missing or duplicate runner identity": "RUNNER_IDENTITY_INCOMPLETE",
    "JRA dead heat needs an explicit numeric placing": "DEAD_HEAT_UNSUPPORTED",
    "JRA corner position could not be read": "CORNER_POSITION_UNSUPPORTED",
    "JRA result runner numbers are incomplete": "RUNNER_NUMBERS_INCOMPLETE",
    "JRA result has a missing runner profile link": "RUNNER_PROFILE_LINK_MISSING",
    "JRA result has no completed winning time": "WINNING_TIME_MISSING",
}

def run(mode, key):
    phase = "INTENT"
    try:
        if mode not in ("probe", "save"):
            raise ValueError("INVALID_MODE")
        today = now().date()
        validate_past_result_write(key, today=today)
        phase = "LEDGER_OPEN"
        ledger = Ledger()
        props = [x["properties"] for x in ledger.metadata()]
        if sum(x["title"] == TAB and x["sheetId"] == TAB_ID for x in props) != 1:
            raise ValueError("EXISTING_RI3_LEDGER_REQUIRED")
        ledger.sheet_id = TAB_ID
        phase = "LEDGER_READ"
        before = ledger.read()
        phase = "LEGACY_PREFLIGHT"
        legacy = read_legacy(ledger, key, today)
        if key in before:
            phase = "EXISTING_ROW_COMPARE"
            obj = json.loads(before[key][7])
            compare(legacy, obj["race"], obj["runners"])
            print(canonical({"status":"ALREADY_PRESENT_MATCHED","race_id":key,"writes":0}))
            return
        url = legacy[0]["出典URL"]
        phase = "OFFICIAL_RETRIEVE"
        document = retrieve_result(url)
        phase = "OFFICIAL_PARSE"
        race, runners = parse_result(document, url, key, today.isoformat())
        phase = "OFFICIAL_COMPARE"
        compare(legacy, race, runners)
        phase = "ROW_VALIDATION"
        row = row_for(key, url, race, runners, now().isoformat())
        # Re-read the complete selected legacy snapshot after official comparison.
        phase = "LEGACY_FRESH_READ"
        if now().date() != today or read_legacy(ledger, key, today) != legacy:
            raise ValueError("LEGACY_CHANGED_AFTER_COMPARISON")
        if mode == "probe":
            print(canonical({"status":"VERIFIED_MIGRATION_CANDIDATE","race_id":key,"runner_count":len(runners),"writes":0}))
            return
        phase = "ATOMIC_SAVE"
        receipt = ledger.save(row)
        phase = "POST_SAVE_READBACK"
        after = ledger.read()
        if receipt == "ALREADY_PRESENT":
            obj = json.loads(after[key][7])
            compare(legacy, obj["race"], obj["runners"])
        elif receipt not in ("VERIFIED_SAVED", "VERIFIED_AFTER_UNKNOWN_RESPONSE") or after.get(key) != row:
            raise RuntimeError("MIGRATION_READBACK_UNCONFIRMED")
        print(canonical({"status":receipt,"race_id":key,"runner_count":len(runners),
                         "writes":int(receipt.startswith("VERIFIED"))}))
    except (SourceRetrievalError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        reason = ("SOURCE_STOP_NO_BYPASS" if isinstance(exc, SourceRetrievalError)
                  else PARSE_DIAGNOSTICS.get(str(exc), "UNCLASSIFIED") if phase == "OFFICIAL_PARSE"
                  else "UNCLASSIFIED")
        print(canonical({"status":"RI3_LEGACY_PHASE_FAILED","race_id":key,"phase":phase,"reason":reason}))
        raise

def run_batch(mode, keys):
    """One writer, explicit keys only, fail closed; prior verified rows remain."""
    if mode not in ("probe", "save") or not 1 <= len(keys) <= MAX_RACES or len(set(keys)) != len(keys):
        raise ValueError("INVALID_BATCH_INTENT")
    today = now().date()
    # Reject an invalid/future key anywhere in the batch before opening the writer.
    for key in keys:
        validate_past_result_write(key, today=today)
        if key.rsplit("-", 2)[1] not in TRACKS.values():
            raise ValueError("INVALID_BATCH_TRACK")
    completed = 0
    try:
        for key in keys:
            if completed:
                sleep(3)
            if now().date() != today:
                raise ValueError("BATCH_DATE_CHANGED")
            run(mode, key)
            completed += 1
    finally:
        print(canonical({"status": "RI3_LEGACY_BATCH_COMPLETE" if completed == len(keys) else "RI3_LEGACY_BATCH_STOPPED",
                         "requested": len(keys), "completed": completed, "uncompleted": len(keys)-completed}))

def auto_candidates(race_rows, runner_rows, existing, today, held=()):
    """Deterministic bounded queue; invalid legacy rows never reach source."""
    candidates = []
    for key in sorted({r["レースID"] for r in records(race_rows, RACE_REQUIRED)}, reverse=True):
        if key in existing or key in held:
            continue
        try:
            select_legacy(race_rows, runner_rows, key, today)
        except (ValueError, KeyError, TypeError):
            continue
        candidates.append(key)
    return candidates

def configured_holds(raw):
    """Explicit operator-reviewed holds, persistent in repository configuration."""
    if not raw.strip():
        return frozenset()
    keys = raw.split(",")
    if len(keys) != len(set(keys)) or any(not re.fullmatch(KEY_PATTERN, k) for k in keys):
        raise ValueError("INVALID_AUTO_HOLD_CONFIGURATION")
    return frozenset(keys)

def load_auto_queue(held=()):
    ledger = Ledger()
    if sum(x["properties"]["title"] == TAB and x["properties"]["sheetId"] == TAB_ID for x in ledger.metadata()) != 1:
        raise ValueError("EXISTING_RI3_LEDGER_REQUIRED")
    ledger.sheet_id = TAB_ID
    def values(tab, cols):
        return ledger.request("GET", "/values/" + quote("'" + tab + "'!" + cols, safe=""), params={"valueRenderOption":"FORMATTED_VALUE"}).get("values", [])
    keys = auto_candidates(values(RACE_TAB,"A:Z"), values(RUNNER_TAB,"A:AA"), ledger.read(), now().date(), held=held)
    return keys

def auto_probe():
    keys = load_auto_queue()
    print(canonical({"status":"AUTO_QUEUE_READ_ONLY","eligible":len(keys),"next_keys":keys[:MAX_RACES],"writes":0}))

def run_auto_batch(keys):
    """Bounded execution; stop on any source or write uncertainty."""
    if not keys:
        print(canonical({"status":"AUTO_QUEUE_EMPTY","writes":0}))
        return
    run_batch("save", tuple(keys[:MAX_RACES]))

def verified_evidence(record, *, race):
    """Conservative classification of recorded result/identity evidence."""
    state = record.get("検証状態", "")
    if not isinstance(state, str) or "公式" not in state:
        return False
    if any(x in state for x in ("候補", "保留", "不合格", "未照合", "未確認", "未取得")):
        return False
    if race:
        return bool(re.search(r"全(?:[0-9]+)?頭(?:の馬ID照合済み|収録|確認|一致|照合)|掲載全頭確認", state)
                    and re.search(r"公式馬ID|掲載馬ID|馬ID照合済み", state))
    return bool(re.search(r"掲載馬ID|公式馬ID|馬ID(?:/父母母父|/血統|・父母母父)?照合済", state)
                and re.search(r"結果", state))

def inherited_row(race_rows, runner_rows, key, today, observed):
    """Reuse only recorded result/identity evidence; retain source dates and values."""
    race, runners = select_legacy(race_rows, runner_rows, key, today, allow_missing_ids=True)
    # Preserve recorded official result evidence even if optional identity/bloodline fields are missing.
    # Do not confuse an unverified result candidate or disputed record with official result evidence.
    def result_recorded(r, is_race=False):
        state = r.get("検証状態", "")
        if any(x in state for x in ("候補", "保留", "不合格", "結果未照合", "結果未確認")):
            return False
        if is_race:
            return "公式" in state and bool(re.search(r"全(?:[0-9]+)?頭(?:の馬ID照合済み|収録|確認|一致|照合)|掲載全頭確認", state))
        return bool(re.search(r"公式.*結果", state))
    if not result_recorded(race, True) or not all(result_recorded(r) for r in runners):
        raise ValueError("LEGACY_RESULT_EVIDENCE_NOT_ACCEPTED")
    # Preserve original verification text. The timestamp is migration, never a prerace acquisition.
    race = dict(race, RI3_origin="legacy_recorded", RI3_timestamp_kind="migration",
                RI3_quality_schema="result_capture_v1", RI3_missing_horse_ids=sum(not r["馬ID"] for r in runners),
                RI3_alternate_source_count=sum(r.get("RI3_source_linkage_pending") is True for r in runners))
    return row_for(key, race["出典URL"], race, runners, observed)

def inherited_plan(race_rows, runner_rows, existing, today, observed, *, held_details=None):
    """All legacy keys partitioned into candidates, existing and held; no writes."""
    keys = sorted({r["レースID"] for r in records(race_rows, RACE_REQUIRED)})
    # Validate runner header before classifying individual keys.
    all_runners = records(runner_rows, RUN_REQUIRED)
    key_set = set(keys)
    if any(r["レースID"] not in key_set for r in all_runners):
        raise ValueError("LEGACY_ORPHAN_RUNNER")
    candidates, already, held = {}, [], []
    for key in keys:
        try:
            if key in existing:
                old = select_legacy(race_rows, runner_rows, key, today, allow_missing_ids=True)
                obj = json.loads(existing[key][7])
                compare(old, obj["race"], obj["runners"])
                already.append(key)
            else:
                candidates[key] = inherited_row(race_rows, runner_rows, key, today, observed)
        except (ValueError, KeyError, TypeError) as exc:
            held.append(key)
            if held_details is not None:
                # Keep the existing decision unchanged. Only known machine
                # codes are retained, never exception text containing cells.
                code=str(exc)
                held_details[key]=code if re.fullmatch(r"(?:LEGACY|OFFICIAL|RI3)_[A-Z0-9_]+",code) else type(exc).__name__
    return candidates, already, held

def legacy_snapshot(ledger):
    def values(tab, cols):
        return ledger.request("GET", "/values/" + quote("'" + tab + "'!" + cols, safe=""),
                              params={"valueRenderOption":"FORMATTED_VALUE"}).get("values", [])
    return values(RACE_TAB, "A:Z"), values(RUNNER_TAB, "A:AA")

def run_inherited_once(*, save=False, limit=300):
    """One-time gated execution; never retrieve source or create scheduled jobs."""
    if not 1 <= limit <= 300:
        raise ValueError("INVALID_INHERITED_BATCH_LIMIT")
    ledger = Ledger()
    if sum(x["properties"]["title"] == TAB and x["properties"]["sheetId"] == TAB_ID for x in ledger.metadata()) != 1:
        raise ValueError("EXISTING_RI3_LEDGER_REQUIRED")
    ledger.sheet_id = TAB_ID
    current = now()
    before = ledger.read()
    snapshot = legacy_snapshot(ledger)
    candidates, already, held = inherited_plan(*snapshot, before, current.date(), current.isoformat())
    print(canonical({"status":"LEGACY_INHERITED_PLAN","eligible":len(candidates),"already_matched":len(already),
                     "held":len(held),"source_requests":0,"writes":0}), flush=True)
    if not save or not candidates:
        return
    # Same source snapshot and timestamp date required before any mutation.
    if now().date() != current.date() or legacy_snapshot(ledger) != snapshot or ledger.read() != before:
        raise ValueError("MIGRATION_SNAPSHOT_CHANGED")
    saved = 0
    try:
        chosen = list(candidates.items())[:limit]
        for offset in range(0,len(chosen),20):
            if now().date() != current.date():
                raise ValueError("BATCH_DATE_CHANGED")
            batch = dict(chosen[offset:offset+20])
            # save_many verifies the full post-write ledger before returning.
            receipt = ledger.save_many(list(batch.values()))
            if receipt not in ("VERIFIED_SAVED", "VERIFIED_AFTER_UNKNOWN_RESPONSE"):
                raise RuntimeError("INHERITED_WRITE_CONFLICT")
            saved += len(batch)
    finally:
        print(canonical({"status":"LEGACY_INHERITED_BATCH","saved_readback_verified":saved,
                         "remaining_eligible":len(candidates)-saved,
                         "held":len(held),"source_requests":0}), flush=True)

def self_test():
    from copy import deepcopy
    day = date(2026,12,13)
    today = date(2026,12,16)
    key = "2026-12-13-CHUKYO-01"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604040120261213/1B"
    race = [key, day.isoformat(), "中京", "1", "1", today.isoformat(), url]
    hs = [[key,"2024100001","1","SYNTHETIC","1","1:00.0",today.isoformat(),url]]
    rrows, hrows = [list(RACE_REQUIRED),race], [list(RUN_REQUIRED),*hs]
    old = select_legacy(rrows,hrows,key,today)
    assert auto_candidates(rrows,hrows,{},today) == [key]
    assert auto_candidates(rrows,hrows,{key:True},today) == []
    assert auto_candidates(rrows,hrows,{},today,held={key}) == []
    assert auto_candidates(rrows,hrows,{},day) == []
    official_race = dict(zip(RACE_REQUIRED,race))
    official_runners = [dict(zip(RUN_REQUIRED,hs[0]))]
    compare(old,official_race,official_runners)
    assert parse_intent("Title\n\nRI3-Legacy-JRA-Probe: "+key) == ("probe",(key,))
    assert parse_intent("RI3-Legacy-JRA-Save: "+key) == ("save",(key,))
    def rejected(fn):
        try:
            fn()
        except ValueError:
            return
        raise AssertionError("invalid input accepted")
    for message in ["RI3-Legacy-JRA-Save: "+key+"\n[ri3-jra-accept]","RI3-Legacy-JRA-Save: "+key+"\nRI3-Legacy-JRA-Probe: "+key,"RI3-Legacy-JRA-Save: "+key+" extra"]:
        rejected(lambda:parse_intent(message))
    rejected(lambda: select_legacy(rrows+[race],hrows,key,today))
    rejected(lambda: select_legacy(rrows,hrows+[hs[0]],key,today))
    bad=deepcopy(hrows); bad[1][1]=""
    rejected(lambda:select_legacy(rrows,bad,key,today))
    bad=deepcopy(hrows); bad[1][7]=url.replace("1213/","1212/")
    rejected(lambda:select_legacy(rrows,bad,key,today))
    bad=deepcopy(hrows); bad[1][6]="2026-12-12"
    rejected(lambda:select_legacy(rrows,bad,key,today))
    rejected(lambda:select_legacy(rrows,hrows,key,day))
    for field,value in [("馬ID","2024100009"),("馬名","OTHER"),("着順","2"),("走破時計","1:01.0"),("馬番","2")]:
        rejected(lambda:compare(old,official_race,[{**official_runners[0],field:value}]))
    rejected(lambda:compare(old,{**official_race,"頭数":"2"},official_runners))
    rejected(lambda:compare(old,official_race,[]))
    cancelled=[key,"2024100002","2","CANCELLED","取消","",today.isoformat(),url]
    second = select_legacy(rrows,hrows+[cancelled],key,today)
    compare(second,official_race,official_runners+[dict(zip(RUN_REQUIRED,cancelled))])
    # Exercise actual orchestration, including no writes during the probe,
    # fresh legacy readback before save, and confirmed duplicate replay.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from unittest.mock import Mock, patch
    current = datetime(2026,12,16,22,0,tzinfo=ZoneInfo("Asia/Tokyo"))
    row = row_for(key,url,official_race,official_runners,current.isoformat())
    # Read-only callers can retain explicit hold reasons without changing the
    # existing writer's candidate, already-present or held classification.
    details={}
    wrong=deepcopy(hrows)
    wrong[1][4]="2"
    baseline=inherited_plan(rrows,wrong,{key:row},today,current.isoformat())
    diagnosed=inherited_plan(rrows,wrong,{key:row},today,current.isoformat(),held_details=details)
    assert baseline==diagnosed and diagnosed[2]==[key]
    assert details=={key:"LEGACY_RUNNER_COVERAGE_MISMATCH"}
    matched={}
    assert inherited_plan(rrows,hrows,{key:row},today,current.isoformat(),held_details=matched)[1]==[key]
    assert matched=={}
    led = Mock()
    led.metadata.return_value=[{"properties":{"title":TAB,"sheetId":TAB_ID}}]
    led.read.return_value={}
    led.save.return_value="VERIFIED_SAVED"
    with patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch(__name__+".read_legacy",return_value=old) as legacy_read, patch(__name__+".retrieve_result",return_value="synthetic") as source, patch(__name__+".parse_result",return_value=(official_race,official_runners)):
        run("probe",key)
        led.save.assert_not_called()
        assert legacy_read.call_count == 2 and source.call_count == 1
        led.read.side_effect=[{}, {key:row}]
        run("save",key)
        led.save.assert_called_once_with(row)
        led.save.reset_mock()
        led.read.side_effect=None
        led.read.return_value={key:row}
        before_calls=source.call_count
        run("save",key)
        led.save.assert_not_called()
        assert source.call_count == before_calls
        led.read.return_value={}
        legacy_read.side_effect=[old,({**old[0],"頭数":"2"},old[1])]
        rejected(lambda:run("save",key))
        led.save.assert_not_called()
    # Diagnostic payload is fixed and never includes an unrecognized exception message.
    from contextlib import redirect_stdout
    from io import StringIO
    led.read.return_value = {}
    led.read.side_effect = None
    led.save.reset_mock()
    with patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch(__name__+".read_legacy",return_value=old), patch(__name__+".retrieve_result",return_value="synthetic") as source, patch(__name__+".parse_result") as parser:
        for detail, reason in [("JRA result has a missing runner profile link","RUNNER_PROFILE_LINK_MISSING"),("synthetic private value","UNCLASSIFIED")]:
            parser.side_effect=ValueError(detail)
            captured=StringIO()
            with redirect_stdout(captured):
                rejected(lambda:run("probe",key))
            diagnostic=json.loads(captured.getvalue())
            assert diagnostic == {"status":"RI3_LEGACY_PHASE_FAILED","race_id":key,"phase":"OFFICIAL_PARSE","reason":reason}
            assert detail not in captured.getvalue()
        source.side_effect=SourceRetrievalError("synthetic private source detail")
        captured=StringIO()
        with redirect_stdout(captured):
            try:
                run("probe",key)
            except SourceRetrievalError:
                pass
            else:
                raise AssertionError("source stop swallowed")
        assert json.loads(captured.getvalue()) == {"status":"RI3_LEGACY_PHASE_FAILED","race_id":key,"phase":"OFFICIAL_RETRIEVE","reason":"SOURCE_STOP_NO_BYPASS"}
        led.save.assert_not_called()
    keys = (key, "2026-12-12-HANSHIN-01", "2026-12-06-NAKAYAMA-04")
    assert parse_intent("RI3-Legacy-JRA-Save: "+",".join(keys)) == ("save",keys)
    for invalid in [keys[0]+","+keys[0], ",".join(keys+("2026-12-05-CHUKYO-01",)), keys[0]+", "+keys[1], keys[0]+","]:
        rejected(lambda:parse_intent("RI3-Legacy-JRA-Save: "+invalid))
    with patch(__name__+".now",return_value=current), patch(__name__+".sleep") as pause, patch(__name__+".run") as one:
        run_batch("save",keys)
        assert [call.args for call in one.call_args_list] == [("save",k) for k in keys]
        assert pause.call_count == 2
        one.reset_mock(); pause.reset_mock()
        rejected(lambda:run_batch("save",(key,"2026-12-16-HANSHIN-01")))
        rejected(lambda:run_batch("save",(key,"2026-12-12-UNKNOWN-01")))
        rejected(lambda:run_batch("save",(key,key)))
        one.assert_not_called(); pause.assert_not_called()
        one.side_effect=[None,ValueError("SYNTHETIC_HOLD"),None]
        rejected(lambda:run_batch("save",keys))
        assert [call.args for call in one.call_args_list] == [("save",k) for k in keys[:2]]
        one.reset_mock(); one.side_effect=[None,SourceRetrievalError("synthetic stop"),None]
        try:
            run_batch("save",keys)
        except SourceRetrievalError:
            pass
        else:
            raise AssertionError("source stop accepted")
        assert [call.args for call in one.call_args_list] == [("save",k) for k in keys[:2]]
    with patch(__name__+".run_batch") as batch:
        run_auto_batch([])
        batch.assert_not_called()
        run_auto_batch(list(keys)+["2026-12-05-CHUKYO-01"])
        batch.assert_called_once_with("save", keys)
    assert configured_holds("") == frozenset()
    assert configured_holds(key) == frozenset({key})
    rejected(lambda: configured_holds(key+","+key))
    rejected(lambda: configured_holds("invalid"))
    verified_r = [rrows[0]+["検証状態"], rrows[1]+["JRA公式結果確認・全1頭収録・公式馬ID確認"]]
    verified_h = [hrows[0]+["検証状態"], hrows[1]+["JRA公式結果・掲載馬ID"]]
    inherited = inherited_row(verified_r,verified_h,key,today,current.isoformat())
    assert json.loads(inherited[7])["race"]["RI3_origin"] == "legacy_recorded"
    rejected(lambda: inherited_row(rrows,hrows,key,today,current.isoformat()))
    missing_h = deepcopy(verified_h)
    missing_h[1][1] = ""
    missing_h[1][-1] = "JRA公式結果確認・馬ID未照合"
    missing_r = deepcopy(verified_r)
    missing_r[1][-1] = "JRA公式確認・全1頭収録・馬ID未照合"
    retained = inherited_row(missing_r,missing_h,key,today,current.isoformat())
    assert json.loads(retained[7])["race"]["RI3_missing_horse_ids"] == 1
    assert json.loads(retained[7])["runners"][0]["馬ID"] == ""
    alternate = deepcopy(missing_h)
    alternate[1][7] = "https://www.jra.go.jp/datafile/seiseki/g1/example/result.html"
    alternate_row = inherited_row(missing_r,alternate,key,today,current.isoformat())
    payload = json.loads(alternate_row[7])
    assert payload["race"]["RI3_alternate_source_count"] == 1
    assert payload["runners"][0]["RI3_source_linkage_pending"] is True
    assert inherited_plan(missing_r,alternate,{key:alternate_row},today,current.isoformat()) == ({},[key],[])
    alternate[1][7] = "https://example.com/datafile/seiseki/g1/example/result.html"
    rejected(lambda: inherited_row(missing_r,alternate,key,today,current.isoformat()))
    assert not verified_evidence({"検証状態":"JRA公式結果確認・馬ID未照合"}, race=False)
    assert not verified_evidence({"検証状態":"JRA公式結果確認・掲載馬ID・本人一致判定は保留"}, race=False)
    assert not verified_evidence({"検証状態":"JRA公式結果確認"}, race=False)
    plan, matched, holds = inherited_plan(verified_r, verified_h, {}, today, current.isoformat())
    assert plan == {key: inherited} and not matched and not holds
    plan, matched, holds = inherited_plan(verified_r, verified_h, {key:inherited}, today,current.isoformat())
    assert not plan and matched == [key] and not holds
    plan, matched, holds = inherited_plan(rrows,hrows,{},today,current.isoformat())
    assert not plan and not matched and holds == [key]
    led.read.side_effect = None
    led.read.return_value = {}
    led.save_many.reset_mock()
    led.save_many.return_value = "VERIFIED_SAVED"
    with patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch(__name__+".legacy_snapshot",return_value=(verified_r,verified_h)), patch(__name__+".retrieve_result") as source:
        run_inherited_once()
        led.save_many.assert_not_called()
        led.read.side_effect = [{}, {}]
        run_inherited_once(save=True)
        led.save_many.assert_called_once_with([inherited])
        source.assert_not_called()
        led.save_many.reset_mock()
        led.read.side_effect = [{}, {}]
        led.save_many.return_value = "UNVERIFIED"
        try:
            run_inherited_once(save=True)
        except RuntimeError as exc:
            assert str(exc) == "INHERITED_WRITE_CONFLICT"
        else:
            raise AssertionError("missing readback accepted")
        led.save_many.assert_called_once_with([inherited])
        led.save_many.reset_mock()
        led.read.side_effect = None
        led.read.return_value = {}
        with patch(__name__+".legacy_snapshot",side_effect=[(verified_r,verified_h),(rrows,hrows)]):
            rejected(lambda: run_inherited_once(save=True))
        led.save_many.assert_not_called()
    print("RI3_LEGACY_INHERITED_ONE_TIME_SELF_TEST_OK")
    print("RI3_LEGACY_MIGRATION_SELF_TEST_OK")

if __name__ == "__main__":
    import os
    p=argparse.ArgumentParser()
    p.add_argument("mode", choices=["self-test", "intent", "auto-probe", "auto-save", "inherit-probe", "inherit-save"])
    args=p.parse_args()
    if args.mode == "self-test":
        self_test()
    elif args.mode in ("inherit-probe", "inherit-save"):
        if args.mode == "inherit-save" and os.environ.get("RI3_INHERIT_SAVE_ENABLED") != "1":
            raise SystemExit("RI3_INHERIT_SAVE_DISABLED")
        run_inherited_once(save=args.mode == "inherit-save")
    elif args.mode == "auto-probe":
        auto_probe()
    elif args.mode == "auto-save":
        if os.environ.get("RI3_AUTO_SAVE_ENABLED") != "1":
            raise SystemExit("RI3_AUTO_SAVE_DISABLED")
        run_auto_batch(load_auto_queue(configured_holds(os.environ.get('RI3_AUTO_HELD_KEYS', ''))))
    else:
        try:
            mode,keys=parse_intent(os.environ["RI3_LEGACY_INTENT"])
            run_batch(mode,keys)
        except SourceRetrievalError:
            raise SystemExit("RI3_LEGACY_SOURCE_STOP_NO_BYPASS") from None
        except (ValueError, KeyError, TypeError, RuntimeError) as exc:
            detail = str(exc)
            safe = detail if re.fullmatch(r"[A-Z0-9_]{1,80}", detail) else "VALIDATION_OR_ACCESS_FAILURE"
            raise SystemExit("RI3_LEGACY_HELD_OR_READBACK_UNCONFIRMED: " + safe) from None
