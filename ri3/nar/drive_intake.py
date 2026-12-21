"""Private Drive archive transport for RI3. No provider requests or ledger writes."""
import hashlib
import re
from pathlib import Path

from csv_intake import MAX_ZIP

def drive_failure(response, phase):
    # Only fixed reason labels, never raw API messages or credentials.
    allowed = {"SERVICE_DISABLED", "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
               "accessNotConfigured", "insufficientPermissions",
               "forbidden", "notFound", "rateLimitExceeded",
               "userRateLimitExceeded", "dailyLimitExceeded"}
    reason = "UNCLASSIFIED"
    try:
        error = response.json().get("error", {})
        candidates = [x.get("reason") for x in error.get("details", [])
                      if isinstance(x, dict)]
        candidates += [x.get("reason") for x in error.get("errors", [])
                       if isinstance(x, dict)]
        reason = next((x for x in candidates if isinstance(x, str) and x in allowed), reason)
    except (ValueError, TypeError, AttributeError):
        pass
    return RuntimeError(f"RI3_DRIVE_STOP phase={phase} http={response.status_code} reason={reason}")

def download_archive(session, file_id, expected_sha):
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", file_id):
        raise ValueError("invalid Drive file ID")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("invalid expected SHA")
    url = "https://www.googleapis.com/drive/v3/files/" + file_id
    with session.get(url, params={"fields":"name,size,sha256Checksum,trashed"}, timeout=30, allow_redirects=False) as response:
        if response.status_code != 200:
            raise drive_failure(response, "METADATA")
        meta = response.json()
    name = meta["name"]
    size = int(meta["size"])
    if (meta.get("trashed") is not False or not 0 < size <= MAX_ZIP
            or meta.get("sha256Checksum") != expected_sha
            or not re.fullmatch(r"(\d{6}|\d{8})_\d{9,12}_race\.zip", name)):
        raise ValueError("Drive archive metadata mismatch")
    raw = bytearray()
    with session.get(url, params={"alt":"media"}, timeout=30, stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise drive_failure(response, "MEDIA")
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            if len(raw) > size:
                raise ValueError("Drive archive size mismatch")
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("Drive archive integrity mismatch")
    return name, bytes(raw)

def main():
    import os
    import json
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(credentials) as session:
        name, raw = download_archive(session, os.environ["RI3_NAR_DRIVE_FILE_ID"],
                                     os.environ["RI3_NAR_ARCHIVE_SHA256"])
    # Transport acceptance only; never emit private archive contents.
    print(json.dumps({"status":"NAR_PRIVATE_ARCHIVE_RECEIVED","bytes":len(raw),
                      "archive_sha256":hashlib.sha256(raw).hexdigest(),"writes":0}))

if __name__ == "__main__":
    main()
