"""Read-only reconciliation of already published JRA predictions; never promote new rows."""
import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

from check_sheets import validate_spec

HEADER = ["レースID", "開催日", "競馬場", "レース番号", "レース名", "距離", "馬場",
          "分析日時", "馬番", "馬名", "印", "展開仮説", "評価根拠", "不安材料",
          "買い目", "点数", "判断", "情報源URL", "検証状態"]
PID = re.compile(r"JRA-PRED-\d{8}-[A-Z]+\d{2}-\d{6}")
PUBLIC = "https://umeume6162-ui.github.io/keirin-insight/saved-predictions-v1.json"


def stamp(s):
    if not isinstance(s, str):
        raise ValueError("timestamp missing")
    t = datetime.fromisoformat(s.replace(" JST", "+09:00"))
    if t.utcoffset() != timedelta(hours=9):
        raise ValueError("timestamp not JST")
    return t


def audit(values, feed):
    if not values or values[0] != HEADER:
        raise ValueError("prediction ledger header mismatch")
    if feed.get("schema") != "ri-saved-predictions-v1" or not isinstance(feed.get("records"), list):
        raise ValueError("public schema mismatch")
    grouped = defaultdict(list)
    legacy = set()
    for i, raw in enumerate(values[1:], 2):
        if not any(raw):
            continue
        row = dict(zip(HEADER, raw))
        pid = str(row.get("判断", "")).split("／")[0]
        if not PID.fullmatch(pid):
            legacy.add((str(row.get("レースID", "")), str(row.get("分析日時", ""))))
            continue
        grouped[pid].append((i, row))
    seen = set()
    counts = Counter()
    marks = 0
    for record in feed["records"]:
        if record.get("sport") != "jra":
            continue
        pid = record.get("predictionId")
        if not isinstance(pid, str) or not PID.fullmatch(pid) or pid in seen:
            raise ValueError("invalid or duplicate published ID")
        seen.add(pid)
        try:
            rows = grouped[pid]
            if not rows:
                raise ValueError("missing original group")
            start = stamp(record["scheduledStart"])
            predicted = stamp(record["predictedAt"])
            if predicted >= start or start.date().isoformat() != record["day"]:
                raise ValueError("invalid published time")
            expected = []
            tickets = []
            for _, r in rows:
                if (r["レースID"], r["開催日"], r["競馬場"], int(r["レース番号"]), r["レース名"]) != (
                    record["raceId"], record["day"], record["venue"], record["race"], record["title"]):
                    raise ValueError("mixed race")
                if stamp(r["分析日時"]) != predicted:
                    raise ValueError("mixed prediction time")
                if record["sourceUrl"] not in str(r.get("情報源URL", "")).split(" | "):
                    raise ValueError("source mismatch")
                u = urlsplit(record["sourceUrl"])
                if u.scheme != "https" or u.netloc != "www.jra.go.jp":
                    raise ValueError("source not official")
                n = int(r["馬番"])
                if not 1 <= n <= 18 or not r["馬名"] or r["印"] not in ("◎","○","▲","☆","△","穴","注","×"):
                    raise ValueError("invalid mark")
                expected.append({"number": n, "name": r["馬名"], "mark": r["印"]})
                ticket = r.get("買い目", "") or ""
                points = r.get("点数", "") or ""
                if bool(ticket) != bool(points):
                    raise ValueError("incomplete ticket")
                if ticket:
                    tickets.append((ticket, points))
            if len({m["number"] for m in expected}) != len(expected) or expected != record["marks"]:
                raise ValueError("mark mismatch")
            pair = (record["ticketText"], record["pointsText"])
            if tickets != ([pair] if pair != ("", "") else []):
                raise ValueError("ticket mismatch")
            if record["sourceRows"] != f"{rows[0][0]}–{rows[-1][0]}" or rows[-1][0]-rows[0][0]+1 != len(rows):
                raise ValueError("source row mismatch")
            counts["matched"] += 1
            marks += len(expected)
        except (KeyError, TypeError, ValueError, IndexError):
            counts["hold_public_mismatch"] += 1
    return {"matched_versions": counts["matched"], "matched_marks": marks,
            "hold_public_mismatch": counts["hold_public_mismatch"],
            "hold_unpublished_ids": len(set(grouped)-seen),
            "hold_legacy_groups": len(legacy), "writes": 0,
            "publication_allowed": False,
            "scope": "existing public snapshot reconciliation only; no independent proof of pre-start persistence"}


def self_test():
    pid = "JRA-PRED-20261212-CHUKYO11-120647"
    url = "https://www.jra.go.jp/JRADB/example"
    row = ["2026-12-12-CHUKYO-11","2026-12-12","中京","11","例","2000","芝",
           "2026-12-12 12:06:47 JST","1","例馬","◎","","","","","",""+pid+"／暫定",url,"未照合"]
    r = {"sport":"jra","predictionId":pid,"raceId":row[0],"day":row[1],"venue":row[2],
         "race":11,"title":row[4],"scheduledStart":"2026-12-12T15:45:00+09:00",
         "predictedAt":"2026-12-12T12:06:47+09:00","sourceUrl":url,"sourceRows":"2–2",
         "marks":[{"number":1,"name":"例馬","mark":"◎"}],"ticketText":"","pointsText":""}
    def run(rows, records):
        return audit([HEADER,*rows], {"schema":"ri-saved-predictions-v1","records":records})
    assert run([row],[r])["matched_versions"] == 1
    assert run([row],[dict(r, marks=[])])["hold_public_mismatch"] == 1
    assert run([row],[dict(r, scheduledStart=r["predictedAt"])])["hold_public_mismatch"] == 1
    assert run([row],[dict(r, ticketText="test",pointsText="1点")])["hold_public_mismatch"] == 1
    assert run([row,row],[r])["hold_public_mismatch"] == 1
    assert run([row],[])["hold_unpublished_ids"] == 1
    old = row.copy(); old[16] = "暫定"
    assert run([old],[])["hold_legacy_groups"] == 1
    assert run([row],[dict(r,sourceUrl="https://example.com/")])["hold_public_mismatch"] == 1
    assert run([row],[dict(r,sourceRows="2–3")])["hold_public_mismatch"] == 1
    try:
        run([row],[r,r])
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate ID accepted")
    assert verify_blob(b"", "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    try:
        verify_blob(b"x", "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391")
    except ValueError:
        pass
    else:
        raise AssertionError("mismatched Pages blob accepted")
    print("SAVED_PREDICTION_SOURCE_AUDIT_SELF_TEST_PASS 12")


def verify_blob(body, expected):
    if not re.fullmatch(r'[0-9a-f]{40}', expected or ''):
        raise ValueError('expected Git blob SHA required')
    digest = hashlib.sha1(b'blob ' + str(len(body)).encode('ascii') + b'\x00' + body).hexdigest()
    if digest != expected:
        raise ValueError('Pages blob mismatch: ' + digest)
    return digest


def live(expected_blob):
    import requests
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session = AuthorizedSession(credentials)
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + os.environ["JRA_SHEET_ID"]
    def read(a1):
        response = session.get(base + "/values/" + quote(a1,safe=""),timeout=30)
        if response.status_code != 200:
            raise ValueError("Sheets HTTP " + str(response.status_code))
        return response.json().get("values",[])
    validate_spec(read("'現行仕様'!A1:B13"))
    response = requests.get(PUBLIC, timeout=30, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("Pages HTTP " + str(response.status_code))
    digest = verify_blob(response.content, expected_blob)
    report = audit(read("'レース予想'!A:S"), response.json())
    report["public_git_blob"] = digest
    print(json.dumps(report, ensure_ascii=False))
    if report["hold_public_mismatch"] or not report["matched_versions"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test",action="store_true")
    mode.add_argument("--live-readonly",action="store_true")
    parser.add_argument("--expected-blob")
    args = parser.parse_args()
    if args.live_readonly and not args.expected_blob:
        parser.error("--expected-blob required in live mode")
    self_test() if args.self_test else live(args.expected_blob)
