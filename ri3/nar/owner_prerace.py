"""Prepare owner-attested prior-day NAR rows; no production writes."""
import hashlib
import json
from datetime import datetime
from csv_intake import inspect_archive, validate_local_prerace_capture
from ledger_gate import inspect_row
from owner_archive import APPROVED_SHA, NAME, OBSERVED, SOURCE, RECEIPT

APPROVAL = "RI3-20261221-NAR-PRERACE-OWNER-APPROVAL"

def check_prerace(row):
    key = inspect_row(row)
    data = json.loads(row[7])
    if (row[5] != SOURCE or row[6] != OBSERVED or
            data.get("owner_receipt") != RECEIPT or
            data.get("acceptance_approval") != APPROVAL or
            data.get("research_eligible") is not False or
            data.get("provenance") != "owner_attested_prior_day_receipt" or
            data.get("direct_provider_acquisition_proven") is not False or
            len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    record = data["capture"]
    p = record["payload"]
    if p["race_id"] != key or p["archive_filename"] != NAME:
        raise ValueError("capture identity")
    verdict = validate_local_prerace_capture(record, APPROVED_SHA, datetime.fromisoformat(OBSERVED))
    expected = [{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]
    if data["runners"] != expected or verdict["runners"] != int(row[4]):
        raise ValueError("capture roster mismatch")
    return key

def build_rows(name, raw, expected_sha):
    if name != NAME or expected_sha != APPROVED_SHA or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    observed = datetime.fromisoformat(OBSERVED)
    inspect_archive(name, raw, capture_sink=captures, observed_at=observed)
    rows = []
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        if day <= OBSERVED[:10]:
            continue
        try:
            validate_local_prerace_capture(record, expected_sha, observed)
        except ValueError:
            continue
        data = {"race_id":key, "owner_receipt":RECEIPT,
                "direct_provider_acquisition_proven":False,
                "acceptance_approval":APPROVAL, "research_eligible":False,
                "provenance":"owner_attested_prior_day_receipt",
                "capture":record,
                "runners":[{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]}
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        row = [key,day,track,str(int(number)),str(len(data["runners"])),SOURCE,OBSERVED,payload,hashlib.sha256(payload.encode()).hexdigest()]
        check_prerace(row)
        rows.append(row)
    return rows

def summarize_archive(name, raw, expected_sha):
    """Counts only; never opens a ledger or authorizes formal acceptance."""
    rows = build_rows(name, raw, expected_sha)
    days = {}
    for row in rows:
        bucket = days.setdefault(row[1], {"races":0,"runners":0})
        bucket["races"] += 1
        bucket["runners"] += int(row[4])
    return {"status":"HOLD_LOCAL_RECEIPT_ONLY","races":len(rows),
            "runners":sum(int(r[4]) for r in rows),"days":days,"writes":0}

def main():
    import os
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from drive_intake import download_archive
    expected = os.environ["RI3_NAR_ARCHIVE_SHA256"]
    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(creds) as session:
        name, raw = download_archive(session, os.environ["RI3_NAR_DRIVE_FILE_ID"], expected)
    import sys
    if sys.argv[1:] == ["--limited-save"]:
        from jra_intake import Ledger
        from prerace_store import save_batch, read_with_backoff
        rows = build_rows(name, raw, expected)
        summary = summarize_archive(name, raw, expected)
        if summary["days"] != {"2026-12-21":{"races":60,"runners":628},"2026-12-22":{"races":36,"runners":398}}:
            raise ValueError("approved scope mismatch")
        client = Ledger()
        saved = 0
        for i in range(0,len(rows),20):
            saved += save_batch(client,rows[i:i+20])
        actual = {r[0]:r for r in read_with_backoff(client)[1:]}
        if any(actual.get(r[0]) != r for r in rows):
            raise RuntimeError("final readback mismatch")
        print(json.dumps({"status":"LIMITED_ACCEPTANCE_SAVED","saved":saved,"verified":len(rows),"runners":1026,"research_eligible":False}))
    elif not sys.argv[1:]:
        print(json.dumps(summarize_archive(name, raw, expected),sort_keys=True))
    else:
        raise ValueError("unknown mode")

if __name__ == "__main__":
    main()
