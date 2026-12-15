"""Independent JRA intake: one complete race per atomic Sheets row.

Uses only the established official-source parser, not legacy ledgers,
specification gates, GAS or V2 writer. Never publishes race contents.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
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

def digest(payload):
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def row_for(key, url, race, runners, observed):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[A-Z]+-\d{2}", key):
        raise ValueError("invalid race ID")
    day, track, number = key.rsplit("-", 2)
    if race.get("レースID") != key or race.get("開催日") != day or int(race.get("R", 0)) != int(number):
        raise ValueError("race identity mismatch")
    if not 1 <= int(number) <= 12 or not 1 <= len(runners) <= 18:
        raise ValueError("invalid race or runner count")
    ids = [r.get("馬ID", "") for r in runners]
    nums = [int(r["馬番"]) for r in runners]
    if (any(not re.fullmatch(r"\d{10}", x) for x in ids) or
            len(set(ids)) != len(ids) or sorted(nums) != list(range(1, len(runners)+1)) or
            any(r.get("レースID") != key or not r.get("馬名") or
                not r.get("着順") for r in runners) or
            not any(r.get("着順") == "1" for r in runners)):
        raise ValueError("incomplete or duplicate runner identities")
    if race.get("出典URL") != url or any(r.get("出典URL") != url for r in runners):
        raise ValueError("source mismatch")
    stamp = datetime.fromisoformat(observed)
    if stamp.utcoffset() is None or date.fromisoformat(day) > stamp.astimezone(TZ).date():
        raise ValueError("invalid observation time")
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
        before = self.read()
        if row[0] in before:
            return "ALREADY_PRESENT"
        expected = dict(before)
        expected[row[0]] = row
        try:
            self.request("POST", ":batchUpdate", json={"requests":[{"appendCells":{
                "sheetId":self.sheet_id,"rows":[cells(row)],"fields":"userEnteredValue"}}]})
        except Exception:
            # One reconciliation only; never append again in the same attempt.
            if self.read() != expected:
                raise RuntimeError("WRITE_OUTCOME_UNCONFIRMED") from None
            return "VERIFIED_AFTER_UNKNOWN_RESPONSE"
        if self.read() != expected:
            raise RuntimeError("POST_WRITE_VERIFICATION_FAILED")
        return "VERIFIED_SAVED"

def run(acceptance):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from jra_result import iter_published_result_days, retrieve_result, parse_result, SourceRetrievalError
    start_date = None if acceptance else date.fromisoformat(os.environ["RI3_START_DATE"])
    if start_date is not None and now().date() < start_date:
        print(canonical({"status":"BEFORE_CUTOVER","writes":0}))
        return
    ledger = Ledger()
    present = ledger.ensure()
    if acceptance and ACCEPTANCE_KEY in present:
        print(canonical({"race_id":ACCEPTANCE_KEY,"receipt":"ALREADY_PRESENT_VERIFIED","writes":0}))
        return
    day = ACCEPTANCE_DAY if acceptance else now().date()
    started = time.monotonic()
    limit = 1 if acceptance else 12
    cutoff_reached = False
    def allowed(_stage=None):
        nonlocal cutoff_reached
        if time.monotonic() - started >= 240:
            cutoff_reached = True
        return not cutoff_reached
    dates = iter_published_result_days(day, check_previous_day=not acceptance,
                                      max_lookback_days=1 if acceptance else 7,
                                      max_dates=1 if acceptance else 2,
                                      continue_listing=allowed)
    examined = saved = listed = pending = held = 0
    for results in dates:
        listed += len(results)
        for key, url in sorted(results.items()):
            if acceptance and key != ACCEPTANCE_KEY:
                continue
            if not acceptance and date.fromisoformat(key[:10]) < start_date:
                continue
            if key in present:
                continue
            pending += 1
            if examined >= limit or not allowed():
                continue
            examined += 1
            try:
                race, runners = parse_result(retrieve_result(url), url, key, now().date().isoformat())
                row = row_for(key, url, race, runners, now().isoformat())
            except SourceRetrievalError:
                print("RI3_SOURCE_STOP: official access unavailable or disallowed; no bypass", flush=True)
                raise SystemExit(1) from None
            except (ValueError, KeyError, TypeError):
                held += 1
                print(canonical({"race_id":key,"status":"HELD_VALIDATION"}), flush=True)
                continue
            if not allowed():
                break
            receipt = ledger.save(row)
            print(canonical({"race_id":key,"runner_count":len(runners),"receipt":receipt}), flush=True)
            if receipt.startswith("VERIFIED"):
                saved += 1
            if acceptance:
                break
        if not allowed() or (acceptance and saved):
            break
    print(canonical({"status":"RI3_RUN_SUMMARY","listed":listed,"examined":examined,
                     "pending_seen":pending,"deferred_seen":max(0,pending-examined),"held":held,"saved":saved,"mode":"acceptance" if acceptance else "scheduled"}))
    if acceptance and saved != 1:
        raise SystemExit("Acceptance requires one newly verified race")
    if cutoff_reached or held:
        raise SystemExit("Incomplete run: deadline or held validation; inspect receipt")
    if not acceptance and pending > examined:
        print("::warning::RI3 capacity reached; deferred listed races require subsequent scheduled run")
    if not acceptance and pending == 0:
        print("RI3_NO_NEW_ELIGIBLE_KEY: no new key in inspected dates; not a proof of entire-day completion")

def self_test():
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
    class Fake:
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
    print("RI3_INDEPENDENT_LEDGER_SELF_TEST_OK")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["self-test","acceptance","scheduled"])
    args = p.parse_args()
    if args.mode == "self-test":
        self_test()
    else:
        if args.mode == "scheduled":
            date.fromisoformat(os.environ["RI3_START_DATE"])
        run(args.mode == "acceptance")
