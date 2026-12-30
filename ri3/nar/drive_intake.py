"""Private Drive archive transport for RI3. No provider requests or ledger writes."""
import hashlib
import re
import time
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

def explicit_receipt_digest(message, prefix, *, legacy_message=None):
    """Return an explicit SHA selector, or None only for a legacy request."""
    if message == legacy_message:
        return None
    lines = [line for line in message.splitlines() if line.startswith(prefix)]
    if not lines:
        return None
    if len(lines) != 1:
        raise ValueError("ambiguous archive selector")
    match = re.fullmatch(re.escape(prefix) + r" ([0-9a-f]{64})", lines[0])
    if not match:
        raise ValueError("invalid archive selector")
    return match[1]


def find_approved_archive(session, filename, expected_sha, *, direct_file_id=None, direct_sha=None,
                          empty_retry_delays=(), sleep=time.sleep):
    """Resolve one registered filename/digest among files already shared with the writer.

    No folder-wide scan, write, permission change, guessed file ID, or provider request.
    An ambiguous, incomplete, or mismatching search stops. Only a complete empty
    HTTP 200 result may use the already-configured private reference for this exact
    SHA; the existing downloader rechecks metadata and bytes under the same identity.
    """
    if not re.fullmatch(r"(\d{6}|\d{8})_\d{9,12}_race\.zip", filename):
        raise ValueError("invalid approved filename")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("invalid expected SHA")
    direct_valid = (direct_sha == expected_sha and isinstance(direct_file_id, str)
                    and re.fullmatch(r"[A-Za-z0-9_-]{10,200}", direct_file_id))
    # Only a complete, successful empty listing is eligible for a bounded retry.
    # A matching configured private reference takes precedence over waiting.
    for delay in (0, *empty_retry_delays):
        if delay:
            sleep(delay)
        with session.get("https://www.googleapis.com/drive/v3/files", params={
            "q": "trashed = false and name = '" + filename + "'",
            "corpora": "user", "pageSize": 100,
            "fields": "nextPageToken,incompleteSearch,files(id,name,size,sha256Checksum,mimeType,trashed)"},
                timeout=30, allow_redirects=False) as response:
            if response.status_code != 200:
                raise drive_failure(response, "APPROVED_LOOKUP")
            data = response.json()
        if data.get("nextPageToken") or data.get("incompleteSearch") or not isinstance(data.get("files"), list):
            raise ValueError("incomplete approved archive lookup")
        if data["files"] or direct_valid:
            break
    matches = [m for m in data["files"] if
               m.get("name") == filename and m.get("sha256Checksum") == expected_sha
               and m.get("trashed") is False and m.get("mimeType") == "application/zip"]
    if not data["files"]:
        if not direct_valid:
            raise ValueError("approved archive lookup empty; no matching private reference")
        file_id = direct_file_id
        mode = "EXACT_PRIVATE_REFERENCE"
    elif not matches:
        raise ValueError("approved archive lookup metadata mismatch")
    elif len(matches) != 1:
        raise ValueError("approved archive lookup ambiguous")
    else:
        file_id = matches[0].get("id")
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", file_id):
            raise ValueError("invalid matched Drive file ID")
        mode = "EXACT_LOOKUP"
    name, raw = download_archive(session, file_id, expected_sha)
    if name != filename:
        raise ValueError("approved filename changed")
    print("RI3_NAR_APPROVED_ARCHIVE_RESOLVED mode=" + mode)
    return name, raw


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
            assert url.startswith("https://www.googleapis.com/drive/v3/files")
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
    prefix = "RI3-NAR-OWNER-RECEIPT:"
    assert explicit_receipt_digest("save\n"+prefix+" "+digest, prefix) == digest
    assert explicit_receipt_digest("legacy", prefix) is None
    for bad in (prefix+" invalid", prefix+" "+digest+"\n"+prefix+" "+digest):
        try:
            explicit_receipt_digest(bad,prefix)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid selector accepted")
    listed = dict(meta,id="synthetic_id",mimeType="application/zip")
    good = Session(Response(200, {"files":[listed]}), Response(200, meta), Response(200, body=raw))
    assert find_approved_archive(good, meta["name"], digest) == (meta["name"],raw)
    assert good.calls == 3
    for payload in ({"files":[]}, {"files":[listed,listed]}, {"files":[listed],"nextPageToken":"more"},
                    {"files":[listed],"incompleteSearch":True}, {"files":[dict(listed,sha256Checksum="0"*64)]}):
        bad = Session(Response(200,payload))
        try:
            find_approved_archive(bad,meta["name"],digest)
        except ValueError:
            assert bad.calls == 1
        else:
            raise AssertionError("invalid lookup accepted")
    # Same name, different hash is not selected; byte integrity is still enforced.
    good = Session(Response(200,{"files":[dict(listed,sha256Checksum="0"*64),listed]}),
                   Response(200,meta),Response(200,body=raw))
    assert find_approved_archive(good,meta["name"],digest) == (meta["name"],raw)
    # Empty successful listing: direct reference must already select this exact SHA.
    good = Session(Response(200, {"files":[]}), Response(200, meta), Response(200, body=raw))
    assert find_approved_archive(good,meta["name"],digest,direct_file_id="synthetic_id",direct_sha=digest) == (meta["name"],raw)
    assert good.calls == 3
    for response, sha, file_id in (
        (Response(200, {"files":[]}), "0"*64, "synthetic_id"),
        (Response(200, {"files":[]}), digest, "../invalid"),
        (Response(200, {"files":[listed,listed]}), digest, "synthetic_id"),
        (Response(200, {"files":[dict(listed,sha256Checksum="0"*64)]}), digest, "synthetic_id"),
        (Response(200, {"files":[],"nextPageToken":"page"}), digest, "synthetic_id"),
        (Response(200, {"files":[],"incompleteSearch":True}), digest, "synthetic_id"),
        (Response(403, {"error":{"errors":[{"reason":"forbidden"}]}}), digest, "synthetic_id"),
        (Response(429, {}), digest, "synthetic_id"),
    ):
        bad = Session(response)
        try:
            find_approved_archive(bad,meta["name"],digest,direct_file_id=file_id,direct_sha=sha)
        except (ValueError, RuntimeError):
            assert bad.calls == 1
        else:
            raise AssertionError("unsafe fallback accepted")
    # Direct request is still denied when metadata or bytes fail the same access/integrity checks.
    for responses in (
        (Response(403, {}),),
        (Response(200, dict(meta,sha256Checksum="0"*64)),),
        (Response(200, dict(meta,name="202612_1797267647_race.zip")), Response(200, body=raw)),
        (Response(200, meta), Response(200, body=b"x"*len(raw))),
    ):
        bad = Session(Response(200, {"files":[]}), *responses)
        try:
            find_approved_archive(bad,meta["name"],digest,direct_file_id="synthetic_id",direct_sha=digest)
        except (ValueError, RuntimeError):
            pass
        else:
            raise AssertionError("invalid direct-reference archive accepted")
    # A just-shared archive can be temporarily absent from a complete successful listing.
    waits = []
    eventual = Session(Response(200, {"files":[]}), Response(200, {"files":[]}),
                       Response(200, {"files":[listed]}), Response(200, meta), Response(200, body=raw))
    assert find_approved_archive(eventual,meta["name"],digest,empty_retry_delays=(30,60,90),
                                 sleep=waits.append) == (meta["name"],raw)
    assert waits == [30,60] and eventual.calls == 5
    # Exhaustion and any incomplete, forbidden, mismatched or ambiguous result stop.
    for payload, status in (({"files":[]},200), ({"files":[],"incompleteSearch":True},200),
                            ({"files":[],"nextPageToken":"more"},200),
                            ({"files":[listed,listed]},200),
                            ({"files":[dict(listed,sha256Checksum="0"*64)]},200), ({},403)):
        waits = []
        bad = Session(Response(200, {"files":[]}), Response(status, payload))
        try:
            find_approved_archive(bad,meta["name"],digest,empty_retry_delays=(30,),sleep=waits.append)
        except (ValueError, RuntimeError):
            assert bad.calls == 2 and waits == [30]
        else:
            raise AssertionError("unsafe retry accepted")
    waits = []
    direct = Session(Response(200, {"files":[]}), Response(200, meta), Response(200, body=raw))
    assert find_approved_archive(direct,meta["name"],digest,direct_file_id="synthetic_id",
                                 direct_sha=digest,empty_retry_delays=(30,60,90),sleep=waits.append) == (meta["name"],raw)
    assert not waits and direct.calls == 3
    print("RI3_NAR_DRIVE_SELF_TEST_OK")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["self-test"]:
        self_test()
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit("unsupported mode")
