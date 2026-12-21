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

def self_test():
    raw = b"synthetic archive"
    digest = hashlib.sha256(raw).hexdigest()
    meta = {"name":"202612_1797267646_race.zip","size":str(len(raw)),
            "sha256Checksum":digest,"trashed":False}
    class Response:
        def __init__(self, status, data=None, body=b""):
            self.status_code, self.data, self.body = status, data, body
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def json(self):
            return self.data
        def iter_content(self, size):
            yield self.body
    class Session:
        def __init__(self, *responses):
            self.responses = iter(responses)
            self.calls = 0
        def get(self, url, **kwargs):
            assert url.startswith("https://www.googleapis.com/drive/v3/files/")
            assert kwargs["allow_redirects"] is False
            self.calls += 1
            return next(self.responses)
    def rejected(session, expected, file_id="synthetic_id", sha=digest):
        try:
            download_archive(session, file_id, sha)
        except (ValueError, RuntimeError) as exc:
            assert expected in str(exc)
        else:
            raise AssertionError("invalid archive accepted")
    good = Session(Response(200, meta), Response(200, body=raw))
    assert download_archive(good, "synthetic_id", digest) == (meta["name"], raw)
    assert good.calls == 2
    invalid = Session()
    rejected(invalid, "invalid Drive file ID", file_id="../bad")
    rejected(invalid, "invalid expected SHA", sha="bad")
    assert invalid.calls == 0
    for change in ({"trashed":True},{"size":"0"},{"size":str(MAX_ZIP+1)},
                   {"sha256Checksum":"0"*64},{"name":"unexpected.zip"}):
        bad = Session(Response(200, {**meta, **change}))
        rejected(bad, "metadata mismatch")
        assert bad.calls == 1
    for body, reason in ((raw+b"x","size mismatch"),(raw[:-1],"integrity mismatch"),
                         (b"x"*len(raw),"integrity mismatch")):
        rejected(Session(Response(200, meta), Response(200, body=body)), reason)
    rejected(Session(Response(403, {"error":{"errors":[{"reason":"forbidden"}]}})),
             "phase=METADATA http=403 reason=forbidden")
    rejected(Session(Response(200, meta), Response(302, {})),
             "phase=MEDIA http=302")
    print("RI3_NAR_DRIVE_SELF_TEST_OK")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["self-test"]:
        self_test()
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit("unsupported mode")
