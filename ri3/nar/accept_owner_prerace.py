"""One approved archive only; run under the existing single-writer lock."""
import json
import os
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession
from drive_intake import download_archive
from owner_prerace import build_rows, APPROVAL, matches_scope, receipt_identity
from prerace_store import read_with_backoff, save_batch
from jra_intake import Ledger

def main():
    approval = os.environ.get("RI3_PRERACE_APPROVAL")
    if approval != APPROVAL:
        raise ValueError("explicit approval required")
    expected = os.environ["RI3_NAR_ARCHIVE_SHA256"]
    approved_name, approved_sha, _, _, _ = receipt_identity(approval)
    if expected != approved_sha:
        raise ValueError("unapproved archive checksum")
    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(creds) as session:
        name, raw = download_archive(session, os.environ["RI3_NAR_DRIVE_FILE_ID"], expected)
    if name != approved_name:
        raise ValueError("unapproved archive name")
    rows = build_rows(name, raw, expected, approval=approval)
    if not matches_scope(rows, approval):
        raise ValueError("approved scope mismatch")
    client = Ledger()
    existing = {r[0]:r for r in read_with_backoff(client)[1:]}
    if any(r[0] in existing and existing[r[0]] != r for r in rows):
        raise ValueError("conflicting existing race")
    saved = 0
    for i in range(0,len(rows),20):
        saved += save_batch(client,rows[i:i+20])
    after = {r[0]:r for r in read_with_backoff(client)[1:]}
    if any(after.get(r[0]) != r for r in rows):
        raise RuntimeError("final readback mismatch")
    print(json.dumps({"status":"NAR_PRERACE_LIMITED_ACCEPTED","saved":saved,
                      "verified":len(rows),"runners":sum(int(r[4]) for r in rows),"research_eligible":False}))

if __name__ == "__main__":
    main()
