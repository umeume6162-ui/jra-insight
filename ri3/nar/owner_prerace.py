"""Prepare owner-attested prior-day NAR rows; no production writes."""
import hashlib
import json
from datetime import datetime
from csv_intake import inspect_archive, validate_local_prerace_capture
from ledger_gate import inspect_row
from owner_archive import APPROVED_SHA, NAME, OBSERVED, SOURCE, RECEIPT

APPROVAL = "RI3-20261221-NAR-PRERACE-OWNER-APPROVAL"
# Only explicitly approved scopes belong here. No implicit approval from input.
NAR_PRERACE_SCOPES = {APPROVAL: {"2026-12-21": (60, 628), "2026-12-22": (36, 398)}}

def receipt_identity(approval):
    # The existing approval remains the only production identity.
    identities = {APPROVAL: (NAME, APPROVED_SHA, OBSERVED, SOURCE, RECEIPT)}
    if approval not in identities or approval not in NAR_PRERACE_SCOPES:
        raise ValueError("unknown receipt approval")
    return identities[approval]


def matches_scope(rows, approval):
    days = {}
    seen = set()
    for row in rows:
        if row[0] in seen or json.loads(row[7]).get("acceptance_approval") != approval:
            return False
        seen.add(row[0])
        races, heads = days.get(row[1], (0, 0))
        days[row[1]] = (races + 1, heads + int(row[4]))
    return approval in NAR_PRERACE_SCOPES and days == NAR_PRERACE_SCOPES[approval]


def check_prerace(row):
    key = inspect_row(row)
    data = json.loads(row[7])
    approval = data.get("acceptance_approval")
    name, sha, observed, source, receipt = receipt_identity(approval)
    if (row[5] != source or row[6] != observed or
            data.get("owner_receipt") != receipt or
            data.get("research_eligible") is not False or
            data.get("provenance") != "owner_attested_prior_day_receipt" or
            data.get("direct_provider_acquisition_proven") is not False or
            len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    record = data["capture"]
    p = record["payload"]
    if p["race_id"] != key or p["archive_filename"] != name:
        raise ValueError("capture identity")
    verdict = validate_local_prerace_capture(record, sha, datetime.fromisoformat(observed))
    expected = [{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]
    if data["runners"] != expected or verdict["runners"] != int(row[4]):
        raise ValueError("capture roster mismatch")
    return key

def build_rows(name, raw, expected_sha, approval=APPROVAL):
    approved_name, approved_sha, observed_text, source, receipt = receipt_identity(approval)
    if name != approved_name or expected_sha != approved_sha or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    observed = datetime.fromisoformat(observed_text)
    inspect_archive(name, raw, capture_sink=captures, observed_at=observed)
    rows = []
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        if day <= observed_text[:10]:
            continue
        try:
            validate_local_prerace_capture(record, expected_sha, observed)
        except ValueError:
            continue
        data = {"race_id":key, "owner_receipt":receipt,
                "direct_provider_acquisition_proven":False,
                "acceptance_approval":approval, "research_eligible":False,
                "provenance":"owner_attested_prior_day_receipt",
                "capture":record,
                "runners":[{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]}
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        row = [key,day,track,str(int(number)),str(len(data["runners"])),source,observed_text,payload,hashlib.sha256(payload.encode()).hexdigest()]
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
    if not sys.argv[1:]:
        print(json.dumps(summarize_archive(name, raw, expected),sort_keys=True))
    else:
        raise ValueError("unknown mode")

if __name__ == "__main__":
    main()
