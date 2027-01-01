"""Explicitly registered archive only; run under the existing single-writer lock."""
import json
import os
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession
from drive_intake import download_archive, explicit_receipt_digest, find_approved_archive
from owner_prerace import build_rows, select_approval, receipt_identity, matches_scope
from prerace_store import read_with_backoff, save_batch
from jra_intake import Ledger

def main():
    selector = "Accept registered NAR prior-day archive"
    selected = explicit_receipt_digest(os.environ.get("RI3_NAR_REQUEST_MESSAGE", ""), selector, legacy_message=selector)
    expected = selected or os.environ["RI3_NAR_ARCHIVE_SHA256"]
    approval = select_approval(expected)
    explicit = os.environ.get("RI3_PRERACE_APPROVAL")
    if explicit and explicit != approval:
        raise ValueError("explicit approval mismatch")
    approved_name, *_ = receipt_identity(approval)
    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(creds) as session:
        if selected:
            name, raw = find_approved_archive(session, approved_name, expected,
                                              direct_file_id=os.environ.get("RI3_NAR_DRIVE_FILE_ID"),
                                              direct_sha=os.environ.get("RI3_NAR_ARCHIVE_SHA256"),
                                              empty_retry_delays=(30,60,90))
        else:
            name, raw = download_archive(session, os.environ["RI3_NAR_DRIVE_FILE_ID"], expected)
    rows = build_rows(name, raw, expected, approval)
    if not matches_scope(rows, approval):
        raise ValueError("approved scope mismatch")
    client = Ledger()
    existing = {r[0]:r for r in read_with_backoff(client)[1:]}
    if any(r[0] in existing and existing[r[0]] != r for r in rows):
        raise ValueError("conflicting existing race")
    saved = 0
    for i in range(0,len(rows),20):
        increment = save_batch(client,rows[i:i+20])
        saved += increment
        if increment:
            print(json.dumps({"receipt":"VERIFIED_SAVED","saved":increment}),flush=True)
    after = {r[0]:r for r in read_with_backoff(client)[1:]}
    if any(after.get(r[0]) != r for r in rows):
        raise RuntimeError("final readback mismatch")
    print(json.dumps({"status":"NAR_PRERACE_LIMITED_ACCEPTED","saved":saved,
                      "verified":len(rows),"runners":sum(int(r[4]) for r in rows),"research_eligible":False}))

if __name__ == "__main__":
    main()
