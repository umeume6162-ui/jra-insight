"""Independent JRA intake: one complete race per atomic Sheets row.

Uses only the established official-source parser, not legacy ledgers,
specification gates, GAS or V2 writer. Never publishes race contents.

Operational recovery: the existing owner main-push scheduled-accept marker
runs the same bounded collector and serialized writer; an invocation is not
proof of a saved race until independent ledger readback succeeds.
If a bounded run reports pending keys, a later recovery invocation may
collect those missing keys without changing the original verified rows.
"""
import argparse
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tokyo")
TAB = "RI3_JRA_RESULTS"
HEADER = ["race_id", "race_date", "track", "race_number", "runner_count",
          "source_url", "observed_at", "payload_json", "sha256"]
TAB_ID = 73150001
ACCEPTANCE_DAY = date(2026, 12, 13)
ACCEPTANCE_KEY = "2026-12-13-CHUKYO-05"

def now():
    return datetime.now(TZ)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validation_reason(exc):
    """Return only fixed labels; never log exception text, URLs or source data."""
    if isinstance(exc, KeyError):
        return "MISSING_FIELD"
    if isinstance(exc, TypeError):
        return "INVALID_FIELD_TYPE"
    if not isinstance(exc, ValueError):
        return "UNCLASSIFIED"
    reasons = {
        "Unexpected JRA result structure": "SOURCE_STRUCTURE",
        "JRA page is missing the expected race identity": "RACE_IDENTITY",
        "JRA URL, page and requested race do not match": "RACE_IDENTITY",
        "JRA course format is unsupported": "COURSE_FORMAT",
        "JRA result has a missing or duplicate runner identity": "RUNNER_IDENTITY",
        "Missing result placing or status": "PLACING_OR_STATUS",
        "JRA dead heat needs an explicit numeric placing": "DEAD_HEAT_PLACING",
        "JRA corner position could not be read": "CORNER_POSITION",
        "JRA result runner numbers are incomplete": "RUNNER_NUMBERING",
        "JRA result has a missing runner profile link": "HORSE_PROFILE_LINK",
        "JRA horse profile link is unsupported": "HORSE_PROFILE_LINK",
        "JRA result has no completed winning time": "WINNING_TIME",
        "JRA horse weight format is unsupported": "WEIGHT_FORMAT",
        "invalid race or runner count": "RUNNER_COUNT",
        "incomplete or duplicate runner identities": "RUNNER_IDENTITY",
        "race identity mismatch": "RACE_IDENTITY",
        "capture quality count mismatch": "CAPTURE_QUALITY",
        "captured result source key mismatch": "RACE_IDENTITY",
        "source mismatch": "SOURCE_MISMATCH",
        "invalid observation time": "OBSERVATION_TIME",
        "payload exceeds safe cell size": "PAYLOAD_SIZE",
    }
    sections = ("RESULT_UNIT", "HEADER", "HEADER_FIELD", "RACE_NUMBER", "BABA", "SURFACE_ROWS", "SURFACE_LABEL", "WEATHER", "SURFACE_CONDITION", "RUNNER_CELL", "HORSE_LINK", "LAPS")
    for section in sections:
        reasons["Unexpected JRA result structure: " + section] = "SOURCE_STRUCTURE_" + section
    for shape in ("EMPTY", "TURF_DIRT", "OTHER"):
        section = "SURFACE_ROWS_" + shape
        reasons["Unexpected JRA result structure: " + section] = "SOURCE_STRUCTURE_" + section
    return reasons.get(str(exc), "UNCLASSIFIED")


def digest(payload):
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def legacy_alternate_result_url(url):
    """An alternate archived official result path, not proof of race-level linkage."""
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.netloc == "www.jra.go.jp" and
                parts.path.startswith("/datafile/seiseki/") and parts.path.endswith(".html")
                and not parts.query and not parts.fragment and ".." not in parts.path.split("/"))
    except (ValueError, TypeError, AttributeError):
        return False

def validate_enrichment(key, url, race, runners, observed):
    """Verify a reversible supplement without changing the original observation."""
    from copy import deepcopy
    proof = race.get("RI3_horse_id_enrichment")
    if proof is None:
        return
    required = {"source_url", "observed_at", "original_payload_sha256",
                "decoded_document_sha256", "filled_numbers", "filled_rank_fields"}
    if not isinstance(proof, dict) or set(proof) != required or proof["source_url"] != url:
        raise ValueError("invalid horse ID enrichment evidence")
    if any(not isinstance(proof[x], str) or not re.fullmatch(r"[0-9a-f]{64}", proof[x])
           for x in ("original_payload_sha256", "decoded_document_sha256")):
        raise ValueError("invalid horse ID enrichment hash")
    stamp = datetime.fromisoformat(proof["observed_at"])
    if stamp.utcoffset() is None or stamp < datetime.fromisoformat(observed) or stamp.astimezone(TZ).date() <= date.fromisoformat(key[:10]):
        raise ValueError("invalid horse ID enrichment observation")
    if race.get("RI3_quality_schema") != "result_capture_v1" or any(not r.get("馬ID") for r in runners):
        raise ValueError("horse ID enrichment requires complete capture")
    numbers = proof["filled_numbers"]
    ranks = proof["filled_rank_fields"]
    if (not isinstance(numbers, list) or not numbers or any(type(n) is not int for n in numbers)
            or numbers != sorted(set(numbers)) or not isinstance(ranks, list)
            or any(k not in ("1着馬ID","2着馬ID","3着馬ID") for k in ranks) or ranks != sorted(set(ranks))):
        raise ValueError("invalid horse ID enrichment change list")
    original_race, original_runners = deepcopy(race), deepcopy(runners)
    del original_race["RI3_horse_id_enrichment"]
    original_race["RI3_missing_horse_ids"] = len(numbers)
    by_number = {int(r["馬番"]):r for r in original_runners}
    if not set(numbers) <= set(by_number):
        raise ValueError("invalid enriched runner numbers")
    for n in numbers:
        by_number[n]["馬ID"] = ""
    for field in ranks:
        matched = [r for r in runners if r["着順"] == field[0]]
        if len(matched) != 1 or race.get(field) != matched[0]["馬ID"]:
            raise ValueError("invalid enriched rank link")
        original_race[field] = ""
    if digest(canonical({"race":original_race,"runners":original_runners})) != proof["original_payload_sha256"]:
        raise ValueError("horse ID enrichment original payload mismatch")


def make_enrichment(original, fresh_race, fresh_runners, document, observed):
    """Fill only genuinely blank IDs, with complete official roster agreement."""
    from copy import deepcopy
    before = audit([HEADER,original])[original[0]]
    key, url = before[0], before[5]
    obj = json.loads(before[7])
    race, runners = obj["race"], obj["runners"]
    if (race.get("RI3_quality_schema") != "result_capture_v1"
            or race.get("RI3_horse_id_enrichment") is not None
            or race.get("RI3_alternate_source_count",0) != 0):
        raise ValueError("unsupported existing capture for ID enrichment")
    if fresh_race.get("レースID") != key or fresh_race.get("出典URL") != url:
        raise ValueError("fresh race identity mismatch")
    for field in ("競馬場","開催日","R","距離m","芝ダート障害"):
        if race.get(field) and race[field] != fresh_race.get(field):
            raise ValueError("fresh race field mismatch")
    fresh_row = row_for(key,url,fresh_race,fresh_runners,observed)
    if int(fresh_row[4]) != int(before[4]) or any(not r.get("馬ID") for r in fresh_runners):
        raise ValueError("fresh result roster or ID incomplete")
    by_number = {int(r["馬番"]):r for r in fresh_runners}
    filled = []
    for prior in runners:
        number = int(prior["馬番"])
        fresh = by_number[number]
        if (prior["馬名"] != fresh["馬名"] or prior["着順"] != fresh["着順"]
                or prior.get("出典URL") != url or "馬ID" not in prior):
            raise ValueError("fresh runner identity or placing mismatch")
        for field in ("性別","年齢","走破時計"):
            if prior.get(field) and prior[field] != fresh.get(field):
                raise ValueError("fresh runner supplemental comparison mismatch")
        if prior["馬ID"] and prior["馬ID"] != fresh["馬ID"]:
            raise ValueError("existing horse ID conflict")
        if not prior["馬ID"]:
            prior["馬ID"] = fresh["馬ID"]
            filled.append(number)
    if not filled:
        raise ValueError("no missing horse IDs")
    rank_fields = []
    for rank in ("1","2","3"):
        field = f"{rank}着馬ID"
        matching = [r for r in runners if r["着順"] == rank]
        if len(matching) == 1:
            if race.get(field) and race[field] != matching[0]["馬ID"]:
                raise ValueError("existing rank link conflict")
            if field in race and race[field] == "":
                race[field] = matching[0]["馬ID"]
                rank_fields.append(field)
    race["RI3_missing_horse_ids"] = 0
    race["RI3_horse_id_enrichment"] = {
        "source_url":url,"observed_at":observed,"original_payload_sha256":before[8],
        "decoded_document_sha256":digest(document),
        "filled_numbers":sorted(filled),"filled_rank_fields":sorted(rank_fields)}
    return row_for(key,url,race,runners,before[6])


def row_for(key, url, race, runners, observed):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[A-Z]+-\d{2}", key):
        raise ValueError("invalid race ID")
    day, track, number = key.rsplit("-", 2)
    if race.get("レースID") != key or race.get("開催日") != day or int(race.get("R", 0)) != int(number):
        raise ValueError("race identity mismatch")
    if not 1 <= int(number) <= 12 or not 1 <= len(runners) <= 18:
        raise ValueError("invalid race or runner count")
    capture = race.get("RI3_quality_schema") == "result_capture_v1"
    ids = [r.get("馬ID", "") for r in runners]
    if capture:
        from jra_source import result_race_token, TRACKS
        token = result_race_token(url)
        event = date.fromisoformat(day)
        if track not in TRACKS.values() or token[:2] != f"{tuple(TRACKS.values()).index(track)+1:02d}" or token[2:6] != str(event.year) or token[10:12] != number or token[-8:] != event.strftime("%Y%m%d"):
            raise ValueError("captured result source key mismatch")
        if race.get("RI3_origin") not in ("official_result", "legacy_recorded"):
            raise ValueError("invalid capture origin")
        if race.get("RI3_missing_horse_ids") != sum(not x for x in ids):
            raise ValueError("capture quality count mismatch")
    present_ids = [x for x in ids if x] if capture else ids
    nums = [int(r["馬番"]) for r in runners]
    if (any(not isinstance(x, str) or not re.fullmatch(r"\d{10}", x) for x in present_ids) or
            len(set(present_ids)) != len(present_ids) or sorted(nums) != list(range(1, len(runners)+1)) or
            any(r.get("レースID") != key or not r.get("馬名") or
                not r.get("着順") for r in runners) or
            not any(r.get("着順") == "1" for r in runners)):
        raise ValueError("incomplete or duplicate runner identities")
    if race.get("出典URL") != url:
        raise ValueError("source mismatch")
    alternates = [r for r in runners if r.get("出典URL") != url]
    if alternates:
        if not (capture and race.get("RI3_origin") == "legacy_recorded" and
                race.get("RI3_alternate_source_count") == len(alternates) and
                all(legacy_alternate_result_url(r.get("出典URL", "")) and
                    r.get("RI3_source_linkage_pending") is True for r in alternates)):
            raise ValueError("source mismatch")
    elif capture and race.get("RI3_alternate_source_count", 0) != 0:
        raise ValueError("alternate source count mismatch")
    stamp = datetime.fromisoformat(observed)
    if stamp.utcoffset() is None or date.fromisoformat(day) > stamp.astimezone(TZ).date():
        raise ValueError("invalid observation time")
    validate_enrichment(key, url, race, runners, observed)
    payload = canonical({"race": race, "runners": runners})
    if len(payload.encode("utf-16-le")) // 2 > 48000:
        raise ValueError("payload exceeds safe cell size")
    return [key, day, track, number, str(len(runners)), url, observed, payload, digest(payload)]

def audit(rows):
    if not rows or rows[0] != HEADER:
        raise ValueError("new ledger header mismatch")
    found = {}
    for row in rows[1:]:
        if len(row) != len(HEADER) or row[0] in found:
            raise ValueError("partial or duplicate ledger row")
        if digest(row[7]) != row[8]:
            raise ValueError("ledger payload hash mismatch")
        obj = json.loads(row[7])
        if row_for(row[0], row[5], obj["race"], obj["runners"], row[6]) != row:
            raise ValueError("ledger metadata mismatch")
        found[row[0]] = row
    return found

def cells(row):
    return {"values": [{"userEnteredValue": {"stringValue": value}} for value in row]}

class Ledger:
    audit_rows = staticmethod(audit)

    def __init__(self):
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        self.session = AuthorizedSession(service_account.Credentials.from_service_account_info(
            json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
            scopes=["https://www.googleapis.com/auth/spreadsheets"]))
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + os.environ["JRA_SHEET_ID"]

    def request(self, method, suffix="", **kwargs):
        response = self.session.request(method, self.base + suffix, timeout=30, **kwargs)
        if response.status_code != 200:
            raise RuntimeError("Sheets " + method + " HTTP " + str(response.status_code))
        return response.json()

    def metadata(self):
        return self.request("GET", params={"fields":"sheets.properties(sheetId,title)"})["sheets"]

    def ensure(self):
        props = [x["properties"] for x in self.metadata()]
        matches = [x for x in props if x["title"] == TAB]
        if matches:
            self.sheet_id = matches[0]["sheetId"]
        else:
            if any(x["sheetId"] == TAB_ID for x in props):
                raise ValueError("reserved new ledger ID already used")
            self.sheet_id = TAB_ID
            requests = [
                {"addSheet":{"properties":{"sheetId":TAB_ID,"title":TAB,
                    "gridProperties":{"rowCount":1000,"columnCount":len(HEADER),"frozenRowCount":1}}}},
                {"updateCells":{"start":{"sheetId":TAB_ID,"rowIndex":0,"columnIndex":0},
                    "rows":[cells(HEADER)],"fields":"userEnteredValue"}}]
            try:
                self.request("POST", ":batchUpdate", json={"requests":requests})
            except Exception:
                # Reconcile once, never blindly retry an ambiguous create.
                if not any(x["properties"]["title"] == TAB and x["properties"]["sheetId"] == TAB_ID
                           for x in self.metadata()):
                    raise
        return self.read()

    def read(self):
        values = self.request("GET", "/values/" + quote("'" + TAB + "'!A:I", safe=""),
                              params={"valueRenderOption":"UNFORMATTED_VALUE"}).get("values", [])
        return audit(values)

    def save(self, row):
        return self.append_verified([row], single=True)[0]

    def save_many(self, rows):
        return self.append_verified(rows)[0]

    def append_verified(self, rows, *, single=False):
        """Return the receipt and the ledger verified by the same readback."""
        if single and len(rows) != 1:
            raise ValueError("EXPECTED_SINGLE_ROW")
        if not 1 <= len(rows) <= 20:
            raise ValueError("INVALID_ATOMIC_BATCH_SIZE")
        candidates = self.audit_rows([HEADER, *rows])
        before = self.read()
        if single and rows[0][0] in before:
            return "ALREADY_PRESENT", before
        if set(candidates) & set(before):
            raise ValueError("ATOMIC_BATCH_EXISTING_KEY")
        expected = {**before, **candidates}
        body = {"requests":[{"appendCells":{
            "sheetId":self.sheet_id,"rows":[cells(row) for row in rows],"fields":"userEnteredValue"}}]}
        if len(json.dumps(body, ensure_ascii=True).encode("utf-8")) > 1800000:
            raise ValueError("ATOMIC_BATCH_SIZE_LIMIT")
        try:
            self.request("POST", ":batchUpdate", json=body)
        except Exception:
            if self.read() != expected:
                raise RuntimeError("WRITE_OUTCOME_UNCONFIRMED") from None
            return "VERIFIED_AFTER_UNKNOWN_RESPONSE", expected
        if self.read() != expected:
            raise RuntimeError("POST_WRITE_VERIFICATION_FAILED")
        return "VERIFIED_SAVED", expected

    def replace_ids_verified(self, old, new):
        """One bounded results-row supplement under the existing workflow writer lock."""
        key = old[0]
        if self.sheet_id != TAB_ID or old[:7] != new[:7] or self.audit_rows([HEADER,new]).get(key) != new:
            raise ValueError("invalid ID replacement")
        proof = json.loads(new[7])["race"].get("RI3_horse_id_enrichment",{})
        if proof.get("original_payload_sha256") != old[8]:
            raise ValueError("invalid replacement original hash")
        before = self.read()
        if before.get(key) != old:
            raise ValueError("ID replacement stale row")
        # Audit reads preserve physical row order; header is zero-based row 0.
        index = list(before).index(key) + 1
        expected = {**before,key:new}
        body = {"requests":[{"updateCells":{
            "start":{"sheetId":self.sheet_id,"rowIndex":index,"columnIndex":7},
            "rows":[cells(new[7:9])],"fields":"userEnteredValue"}}]}
        try:
            self.request("POST", ":batchUpdate", json=body)
        except Exception:
            if self.read() != expected:
                raise RuntimeError("ID_ENRICHMENT_WRITE_OUTCOME_UNCONFIRMED") from None
            return "VERIFIED_IDS_AFTER_UNKNOWN_RESPONSE"
        if self.read() != expected:
            raise RuntimeError("ID_ENRICHMENT_POST_WRITE_VERIFICATION_FAILED")
        return "VERIFIED_IDS_SAVED"

class CaptureBatch:
    """Buffer only fully parsed official rows; use the existing atomic writer."""
    def __init__(self, ledger, present):
        self.ledger, self.present = ledger, present
        self.pending, self.bytes = [], 0
        self.saved, self.already, self.writes = 0, 0, 0

    def add(self, row):
        size = len(json.dumps(cells(row), ensure_ascii=True))
        # Keep spare overhead below the existing 1.8 MB atomic request limit.
        if self.pending and (len(self.pending) >= 12 or self.bytes + size > 1700000):
            self.flush()
        self.pending.append(row)
        self.bytes += size

    def flush(self):
        if not self.pending:
            return
        # Clear before submitting: an ambiguous failure must never resend.
        rows, self.pending = self.pending, []
        self.bytes = 0
        receipt, present = self.ledger.append_verified(rows, single=len(rows)==1)
        if receipt not in ("VERIFIED_SAVED","VERIFIED_AFTER_UNKNOWN_RESPONSE","ALREADY_PRESENT"):
            raise RuntimeError("RI3_UNRECOGNIZED_WRITE_RECEIPT")
        if receipt == "ALREADY_PRESENT" and len(rows)!=1:
            raise RuntimeError("RI3_UNRECOGNIZED_BATCH_RECEIPT")
        if any(row[0] not in present or (receipt.startswith("VERIFIED") and present[row[0]] != row) for row in rows):
            raise RuntimeError("RI3_RESULT_READBACK_UNVERIFIED")
        self.present = present
        if receipt.startswith("VERIFIED"):
            self.saved += len(rows)
            self.writes += 1
        else:
            self.already += 1
        for row in rows:
            print(canonical({"race_id":row[0],"runner_count":int(row[4]),"receipt":receipt}),flush=True)


def coverage(listed, present, held, *, cutoff, index_complete):
    """Compare explicitly listed keys only; never claim all races were published."""
    days = {}
    for key in sorted(listed):
        d = days.setdefault(key[:10], {"listed":0,"verified":0,"pending":0,"held":0})
        d["listed"] += 1
        d["verified"] += int(key in present)
        d["pending"] += int(key not in present)
        d["held"] += int(key in held)
    missing = sorted(set(listed) - set(present))
    return {"status":"RI3_COVERAGE", "index_traversal_complete":index_complete,
            "deadline_reached":cutoff, "listed_dates":days,
            "listed_keys":len(listed), "verified_listed_keys":len(listed)-len(missing),
            "pending_keys":missing, "held_keys":sorted(held),
            "all_listed_verified":bool(listed) and index_complete and not cutoff and not missing,
            "whole_day_completion_proven":False}

def select_candidates(listed, present, limit):
    # Round-robin by race number within older date, so one track does not
    # monopolize a bounded run. Fresh ledger keys always take precedence.
    return sorted(set(listed)-set(present), key=lambda key:(key[:10],int(key[-2:]),key))[ :limit]

def read_only_audit():
    ledger = Ledger()
    props = [x["properties"] for x in ledger.metadata()]
    matches = [x for x in props if x["title"] == TAB and x["sheetId"] == TAB_ID]
    if len(matches) != 1:
        raise RuntimeError("RI3_LEDGER_NOT_FOUND")
    present = ledger.read()
    print(canonical({"status":"RI3_LEDGER_AUDIT_OK","verified_races":len(present),
                     "verified_runners":sum(int(row[4]) for row in present.values()),
                     "acceptance_key_present":ACCEPTANCE_KEY in present,
                     "missing_horse_ids":sum(not runner.get("馬ID") for row in present.values()
                                         for runner in json.loads(row[7])["runners"]),
                     "capture_mode_rows":sum(json.loads(row[7])["race"].get("RI3_quality_schema") == "result_capture_v1" for row in present.values()),
                     "legacy_recorded_rows":sum(json.loads(row[7])["race"].get("RI3_origin") == "legacy_recorded" for row in present.values()),
                     "official_result_capture_rows":sum(json.loads(row[7])["race"].get("RI3_origin") == "official_result" for row in present.values()),
                     "source_linkage_pending_runners":sum(r.get("RI3_source_linkage_pending") is True for row in present.values() for r in json.loads(row[7])["runners"]),
                     "duplicate_keys":0,"hash_mismatches":0,"source_requests":0,"writes":0}))

MONTH_CURSOR_STAGE = "jra_official_month_cursor"
MONTH_CURSOR_FLOOR = date(2022,1,1)  # Owner's staged five-calendar-year collection target.


class MonthlyCursor:
    """Private progress in the existing management journal, not a second writer."""
    def __init__(self, ledger, seed, *, adapter=None, floor=MONTH_CURSOR_FLOOR):
        from full_history_production import Adapter
        from jra_source import reviewed_month_bounds
        self.seed, self.floor = seed, floor
        self.seed_start = reviewed_month_bounds(seed)[0]
        if self.floor.day != 1 or self.floor > self.seed_start:
            raise ValueError("invalid monthly archive floor")
        self.adapter = adapter if adapter is not None else Adapter(ledger, os.environ["GITHUB_RUN_ID"]+"/"+os.environ["GITHUB_RUN_ATTEMPT"],"JRA_INTAKE_MONTH_CURSOR")
        self.current = seed

    def load(self):
        from full_history_production import encoded, TAB
        from jra_source import reviewed_month_bounds
        columns = self.adapter.get(encoded(TAB,"C:C"),{"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
        if not columns or columns[0] != ["工程"]:
            raise RuntimeError("monthly cursor journal header mismatch")
        last = next((i for i in range(len(columns)-1,0,-1) if columns[i] == [MONTH_CURSOR_STAGE]),None)
        if last is None:
            return self.current
        row = self.adapter.get(encoded(TAB,f"A{last+1}:E{last+1}"),{"valueRenderOption":"UNFORMATTED_VALUE"}).get("values",[])
        if len(row)!=1 or len(row[0])!=5 or row[0][2:4]!=[MONTH_CURSOR_STAGE,"1/1"]:
            raise RuntimeError("monthly cursor journal row mismatch")
        state = json.loads(row[0][4])
        if state.get("domain")!="JRA_INTAKE_MONTH_CURSOR" or state.get("stage")!=MONTH_CURSOR_STAGE:
            raise RuntimeError("monthly cursor domain mismatch")
        if state.get("seed")!=self.seed or state.get("floor")!=self.floor.isoformat():
            return self.current
        completed = date.fromisoformat(state["completed_month"])
        if completed.day!=1 or not self.floor <= completed <= self.seed_start:
            raise RuntimeError("invalid completed cursor month")
        next_code = state["next_code"]
        if next_code is None:
            if completed != self.floor:raise RuntimeError("premature archive completion")
        elif reviewed_month_bounds(next_code)[1] != completed-timedelta(days=1) or completed<=self.floor:
            raise RuntimeError("invalid previous month cursor")
        self.current = next_code
        return self.current

    def advance(self, previous_code):
        from jra_source import reviewed_month_bounds
        if self.current is None:
            raise RuntimeError("archive cursor is already at floor")
        completed = reviewed_month_bounds(self.current)[0]
        if completed == self.floor:
            next_code = None
        else:
            if previous_code is None or reviewed_month_bounds(previous_code)[1] != completed-timedelta(days=1):
                raise RuntimeError("official previous-month navigation unverified")
            next_code = previous_code
        self.adapter.record_progress({"stage":MONTH_CURSOR_STAGE,"seed":self.seed,"floor":self.floor.isoformat(),
            "completed_month":completed.isoformat(),"next_code":next_code,
            "basis":"all official monthly meeting keys independently saved"},verify=True)
        self.current = next_code


def run(acceptance, *, historical_day=None, historical_since=None, reviewed_queue=None, reviewed_month_code=None, rolling_month=False):
    from jra_source import iter_published_result_days, retrieve_result, parse_result, SourceRetrievalError, reviewed_month_bounds
    if historical_day is not None and (acceptance or historical_day >= now().date()):
        raise ValueError("historical date intake requires a past JST date")
    start_date = historical_day if historical_day is not None else (None if acceptance else date.fromisoformat(os.environ["RI3_START_DATE"]))
    if historical_since is not None and (
            acceptance or historical_day is not None or start_date is None or historical_since >= start_date):
        raise ValueError("historical scheduled intake requires an approved date before cutover")
    if start_date is not None and now().date() < start_date:
        print(canonical({"status":"BEFORE_CUTOVER","writes":0}))
        return
    ledger = Ledger()
    present = ledger.ensure()
    batch = CaptureBatch(ledger,present)
    if acceptance and ACCEPTANCE_KEY in present:
        print(canonical({"race_id":ACCEPTANCE_KEY,"receipt":"ALREADY_PRESENT_VERIFIED","writes":0}))
        return
    day = historical_day if historical_day is not None else (ACCEPTANCE_DAY if acceptance else now().date())
    started = time.monotonic()
    limit = 1 if acceptance else 12
    cutoff_reached = False
    def allowed(_stage=None):
        nonlocal cutoff_reached
        if time.monotonic() - started >= 240:
            cutoff_reached = True
        return not cutoff_reached
    listed = {}
    examined = saved = 0
    held = set()
    index_complete = False
    try:
        dates = iter_published_result_days(day, check_previous_day=not acceptance and historical_day is None,
                                          max_lookback_days=1 if acceptance or historical_day is not None else 7,
                                          max_dates=1 if acceptance or historical_day is not None else 2,
                                          continue_listing=allowed)
        for results in dates:
            for key, url in results.items():
                if acceptance and key != ACCEPTANCE_KEY:
                    continue
                if not acceptance and not start_date <= date.fromisoformat(key[:10]) <= day:
                    continue
                if key in listed and listed[key] != url:
                    raise RuntimeError("conflicting official index key")
                listed[key] = url
        index_complete = allowed()
        if not index_complete:
            raise RuntimeError("RI3 index deadline reached")
        # Current official index results retain priority. Previously reviewed
        # official result URLs can use idle capacity, without a new writer or trigger.
        if not acceptance and historical_day is None and not set(listed)-set(present):
            queue_pending = {key: url for key, url in (reviewed_queue or {}).items() if key not in present}
            if queue_pending:
                listed.update(queue_pending)
                print(canonical({"status":"RI3_REVIEWED_QUEUE_SCOPE","pending":len(queue_pending)}), flush=True)
        # Existing owner-approved rolling historical discovery remains the fallback.
        if historical_since is not None and not set(listed)-set(present):
            oldest_limit = start_date - timedelta(days=1)
            current = now()
            rotation = current.date().toordinal() + current.hour // 2
            historical_listed = {}
            for results in iter_published_result_days(
                    oldest_limit, max_dates=1, continue_listing=allowed,
                    historical_since=historical_since, rotation=rotation, known_result_keys=present):
                for key, url in results.items():
                    if not historical_since <= date.fromisoformat(key[:10]) <= oldest_limit:
                        raise RuntimeError("historical official index outside approved interval")
                    if key in listed or key in historical_listed:
                        raise RuntimeError("conflicting historical index key")
                    historical_listed[key] = url
            index_complete = allowed()
            if not index_complete:
                raise RuntimeError("RI3 historical index deadline reached")
            listed.update(historical_listed)
            print(canonical({"status":"RI3_AUTO_HISTORICAL_SCOPE","since":historical_since.isoformat(),
                             "through":oldest_limit.isoformat(),"listed":len(historical_listed),
                             "pending":len(set(historical_listed)-set(present))}), flush=True)
        # A separately reviewed official calendar month extends discovery beyond
        # the normal payout-period index. All requests use the same source policy.
        if reviewed_month_code and not acceptance and historical_day is None and not set(listed)-set(present):
            cursor=MonthlyCursor(ledger,reviewed_month_code) if rolling_month else None
            active_code=cursor.load() if cursor is not None else reviewed_month_code
            # At most two month lists per invocation. A verified next-month
            # record persists before continuing, so this is not a lifetime cap.
            for _ in range(2 if cursor is not None else 1):
                if not active_code:
                    print(canonical({"status":"RI3_REVIEWED_MONTH_FLOOR_REACHED"}),flush=True)
                    break
                month_start, month_end = reviewed_month_bounds(active_code)
                if month_end >= day:
                    raise ValueError("reviewed month must be in the past")
                current = now()
                rotation = current.date().toordinal() + current.hour // 2
                month_listed = {}
                month_args={"reviewed_month_code":active_code}
                if cursor is not None:month_args["on_month_complete"]=cursor.advance
                for results in iter_published_result_days(
                        month_end, max_dates=1, continue_listing=allowed,
                        historical_since=month_start, rotation=rotation, known_result_keys=present,**month_args):
                    for key, url in results.items():
                        if not month_start <= date.fromisoformat(key[:10]) <= month_end:
                            raise RuntimeError("official archive key outside reviewed month")
                        if key not in listed:
                            month_listed[key] = url
                index_complete = allowed()
                if not index_complete:
                    raise RuntimeError("RI3 official month deadline reached")
                listed.update(month_listed)
                print(canonical({"status":"RI3_REVIEWED_MONTH_SCOPE","month":month_start.strftime("%Y-%m"),
                                 "listed":len(month_listed),"pending":len(set(month_listed)-set(present))}), flush=True)
                if month_listed or cursor is None or cursor.current == active_code:
                    break
                active_code=cursor.current
        for key in select_candidates(listed, present, limit):
            if not allowed():
                break
            examined += 1
            url = listed[key]
            try:
                race, runners = parse_result(retrieve_result(url), url, key, now().date().isoformat(), allow_incomplete=True)
                row = row_for(key, url, race, runners, now().isoformat())
            except SourceRetrievalError:
                raise
            except (ValueError, KeyError, TypeError) as exc:
                held.add(key)
                print(canonical({"race_id":key,"status":"HELD_VALIDATION","reason":validation_reason(exc)}), flush=True)
                continue
            if not allowed():
                break
            batch.add(row)
    except SourceRetrievalError as exc:
        print(canonical(exc.diagnostic()), flush=True)
        raise SystemExit(1) from None
    finally:
        # No new source request after a source stop or deadline. Previously valid
        # buffered rows still go through the same atomic writer and exact readback.
        try:
            batch.flush()
        finally:
            present, saved = batch.present, batch.saved
            print(canonical({"status":"RI3_RUN_SUMMARY","listed":len(listed),"examined":examined,
                             "held":len(held),"saved":saved,"verified_write_batches":batch.writes,
                             "mode":"historical-date" if historical_day is not None else "acceptance" if acceptance else "scheduled"}), flush=True)
            print(canonical(coverage(listed,present,held,cutoff=cutoff_reached,index_complete=index_complete)), flush=True)
    if acceptance and saved != 1:
        raise SystemExit("Acceptance requires one newly verified race")
    if cutoff_reached or held:
        raise SystemExit("Incomplete run: deadline or held validation; inspect coverage")
    if not acceptance and set(listed)-set(present):
        print("::warning::RI3 listed keys remain pending; inspect coverage, subsequent scheduled run required")
    if historical_day is not None and not listed:
        print(canonical({"status":"RI3_HISTORICAL_DATE_NOT_LISTED","date":historical_day.isoformat(),"writes":0}))
        raise SystemExit("Official index does not list requested date; use explicit official result URLs")
    if not acceptance and not listed:
        print("RI3_NO_ELIGIBLE_LISTED_KEY: not a proof of entire-day completion")

def backfill_targets(intent, *, today=None):
    """Parse one explicit owner-reviewed list of 1–5 official result URLs."""
    from jra_source import result_race_token, validate_past_result_write, TRACKS
    lines = [line for line in intent.splitlines() if line.startswith("RI3-JRA-Backfill:")]
    if len(lines) != 1:
        raise ValueError("exactly one backfill intent line required")
    urls = lines[0].split(":", 1)[1].split()
    if not 1 <= len(urls) <= 5:
        raise ValueError("backfill requires 1–5 reviewed result URLs")
    targets = {}
    for url in urls:
        token = result_race_token(url)
        track = int(token[:2])
        if not 1 <= track <= len(TRACKS):
            raise ValueError("invalid backfill track")
        day = datetime.strptime(token[-8:], "%Y%m%d").date()
        if token[2:6] != str(day.year):
            raise ValueError("backfill token year mismatch")
        key = f"{day.isoformat()}-{tuple(TRACKS.values())[track-1]}-{token[10:12]}"
        validate_past_result_write(key, today=today or now().date())
        if key in targets:
            raise ValueError("duplicate backfill key")
        targets[key] = url
    return targets


def reviewed_backfill_queue(contents, *, today=None):
    """Existing explicit URL validation; one public official URL per line."""
    targets = {}
    for line in contents.splitlines():
        url = line.strip()
        if not url or url.startswith("#"):
            continue
        selected = backfill_targets("RI3-JRA-Backfill: " + url, today=today)
        if len(selected) != 1 or set(selected) & targets.keys():
            raise ValueError("duplicate or malformed reviewed queue entry")
        targets.update(selected)
    return targets


def backfill_date_target(intent, *, today=None):
    """Optional exact historical date; existing explicit URL intent remains supported."""
    lines = [line for line in intent.splitlines() if line.startswith("RI3-JRA-Backfill:")]
    if len(lines) != 1:
        raise ValueError("exactly one backfill intent line required")
    value = lines[0].split(":",1)[1].strip()
    if not value.startswith("date="):
        return None
    if not re.fullmatch(r"date=\d{4}-\d{2}-\d{2}", value):
        raise ValueError("expected one date=YYYY-MM-DD")
    requested = date.fromisoformat(value[5:])
    if requested >= (today or now().date()):
        raise ValueError("historical date intake requires a past JST date")
    return requested


def run_backfill(intent):
    """Use the normal official capture and atomic writer; never touch legacy rows."""
    historical_day = backfill_date_target(intent)
    if historical_day is not None:
        run(False, historical_day=historical_day)
        return
    from jra_source import retrieve_result, parse_result, SourceRetrievalError
    targets = backfill_targets(intent)
    ledger = Ledger()
    present = ledger.ensure()
    batch = CaptureBatch(ledger,present)
    started = time.monotonic()
    saved, held, already = 0, [], 0
    try:
        for key, url in targets.items():
            if key in present:
                already += 1
                print(canonical({"race_id":key,"receipt":"ALREADY_PRESENT_VERIFIED","writes":0}), flush=True)
                continue
            if time.monotonic() - started >= 240:
                raise RuntimeError("RI3 backfill deadline reached")
            try:
                race, runners = parse_result(retrieve_result(url), url, key, now().date().isoformat(), allow_incomplete=True)
                row = row_for(key, url, race, runners, now().isoformat())
            except SourceRetrievalError as exc:
                print(canonical(exc.diagnostic()), flush=True)
                raise SystemExit(1) from None
            except (ValueError, KeyError, TypeError) as exc:
                held.append(key)
                print(canonical({"race_id":key,"status":"HELD_VALIDATION","reason":validation_reason(exc)}), flush=True)
                continue
            if time.monotonic() - started >= 240:
                raise RuntimeError("RI3 backfill deadline reached")
            batch.add(row)
    finally:
        try:
            batch.flush()
        finally:
            present, saved = batch.present, batch.saved
            already += batch.already
            print(canonical({"status":"RI3_BACKFILL_SUMMARY","requested":len(targets),
                             "saved":saved,"already":already,"held":held,"verified_write_batches":batch.writes,
                             "pending":sorted(set(targets)-set(present))}), flush=True)
    if held or set(targets)-set(present):
        raise SystemExit("Backfill incomplete: inspect summary")


def run_horse_ids(intent):
    """Explicit one-race enrichment using the existing official result retriever and writer."""
    from jra_source import retrieve_result, parse_result, SourceRetrievalError
    if any(line.startswith("RI3-JRA-Backfill:") for line in intent.splitlines()):
        raise ValueError("mixed write intents")
    lines = [line for line in intent.splitlines() if line.startswith("RI3-JRA-Horse-ID:")]
    if len(lines) != 1 or len(lines[0].split(":",1)[1].split()) != 1:
        raise ValueError("exactly one reviewed ID enrichment target required")
    targets = backfill_targets(lines[0].replace("RI3-JRA-Horse-ID:", "RI3-JRA-Backfill:",1))
    key,url = next(iter(targets.items()))
    ledger = Ledger()
    if not any(x["properties"] == {"sheetId":TAB_ID,"title":TAB} for x in ledger.metadata()):
        raise ValueError("existing RI3 result ledger missing")
    ledger.sheet_id = TAB_ID
    present = ledger.read()
    if key not in present or present[key][5] != url:
        raise ValueError("existing exact source URL required")
    original = present[key]
    if all(r.get("馬ID") for r in json.loads(original[7])["runners"]):
        print(canonical({"status":"RI3_ID_ENRICHMENT_ALREADY_COMPLETE","race_id":key,"writes":0}))
        return
    try:
        document = retrieve_result(url)
    except SourceRetrievalError as exc:
        print(canonical(exc.diagnostic()), flush=True)
        raise SystemExit(1) from None
    observed = now().isoformat()
    fresh_race, fresh_runners = parse_result(document,url,key,now().date().isoformat(),allow_incomplete=True)
    updated = make_enrichment(original,fresh_race,fresh_runners,document,observed)
    proof = json.loads(updated[7])["race"]["RI3_horse_id_enrichment"]
    receipt = ledger.replace_ids_verified(original,updated)
    print(canonical({"status":"RI3_ID_ENRICHMENT_COMPLETE","race_id":key,
                     "filled_ids":len(proof["filled_numbers"]),"receipt":receipt,
                     "original_payload_sha256":original[8],"new_payload_sha256":updated[8]}))


def self_test():
    from jra_source import source_stop_self_test
    source_stop_self_test()
    assert validation_reason(ValueError("Unexpected JRA result structure: RESULT_UNIT")) == "SOURCE_STRUCTURE_RESULT_UNIT"
    assert validation_reason(ValueError("Unexpected JRA result structure: HEADER")) == "SOURCE_STRUCTURE_HEADER"
    assert validation_reason(ValueError("Unexpected JRA result structure: HEADER_FIELD")) == "SOURCE_STRUCTURE_HEADER_FIELD"
    assert validation_reason(ValueError("Unexpected JRA result structure: RACE_NUMBER")) == "SOURCE_STRUCTURE_RACE_NUMBER"
    assert validation_reason(ValueError("Unexpected JRA result structure: BABA")) == "SOURCE_STRUCTURE_BABA"
    assert validation_reason(ValueError("Unexpected JRA result structure: SURFACE_ROWS")) == "SOURCE_STRUCTURE_SURFACE_ROWS"
    for shape in ("EMPTY", "TURF_DIRT", "OTHER"):
        assert validation_reason(ValueError("Unexpected JRA result structure: SURFACE_ROWS_" + shape)) == "SOURCE_STRUCTURE_SURFACE_ROWS_" + shape
    assert validation_reason(ValueError("Unexpected JRA result structure: SURFACE_LABEL")) == "SOURCE_STRUCTURE_SURFACE_LABEL"
    assert validation_reason(ValueError("Unexpected JRA result structure: WEATHER")) == "SOURCE_STRUCTURE_WEATHER"
    assert validation_reason(ValueError("Unexpected JRA result structure: SURFACE_CONDITION")) == "SOURCE_STRUCTURE_SURFACE_CONDITION"
    assert validation_reason(ValueError("Unexpected JRA result structure: RUNNER_CELL")) == "SOURCE_STRUCTURE_RUNNER_CELL"
    assert validation_reason(ValueError("Unexpected JRA result structure: HORSE_LINK")) == "SOURCE_STRUCTURE_HORSE_LINK"
    assert validation_reason(ValueError("Unexpected JRA result structure: LAPS")) == "SOURCE_STRUCTURE_LAPS"
    assert validation_reason(ValueError("Unexpected JRA result structure: secret")) == "UNCLASSIFIED"
    assert validation_reason(ValueError("JRA result runner numbers are incomplete")) == "RUNNER_NUMBERING"
    assert validation_reason(ValueError("Missing result placing or status")) == "PLACING_OR_STATUS"
    assert validation_reason(ValueError("JRA result has no completed winning time")) == "WINNING_TIME"
    assert validation_reason(KeyError("test secret")) == "MISSING_FIELD"
    assert validation_reason(TypeError("test secret")) == "INVALID_FIELD_TYPE"
    assert validation_reason(ValueError("test secret https://example.invalid")) == "UNCLASSIFIED"
    key = "2026-12-13-CHUKYO-01"
    url = "https://www.jra.go.jp/test"
    race = {"レースID":key,"開催日":"2026-12-13","R":"1","出典URL":url}
    runner = {"レースID":key,"馬ID":"2024100001","馬番":"1","馬名":"TEST","着順":"1","出典URL":url}
    stamp = "2026-12-15T22:00:00+09:00"
    row = row_for(key,url,race,[runner],stamp)
    assert audit([HEADER,row]) == {key:row}
    bad = row.copy()
    bad[8] = "0"*64
    for rows in ([HEADER,row,row],[HEADER,row[:-1]],[HEADER,bad],[["bad"]]):
        try:
            audit(rows)
        except ValueError:
            continue
        raise AssertionError("invalid ledger accepted")
    for runners in ([runner,runner], [{**runner,"馬ID":""}], [{**runner,"馬番":"2"}]):
        try:
            row_for(key,url,race,runners,stamp)
        except ValueError:
            continue
        raise AssertionError("invalid candidate accepted")
    class Fake(Ledger):
        sheet_id = 1
        def __init__(self, outcome):
            self.rows = {}
            self.outcome = outcome
            self.calls = 0
        def read(self):
            return dict(self.rows)
        def request(self,*args,**kwargs):
            self.calls += 1
            if self.outcome != "missing":
                self.rows[key] = row
            if self.outcome != "normal":
                raise RuntimeError("simulated")
    for outcome, expected in (("normal","VERIFIED_SAVED"),("unknown","VERIFIED_AFTER_UNKNOWN_RESPONSE")):
        fake = Fake(outcome)
        assert Ledger.save(fake,row) == expected and fake.calls == 1
        assert Ledger.save(fake,row) == "ALREADY_PRESENT" and fake.calls == 1
    fake = Fake("missing")
    try:
        Ledger.save(fake,row)
    except RuntimeError:
        assert fake.calls == 1
    else:
        raise AssertionError("unknown missing write accepted")
    # The same ledger writer atomically appends a batch and reconciles an ambiguous response.
    second_key = "2026-12-13-CHUKYO-02"
    second = row_for(second_key,url,{**race,"レースID":second_key,"R":"2"},
                     [{**runner,"レースID":second_key}],stamp)
    class FakeBatch(Fake):
        def request(self,*args,**kwargs):
            self.calls += 1
            if self.outcome != "missing":
                self.rows.update({key:row,second_key:second})
            if self.outcome != "normal":
                raise RuntimeError("synthetic")
    for outcome,status in (("normal","VERIFIED_SAVED"),("unknown","VERIFIED_AFTER_UNKNOWN_RESPONSE")):
        fake=FakeBatch(outcome)
        assert Ledger.save_many(fake,[row,second]) == status and fake.calls == 1
        try:
            Ledger.save_many(fake,[row,second])
        except ValueError:
            assert fake.calls == 1
        else:
            raise AssertionError("existing batch key accepted")
    fake=FakeBatch("missing")
    try:
        Ledger.save_many(fake,[row,second])
    except RuntimeError:
        assert fake.calls == 1
    else:
        raise AssertionError("ambiguous missing batch accepted")
    listed = {"2026-12-16-TOKYO-01":"a","2026-12-16-CHUKYO-01":"b",
              "2026-12-16-CHUKYO-02":"c","2026-12-17-NAKAYAMA-01":"d"}
    assert select_candidates(listed, {}, 2)==["2026-12-16-CHUKYO-01","2026-12-16-TOKYO-01"]
    c = coverage(listed, {"2026-12-16-TOKYO-01":row}, {"2026-12-16-CHUKYO-01"},
                 cutoff=False,index_complete=True)
    assert c["verified_listed_keys"]==1 and len(c["pending_keys"])==3
    assert not c["all_listed_verified"] and not c["whole_day_completion_proven"]
    assert coverage(listed,listed,set(),cutoff=False,index_complete=True)["all_listed_verified"]
    assert not coverage(listed,listed,set(),cutoff=True,index_complete=False)["all_listed_verified"]
    assert not coverage({}, {},set(),cutoff=False,index_complete=True)["all_listed_verified"]
    # Run the actual post-cutover orchestration, with synthetic inputs only.
    from unittest.mock import Mock, patch
    from datetime import datetime
    from zoneinfo import ZoneInfo
    current=datetime(2026,12,16,20,tzinfo=ZoneInfo("Asia/Tokyo"))
    newkey="2026-12-16-CHUKYO-01"
    newrace={**race,"レースID":newkey,"開催日":"2026-12-16"}
    newrunner={**runner,"レースID":newkey}
    newrow=row_for(newkey,url,newrace,[newrunner],current.isoformat())
    led=Mock()
    led.ensure.return_value={}
    led.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]), patch("jra_source.retrieve_result",return_value="synthetic"), patch("jra_source.parse_result",return_value=(newrace,[newrunner])):
        run(False)
        led.append_verified.assert_called_once_with([newrow], single=True)
        led.read.assert_not_called()
        led.append_verified.return_value=("VERIFIED_SAVED",{})
        try:
            run(False)
        except RuntimeError as exc:
            assert str(exc)=="RI3_RESULT_READBACK_UNVERIFIED"
        else:
            raise AssertionError("missing readback treated as saved")
    # Production orchestration merges independent race captures into one verified batch.
    newkey2="2026-12-16-CHUKYO-02"
    race2={**newrace,"レースID":newkey2,"R":"2"}
    runner2={**newrunner,"レースID":newkey2}
    newrow2=row_for(newkey2,url,race2,[runner2],current.isoformat())
    led=Mock()
    led.ensure.return_value={}
    led.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow,newkey2:newrow2})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch("jra_source.iter_published_result_days",return_value=[{newkey:url,newkey2:url}]), patch("jra_source.retrieve_result",return_value="synthetic"), patch("jra_source.parse_result",side_effect=[(newrace,[newrunner]),(race2,[runner2])]):
        run(False)
        led.append_verified.assert_called_once_with([newrow,newrow2], single=False)
    # A terminal source stop saves only previously parsed rows, never retrieves another source.
    from jra_source import SourceRetrievalError
    led.reset_mock()
    led.ensure.return_value={}
    led.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=led), patch("jra_source.iter_published_result_days",return_value=[{newkey:url,newkey2:url}]), patch("jra_source.retrieve_result",side_effect=["synthetic",SourceRetrievalError("private",phase="RESULT",reason="HTTP",http_status=403)]) as fetch, patch("jra_source.parse_result",return_value=(newrace,[newrunner])) as parse:
        try:run(False)
        except SystemExit as exc:assert exc.code==1
        else:raise AssertionError("source failure lost")
        assert fetch.call_count==2 and parse.call_count==1
        led.append_verified.assert_called_once_with([newrow],single=True)
    # Ambiguous batch write is never blindly retried by the buffer.
    failed=Mock()
    failed.append_verified.side_effect=RuntimeError("ambiguous")
    batch=CaptureBatch(failed,{})
    batch.add(newrow);batch.add(newrow2)
    try:batch.flush()
    except RuntimeError:pass
    else:raise AssertionError("ambiguous batch treated as success")
    batch.flush()
    failed.append_verified.assert_called_once_with([newrow,newrow2],single=False)
    print("RI3_CAPTURE_BATCH_SELF_TEST_OK")
    official_url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604040120261213/1B"
    capture_race = {**race,"出典URL":official_url,"RI3_quality_schema":"result_capture_v1",
                    "RI3_origin":"official_result","RI3_missing_horse_ids":1}
    missing_id = {**runner,"出典URL":official_url,"馬ID":""}
    captured = row_for(key,official_url,capture_race,[missing_id],stamp)
    assert audit([HEADER,captured]) == {key:captured}
    for bad_race, bad_runners in [(dict(capture_race,RI3_missing_horse_ids=0),[missing_id]),
                                 (capture_race,[missing_id,missing_id]),
                                 (dict(capture_race,RI3_origin="unknown"),[missing_id])]:
        try:
            row_for(key,official_url,bad_race,bad_runners,stamp)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid capture accepted")
    # An official result without a profile link, age, frame, weight parse or corner parse
    # must survive as captured data; the strict historical path still rejects it.
    from jra_source import parse_result
    fixture = """<div><div class="race_result_unit"><div class="race_header">
    <div class="date">2026年12月13日（日） 4回中京4日</div>
    <div class="race_number"><img alt="1レース"/></div>
    <div class="course">コース：1,200メートル（芝・左）</div>
    <div class="baba"><ul><li class="weather"><span class="txt">晴</span></li>
    <li><span class="cap">芝</span><span class="txt">良</span></li></ul></div>
    <div class="rule">定量</div><div class="race_name">TEST</div>
    <div class="category">3歳以上</div><div class="class">1勝</div></div>
    <table><tbody><tr><td class="num">1</td><td class="horse">TEST A</td>
    <td class="age">未掲載</td><td class="waku"></td><td class="place">1</td>
    <td class="corner"><ul><li title="未解析">3</li></ul></td><td class="h_weight">未掲載</td>
    <td class="weight">55</td><td class="jockey">TEST</td><td class="trainer">TEST</td>
    <td class="time"></td><td class="margin"></td><td class="f_time"></td><td class="pop"></td>
    </tr></tbody></table></div></div>"""
    surface_fixture = '<li><span class="cap">芝</span><span class="txt">良</span></li>'
    for replacement, shape in (
        ("", "EMPTY"),
        (surface_fixture + '<li><span class="cap">ダート</span><span class="txt">良</span></li>', "TURF_DIRT"),
        (surface_fixture * 2, "OTHER"),
    ):
        try:
            parse_result(fixture.replace(surface_fixture, replacement), official_url, key,
                         "2026-12-16", allow_incomplete=True)
        except ValueError as exc:
            assert validation_reason(exc) == "SOURCE_STRUCTURE_SURFACE_ROWS_" + shape
        else:
            raise AssertionError("ambiguous surface accepted")
    obstacle_fixture = fixture.replace("3歳以上</div>", "障害3歳以上</div>").replace(
        surface_fixture, surface_fixture + '<li><span class="cap">ダート</span><span class="txt">重</span></li>')
    obstacle_race, obstacle_runners = parse_result(obstacle_fixture, official_url, key,
                                                   "2026-12-16", allow_incomplete=True)
    assert obstacle_race["芝ダート障害"] == "障害"
    assert obstacle_race["馬場状態"] == "芝:良／ダート:重"
    assert obstacle_race["RI3_surface_conditions"] == {"芝": "良", "ダート": "重"}
    row_for(key, official_url, obstacle_race, obstacle_runners, stamp)
    for invalid in (obstacle_fixture.replace(">重</span>", ">未知</span>"),
                    obstacle_fixture.replace(">重</span>", "></span>")):
        try:
            parse_result(invalid, official_url, key, "2026-12-16", allow_incomplete=True)
        except ValueError as exc:
            assert validation_reason(exc) == "SOURCE_STRUCTURE_SURFACE_CONDITION"
        else:
            raise AssertionError("invalid obstacle surface condition accepted")
    parsed_race, parsed_runners = parse_result(fixture,official_url,key,"2026-12-16",allow_incomplete=True)
    assert parsed_race["RI3_missing_horse_ids"] == 1 and parsed_runners[0]["馬ID"] == ""
    assert parsed_runners[0]["RI3_raw_weight"] == "未掲載" and parsed_runners[0]["RI3_corner_unparsed"]
    row_for(key,official_url,parsed_race,parsed_runners,stamp)
    try:
        parse_result(fixture,official_url,key,"2026-12-16")
    except ValueError:
        pass
    else:
        raise AssertionError("strict caller unexpectedly accepted incomplete optional fields")
    sparse = fixture.replace('<td class="time"></td>', '').replace('<td class="waku"></td>', '')
    _, rows = parse_result(sparse,official_url,key,"2026-12-16",allow_incomplete=True)
    assert rows[0]["走破時計"] == rows[0]["枠番"] == ""
    for required in ('<td class="num">1</td>', '<td class="horse">TEST A</td>', '<td class="place">1</td>'):
        try:
            parse_result(sparse.replace(required, ''),official_url,key,"2026-12-16",allow_incomplete=True)
        except ValueError:
            continue
        raise AssertionError("missing core result accepted")
    # Explicit backfill verifies all targets before opening the ledger.
    intent = "RI3-JRA-Backfill: " + official_url
    assert backfill_targets(intent,today=date(2026,12,16)) == {key:official_url}
    for invalid in ("", intent+" "+official_url, intent.replace("www.jra.go.jp","evil.example"),
                    intent.replace("20261213","20261216"), intent+"\n"+intent):
        try:
            backfill_targets(invalid,today=date(2026,12,16))
        except ValueError:
            pass
        else:
            raise AssertionError("invalid backfill accepted")
    led = Mock()
    led.ensure.return_value = {}
    led.append_verified.return_value = ("VERIFIED_SAVED",{key:captured})
    with patch(__name__+".now",return_value=datetime.fromisoformat(stamp)), patch(__name__+".Ledger",return_value=led), patch("jra_source.retrieve_result",return_value="fixture") as fetch, patch("jra_source.parse_result",return_value=(capture_race,[missing_id])):
        run_backfill(intent)
        led.append_verified.assert_called_once_with([captured],single=True)
        led.ensure.return_value={key:captured}
        fetch.reset_mock()
        run_backfill(intent)
        fetch.assert_not_called()

    date_intent = "RI3-JRA-Backfill: date=2026-12-13"
    assert backfill_date_target(date_intent,today=date(2026,12,16)) == date(2026,12,13)
    assert backfill_date_target(intent,today=date(2026,12,16)) is None
    for invalid in ("RI3-JRA-Backfill: date=2026-12-16",
                    "RI3-JRA-Backfill: date=2026-12-17",
                    date_intent+" "+official_url,
                    date_intent+"\n"+date_intent,
                    "RI3-JRA-Backfill: date=2026-02-31"):
        try:
            backfill_date_target(invalid,today=date(2026,12,16))
        except ValueError:
            pass
        else:
            raise AssertionError("invalid historical date accepted")
    historical = Mock()
    historical.ensure.return_value={}
    historical.append_verified.return_value=("VERIFIED_SAVED",{key:captured})
    with patch(__name__+".now",return_value=datetime.fromisoformat(stamp)), patch(__name__+".Ledger",return_value=historical), patch("jra_source.iter_published_result_days",return_value=[{key:official_url,newkey:url}]) as index, patch("jra_source.retrieve_result",return_value="fixture") as fetch, patch("jra_source.parse_result",return_value=(capture_race,[missing_id])):
        run_backfill(date_intent)
        assert index.call_args.args == (date(2026,12,13),)
        assert index.call_args.kwargs["check_previous_day"] is False
        fetch.assert_called_once_with(official_url)
        historical.append_verified.assert_called_once_with([captured],single=True)
        historical.ensure.return_value={key:captured}
        fetch.reset_mock()
        run_backfill(date_intent)
        fetch.assert_not_called()
        index.return_value=[]
        try:
            run_backfill(date_intent)
        except SystemExit:
            pass
        else:
            raise AssertionError("unlisted date treated as complete")
        fetch.assert_not_called()

    # A classified source stop must be terminal for every result route.
    # No parsing, replacement, append, raw detail, or second source call.
    from jra_source import SourceRetrievalError
    from contextlib import redirect_stdout
    from io import StringIO
    error = SourceRetrievalError("PRIVATE_RAW_DETAIL", phase="ROBOTS", reason="HTTP", http_status=403)
    for mode in ("index","scheduled","backfill","horse-id"):
        stopped_ledger = Mock()
        stopped_ledger.ensure.return_value = {}
        stopped_ledger.metadata.return_value = [{"properties":{"sheetId":TAB_ID,"title":TAB}}]
        stopped_ledger.read.return_value = {key:captured}
        output = StringIO()
        index = Mock(side_effect=error) if mode == "index" else Mock(return_value=[{newkey:url}])
        with patch.dict(os.environ, {"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=stopped_ledger), patch("jra_source.iter_published_result_days",new=index), patch("jra_source.retrieve_result",side_effect=error) as fetch, patch("jra_source.parse_result") as parse, redirect_stdout(output):
            try:
                if mode in ("index","scheduled"):
                    run(False)
                elif mode == "backfill":
                    run_backfill(intent)
                else:
                    run_horse_ids("RI3-JRA-Horse-ID: " + official_url)
            except SystemExit as exc:
                assert exc.code == 1
            else:
                raise AssertionError("source stop treated as success")
        assert output.getvalue().count(canonical(error.diagnostic())) == 1
        assert "PRIVATE_RAW_DETAIL" not in output.getvalue()
        assert fetch.call_count == (0 if mode == "index" else 1)
        parse.assert_not_called()
        stopped_ledger.append_verified.assert_not_called()
        stopped_ledger.replace_ids_verified.assert_not_called()
    # Automatic historical intake is disabled by default and cannot override current pending results.
    from jra_source import historical_index_dates
    meetings = {("20261213","a"):1,("20261212","b"):2,("20261216","c"):3,("20261201","d"):4}
    assert historical_index_dates(meetings,date(2026,12,15),date(2026,12,12),0)==["20261213","20261212"]
    assert historical_index_dates(meetings,date(2026,12,15),date(2026,12,12),1)==["20261212","20261213"]
    # Complete 12-race meetings no longer consume the historical date slot.
    from jra_source import TRACKS
    track_names=tuple(TRACKS.values())
    official_meetings={("20261213","0100000001"):1,("20261213","0200000001"):2,
                       ("20261212","0100000002"):3,("20261201","0100000003"):4}
    known={f"2026-12-13-{track}-{n:02d}" for track in track_names[:2] for n in range(1,13)}
    assert historical_index_dates(official_meetings,date(2026,12,15),date(2026,12,12),0,
                                  known_result_keys=known)==["20261212"]
    known.remove(f"2026-12-13-{track_names[1]}-12")
    assert historical_index_dates(official_meetings,date(2026,12,15),date(2026,12,12),0,
                                  known_result_keys=known)==["20261213","20261212"]
    auto = Mock()
    auto.ensure.return_value={newkey:newrow}
    auto_row = row_for(key,official_url,capture_race,[missing_id],current.isoformat())
    auto.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow,key:auto_row})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",side_effect=[[{newkey:url}],[{key:official_url}]]) as idx, patch("jra_source.retrieve_result",return_value="fixture") as fetch, patch("jra_source.parse_result",return_value=(capture_race,[missing_id])):
        run(False,historical_since=date(2026,12,12))
        assert idx.call_count == 2
        assert idx.call_args.args == (date(2026,12,15),)
        assert idx.call_args.kwargs["historical_since"] == date(2026,12,12)
        assert set(idx.call_args.kwargs["known_result_keys"])=={newkey}
        fetch.assert_called_once_with(official_url)
        auto.append_verified.assert_called_once_with([auto_row],single=True)
    auto.reset_mock()
    auto.ensure.return_value={}
    auto.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]) as idx, patch("jra_source.retrieve_result",return_value="fixture"), patch("jra_source.parse_result",return_value=(newrace,[newrunner])):
        run(False,historical_since=date(2026,12,12))
        assert idx.call_count == 1
        auto.append_verified.assert_called_once_with([newrow],single=True)
        for bad in (date(2026,12,16),date(2026,12,17)):
            try:
                run(False,historical_since=bad)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid scheduled historical scope accepted")
    # Reviewed queue uses same collector; already-saved keys are not fetched.
    queue = reviewed_backfill_queue("# reviewed\n" + official_url + "\n", today=current.date())
    assert queue == {key:official_url}
    auto.reset_mock()
    auto.ensure.return_value={newkey:newrow}
    auto.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow,key:auto_row})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]) as idx, patch("jra_source.retrieve_result",return_value="fixture") as fetch, patch("jra_source.parse_result",return_value=(capture_race,[missing_id])):
        run(False,reviewed_queue=queue)
        assert idx.call_count == 1
        fetch.assert_called_once_with(official_url)
        auto.append_verified.assert_called_once_with([auto_row],single=True)
    auto.reset_mock()
    auto.ensure.return_value={newkey:newrow,key:auto_row}
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]), patch("jra_source.retrieve_result") as fetch:
        run(False,reviewed_queue=queue)
        fetch.assert_not_called()
        auto.append_verified.assert_not_called()
    auto.reset_mock()
    auto.ensure.return_value={}
    auto.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]), patch("jra_source.retrieve_result",return_value="fixture") as fetch, patch("jra_source.parse_result",return_value=(newrace,[newrunner])):
        run(False,reviewed_queue=queue)
        fetch.assert_called_once_with(url)
    # A reviewed month is inspected only after current and reviewed URL gaps clear.
    from jra_source import reviewed_month_bounds
    assert reviewed_month_bounds("pw01skl10202611/78")== (date(2026,11,1),date(2026,11,30))
    auto.reset_mock()
    auto.ensure.return_value={newkey:newrow,key:auto_row}
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",side_effect=[[{newkey:url}],[]]) as idx, patch("jra_source.retrieve_result") as fetch:
        run(False,reviewed_queue=queue,reviewed_month_code="pw01skl10202611/78")
        assert idx.call_count==2
        assert idx.call_args.kwargs["reviewed_month_code"]=="pw01skl10202611/78"
        assert idx.call_args.args==(date(2026,11,30),)
        fetch.assert_not_called()
        auto.append_verified.assert_not_called()
    auto.reset_mock()
    auto.ensure.return_value={}
    auto.append_verified.return_value=("VERIFIED_SAVED",{newkey:newrow})
    with patch.dict(os.environ,{"RI3_START_DATE":"2026-12-16"}), patch(__name__+".now",return_value=current), patch(__name__+".Ledger",return_value=auto), patch("jra_source.iter_published_result_days",return_value=[{newkey:url}]) as idx, patch("jra_source.retrieve_result",return_value="fixture"), patch("jra_source.parse_result",return_value=(newrace,[newrunner])):
        run(False,reviewed_month_code="pw01skl10202611/78")
        assert idx.call_count==1
    from lxml import html
    from jra_source import reviewed_previous_month_code
    from unittest.mock import Mock
    fixture = html.fromstring("""<div><a onclick="return doAction('/JRADB/accessS.html', 'pw01skl10202610/AA');">previous</a><a onclick="return doAction('/JRADB/accessS.html', 'pw01skl10202511/BB');">previous year</a></div>""")
    assert reviewed_previous_month_code(fixture,date(2026,11,1))=="pw01skl10202610/AA"
    a = Mock()
    a.get.return_value={"values":[["工程"]]}
    cursor = MonthlyCursor(None,"pw01skl10202611/78",adapter=a,floor=date(2026,10,1))
    assert cursor.load()=="pw01skl10202611/78"
    cursor.advance("pw01skl10202610/AA")
    assert cursor.current=="pw01skl10202610/AA" and a.record_progress.call_args.kwargs["verify"] is True
    event={"domain":"JRA_INTAKE_MONTH_CURSOR",**a.record_progress.call_args.args[0]}
    a.get.side_effect=[{"values":[["工程"],[MONTH_CURSOR_STAGE]]},{"values":[["id","stamp",MONTH_CURSOR_STAGE,"1/1",json.dumps(event)]]}]
    resumed=MonthlyCursor(None,"pw01skl10202611/78",adapter=a,floor=date(2026,10,1))
    assert resumed.load()=="pw01skl10202610/AA"
    resumed.advance(None)
    assert resumed.current is None
    print("RI3_REVIEWED_MONTH_CURSOR_SELF_TEST_OK")
    print("RI3_REVIEWED_MONTH_SELF_TEST_OK")
    print("RI3_REVIEWED_QUEUE_SELF_TEST_OK")
    print("RI3_AUTO_HISTORICAL_INTAKE_SELF_TEST_OK")
    print("RI3_SOURCE_STOP_ORCHESTRATION_SELF_TEST_OK")
    # Complete fresh official identities may fill blanks, but never overwrite results or existing IDs.
    from copy import deepcopy
    expected_missing = deepcopy(capture_race)
    expected_missing["RI3_missing_horse_ids"] = 1
    expected_missing["1着馬ID"] = ""
    baseline = row_for(key,official_url,expected_missing,[missing_id],stamp)
    fresh = {**missing_id,"馬ID":"2024100001"}
    fresh_race = {**expected_missing,"RI3_missing_horse_ids":0,"1着馬ID":"2024100001"}
    updated = make_enrichment(baseline,fresh_race,[fresh],"fixture decoded HTML","2026-12-16T10:00:00+09:00")
    assert updated[:7] == baseline[:7] and audit([HEADER,updated])[key] == updated
    assert json.loads(updated[7])["runners"][0]["馬ID"] == "2024100001"
    assert json.loads(updated[7])["race"]["RI3_origin"] == expected_missing["RI3_origin"]
    for bad in ({**fresh,"馬名":"OTHER"},{**fresh,"着順":"2"},{**fresh,"馬ID":""}):
        try:
            make_enrichment(baseline,fresh_race,[bad],"fixture","2026-12-16T10:00:00+09:00")
        except ValueError:
            continue
        raise AssertionError("unsafe enrichment accepted")
    tampered = json.loads(updated[7])
    tampered["runners"][0]["馬名"] = "changed"
    wrong = updated[:7] + [canonical(tampered),digest(canonical(tampered))]
    try:
        audit([HEADER,wrong])
    except ValueError:
        pass
    else:
        raise AssertionError("historical hash check failed")
    class FakeReplacement(Ledger):
        sheet_id = TAB_ID
        def __init__(self, outcome):
            self.state = {key:baseline}
            self.calls = 0
            self.outcome = outcome
        def read(self):
            return dict(self.state)
        def request(self, method, suffix, **kwargs):
            self.calls += 1
            q = kwargs["json"]["requests"][0]["updateCells"]
            assert q["start"] == {"sheetId":TAB_ID,"rowIndex":1,"columnIndex":7}
            assert q["rows"] == [cells(updated[7:])]
            if self.outcome != "missing":
                self.state[key] = updated
            if self.outcome != "normal":
                raise RuntimeError("simulated")
    for outcome in ("normal","unknown"):
        ledger = FakeReplacement(outcome)
        assert ledger.replace_ids_verified(baseline,updated).startswith("VERIFIED_IDS")
        assert ledger.calls == 1 and ledger.read()[key] == updated
        try:
            ledger.replace_ids_verified(baseline,updated)
        except ValueError:
            pass
        else:
            raise AssertionError("stale replacement accepted")
        assert ledger.calls == 1
    ledger = FakeReplacement("missing")
    try:
        ledger.replace_ids_verified(baseline,updated)
    except RuntimeError:
        pass
    else:
        raise AssertionError("unknown outcome accepted")
    assert ledger.calls == 1
    print("RI3_HORSE_ID_ENRICHMENT_SELF_TEST_OK")
    print("RI3_BACKFILL_SELF_TEST_OK")
    print("RI3_OPTIONAL_ID_CAPTURE_SELF_TEST_OK")
    print("RI3_SCHEDULED_ORCHESTRATION_SELF_TEST_OK")
    print("RI3_SCHEDULED_COVERAGE_SELF_TEST_OK")
    print("RI3_INDEPENDENT_LEDGER_SELF_TEST_OK")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["self-test","acceptance","scheduled","audit","backfill"])
    args = p.parse_args()
    if args.mode == "self-test":
        self_test()
    elif args.mode == "audit":
        read_only_audit()
    elif args.mode == "backfill":
        intent = os.environ["RI3_BACKFILL_INTENT"]
        if any(line.startswith("RI3-JRA-Horse-ID:") for line in intent.splitlines()):
            run_horse_ids(intent)
        else:
            run_backfill(intent)
    else:
        if args.mode == "scheduled":
            date.fromisoformat(os.environ["RI3_START_DATE"])
        approved_since = os.environ.get("RI3_AUTO_HISTORICAL_SINCE", "").strip()
        queue = reviewed_backfill_queue(Path(__file__).with_name("jra_reviewed_backfill_queue.txt").read_text(encoding="utf-8")) if args.mode == "scheduled" else None
        run(args.mode == "acceptance",
            historical_since=date.fromisoformat(approved_since)
            if args.mode == "scheduled" and approved_since else None,
            reviewed_queue=queue,
            reviewed_month_code=Path(__file__).with_name("jra_reviewed_month.txt").read_text(encoding="utf-8").strip() if args.mode == "scheduled" else None,
            rolling_month=args.mode == "scheduled")
