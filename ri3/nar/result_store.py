"""Private NAR results only. No provider requests and no production write CLI.

Audit and approved bulletin intake share the Actions single-writer lock.
"""
import hashlib
import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

from ledger_gate import HEADER, inspect_row
from csv_intake import TRACKS

TAB = "RI3_NAR_RESULTS"
TAB_ID = 73150004
# Full-row hashes reviewed against both the private CSV and official bulletin.
REVIEWED_ROWS = frozenset((
    "74d6399eda42928162bb2bf10fd1a4a6a203f185115626da8c57ac6b070217b1",
    "1261f32aa6929ff6032a3774577f1defe51f36eb8805e0be52ff061ca231b0d3",
    "db9719e260ad0cc777484c714d93e6ddf2a0ca4ecefbeb1be343916acb5fadb9",
    "4ca6e2d75b115c6307a6421ec805c34bd830a540c1c090698feb5ab2f1f4ee85",
    "f332327ecf9de8f30f77154e61ad0aadbd030fe2acc3e0e0efa0ffae4515fd8b",
    "0381451917638bfb9857aad1e2d54250f1578ac524e896b5c8aad4b05524cc4a",
    "bca9a2d6367c3009aec73ccb12f7549a1e4fb9acbc8e1536ffccc09f80addafa",
    "14582a6d634ab7d8d70b03a02c4d112cda5ebf26f029551473e326b1b26865ab",
    "c99497fe3905562ed504444d7699e28535287c395d9a651ced1d58577641d609",
    "288500f90773cfb1b78f63f3899d3718097a5d08f57825585405b7c88829415c",
    # Funabashi 2026-12-07: independent full roster comparison run 50045477732.
    "94f4891e2b8e68b44a5d560c7f1f7fb321a4b168161000d219aaa50b4071d218",
    "c4dbdf51edd93b1c50e3149bff6a1f392adb0b1e164506462681fb01ec1425a0",
    "df6092fdb85bb55276b3c52d8e88d36a3a4e00824e076e67c3a0ce0228e5573b",
    "6d526726d9ca2b77aaf1c006f1ecf28d8572cc10bc3a2cd39be15210d43528d2",
    "d53dcb0978f5134b1b8524c73ecef3c9b42e5df4eba7c53fea7edcbfa182b18b",
    "2f5bf037eadfe5b856fa0507a4ede88ba27c601f7ea4053e59183977eff5906a",
    "f07fd564d5e83e328d933bb0b2c1f576bf8870985c3f830fa76ea18d1132ea6b",
    "00b30a0bcc849eaf2194d8faeeede74f5dc150aadac86eb1653bd237abbb9fa1",
    "ed52be9dc6ddf58bea211918f4ce88cd59a7f4fb29f01d3c39731866dcb4aac4",
    "b7519f38279360408541cef77db28206c17d97be9957ef2f24d7e902c10e065c",
    "cfa9e64e5f9f3ebe3501ca121a6674afe56e19d14c3da1433dbe362456f76ade",
    "6e25f35d2565837eb1cbb201aefa9063f9ff40e130ab9c8d4e85ef03a4563b22",
    # Kasamatsu 2026-12-02 / Kanazawa 2026-12-11: independent private CSV
    # full-row hashes, paired with official bulletin receipt run 50054661791.
    "813d9f105bd2d888d200a1c7a7c83d01a1eac51010dc226eb1b8a0d15b6cc909",
    "72b248c3a36a75965103e0370471766caed30254a24869a0e1018ffb7a3943ee",
    "44a6f05a6a72f63772c52de41d89018a71dceb3b3fda661d5f905c7b029ffeb0",
    "211baf6e517edd3417e1d4baa4567118bf5a10801e46c0f28a2c5615f6f6f06c",
    "9367e0d72c6cac011da1cc09d2c3a98f41f7d33238a06fc186f8dd966474a7ed",
    "ca1c65ec31f79ce6d1daffeaffeb77b96acf6b84f4b359a878b44fcb827d850b",
    "37e58aa024c93f27759ca0df0200b13c37d39a283d44b093a6f08f878ee78a0c",
    "06f6d064e47f5bc4ac69ce7065d5985baa55794143e0986ab659f078e38e3f1f",
    "f0fde113c936fee0ec866d05a0057f3f841e25f530cc5c90249ebb8ce8e18cf4",
    "73c534297747cb769ec26f629c68558e97771ea2538d2afb00623f16b02d0328",
    "51dc506c0271de81f319e4b99fcfbb83fab292a1a46379c36a90b9c402a94a77",
    "1b637a8508f438e51ff4e8901882c8e243303ae3aee8014ee197198a3d1c91c1",
    "913a910501964e378d2ea3d91c05026ef62f1cfdc7b6145e584df9405ac0b3be",
    "3e854dd2bb75b6abf8e2d0b6bf0ed256b46924cd9fe959db1d01d0cf26639e32",
    "0bb692d36005c093574b3894c448d78f49f6e442621e49c3d2e18f61a32ce8c4",
    "c0cef7b244c3ea24e2ae59372d1b4d296730b930bf93f1e590f7f058f04b0e9d",
    "9d9e62e1c36db25e440339df28e376022f9e066e35aa47eca66f1c8604c53f2b",
))


def fingerprint(row):
    raw = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def reviewed_row(row):
    # A valid roster is not sufficient: the entire canonical nine-cell row
    # must have been independently reviewed against the private archive.
    return fingerprint(row) in REVIEWED_ROWS


def check_result(row):
    if not all(isinstance(v, str) for v in row) or len(row) != len(HEADER):
        raise ValueError("invalid cell type or width")
    key = inspect_row(row)
    if json.loads(row[7]).get("owner_receipt"):
        from owner_archive import check_owner_row
        return check_owner_row(row)
    if row[2] == "03" or len(row[7].encode("utf-16-le")) > 100000:
        raise ValueError("unsupported division or oversized payload")
    data = json.loads(row[7])
    proof = data.get("official_result", {})
    if (proof.get("kind") != "direct_verified_result" or proof.get("race_id") != key
            or proof.get("source_url") != row[5]
            or not re.fullmatch("[0-9a-f]{64}", proof.get("sha256", ""))
            or not re.fullmatch("[0-9a-f]{64}", data.get("archive_sha256", ""))):
        raise ValueError("official evidence required")
    from urllib.parse import urlsplit, parse_qs
    url = urlsplit(row[5])
    from bulletin import URL, PDF, ARCHIVE, OBSERVED, PROBE_URL, FUNABASHI_PDF, FUNABASHI_OBSERVED, NEXT_ACCEPT, NEXT_PROBE_URLS
    if row[5] == URL:
        if (proof["sha256"], data["archive_sha256"], row[6]) != (PDF, ARCHIVE, OBSERVED):
            raise ValueError("bulletin provenance mismatch")
    elif row[5] == PROBE_URL:
        if (row[1], row[2]) != ("2026-12-07","19") or (proof["sha256"], data["archive_sha256"], row[6]) != (FUNABASHI_PDF, ARCHIVE, FUNABASHI_OBSERVED):
            raise ValueError("Funabashi bulletin provenance mismatch")
    elif row[5] in NEXT_PROBE_URLS.values():
        venue = next(k for k,v in NEXT_PROBE_URLS.items() if v == row[5])
        _, date, code, pdf, observed = NEXT_ACCEPT[venue]
        if (row[1],row[2],proof["sha256"],data["archive_sha256"],row[6]) != (date,code,pdf,ARCHIVE,observed):
            raise ValueError("next bulletin provenance mismatch")
    elif (url.netloc != "www.keiba.go.jp" or url.path != "/KeibaWeb/TodayRaceInfo/RaceMarkTable"
            or url.fragment or parse_qs(url.query, keep_blank_values=True, strict_parsing=True) != {
                "k_raceDate":[row[1].replace("-", "/")], "k_babaCode":[row[2]],
                "k_raceNo":[str(int(row[3]))]}):
        raise ValueError("wrong official result URL")
    observed = datetime.fromisoformat(row[6])
    if observed.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat() < row[1]:
        raise ValueError("result predates race")
    ranks = []
    for runner in data["runners"]:
        csv = runner["csv"]
        if (TRACKS.get(csv["競馬場"]) != row[2] or csv["馬名"].strip() != runner["horse_name"] or
                int(csv["馬番"]) != runner["horse_number"] or
                csv["競走年月日"] != row[1].replace("-", "") or
                int(csv["レース番号"]) != int(row[3])):
            raise ValueError("inconsistent runner")
        ranks.append(int(csv["着順"]))
    if sorted(ranks) != list(range(1, len(ranks)+1)):
        raise ValueError("exceptional finish needs separate review")
    return key


def audit(rows):
    if not rows or tuple(rows[0]) != HEADER:
        raise ValueError("unexpected ledger header")
    keys = set()
    for row in rows[1:]:
        key = check_result(row)
        if not reviewed_row(row) and not json.loads(row[7]).get("owner_receipt"):
            raise ValueError("unreviewed existing row")
        if key in keys:
            raise ValueError("duplicate race")
        keys.add(key)
    return keys


def read(client):
    props = [x["properties"] for x in client.metadata()]
    targets = [(x["title"], x["sheetId"]) for x in props
               if x["title"] == TAB or x["sheetId"] == TAB_ID]
    if targets != [(TAB, TAB_ID)]:
        raise ValueError("wrong ledger")
    path = "/values/" + quote("'" + TAB + "'!A:I", safe="")
    rows = client.request("GET", path, params={"valueRenderOption":"FORMULA"}).get("values", [])
    audit(rows)
    return rows


def save(client, row):
    """One invocation per owner-controlled serialized operation. Never retry POST."""
    key = check_result(row)
    before = read(client)
    for old in before[1:]:
        if old[0] == key:
            if old != row:
                raise ValueError("conflicting race")
            return "IDENTICAL_REPLAY"
    if not reviewed_row(row):
        raise ValueError("no independently reviewed evidence")
    if read(client) != before:
        raise RuntimeError("ledger changed before append")
    cells = [{"userEnteredValue":{"stringValue":v}} for v in row]
    request = {"appendCells":{"sheetId":TAB_ID, "rows":[{"values":cells}],
                              "fields":"userEnteredValue"}}
    uncertain = False
    try:
        client.request("POST", ":batchUpdate", json={"requests":[request]})
    except Exception:
        uncertain = True
    try:
        after = read(client)
    except Exception as exc:
        raise RuntimeError("readback unavailable; reconcile before retry") from exc
    if after != before + [row]:
        raise RuntimeError("readback mismatch; reconcile before retry")
    return "VERIFIED_AFTER_UNKNOWN_RESPONSE" if uncertain else "VERIFIED_SAVED"


def partition_archive_rows(rows, existing):
    """Separate new keys from existing keys without replacing official history.
    Receipt classification only; does not grant formal acceptance.
    """
    existing_keys = {row[0] for row in existing}
    seen = set()
    pending, held = [], []
    for row in rows:
        key = inspect_row(row)
        if key in seen:
            raise ValueError("duplicate incoming race")
        seen.add(key)
        if key in existing_keys:
            held.append(row)
        else:
            pending.append(row)
    return pending, held


def read_with_backoff(client):
    """Retry only read operations on explicit quota rejection."""
    import time
    for delay in (0, 15, 30, 60, 120):
        if delay:
            time.sleep(delay)
        try:
            return read(client)
        except RuntimeError as exc:
            if "Sheets GET HTTP 429" not in str(exc):
                raise
    raise RuntimeError("Sheets GET HTTP 429 after bounded read retries")


def save_batch(client, rows, *, owner_archive_sha=None):
    """Atomic append of independently approved rows under the existing writer lock."""
    incoming = {}
    for row in rows:
        key = check_result(row)
        if not reviewed_row(row):
            data = json.loads(row[7])
            if not owner_archive_sha or not data.get("owner_receipt") or data.get("archive_sha256") != owner_archive_sha:
                raise ValueError("no independently reviewed evidence")
        if key in incoming:
            raise ValueError("duplicate incoming race")
        incoming[key] = row
    before = read_with_backoff(client)
    existing = {row[0]: row for row in before[1:]}
    pending = []
    for key, row in incoming.items():
        if key in existing:
            if existing[key] != row:
                raise ValueError("conflicting race")
        else:
            pending.append(row)
    if not pending:
        return {"saved":0, "replayed":len(incoming), "status":"IDENTICAL_REPLAY"}
    if read_with_backoff(client) != before:
        raise RuntimeError("ledger changed before append")
    request = {"appendCells":{"sheetId":TAB_ID,"fields":"userEnteredValue",
               "rows":[{"values":[{"userEnteredValue":{"stringValue":v}} for v in row]}
                       for row in pending]}}
    uncertain = False
    try:
        client.request("POST", ":batchUpdate", json={"requests":[request]})
    except Exception:
        uncertain = True
    try:
        after = read_with_backoff(client)
    except Exception as exc:
        raise RuntimeError("readback unavailable; reconcile before retry") from exc
    if after != before + pending:
        raise RuntimeError("readback mismatch; reconcile before retry")
    return {"saved":len(pending),"replayed":len(incoming)-len(pending),
            "status":"VERIFIED_AFTER_UNKNOWN_RESPONSE" if uncertain else "VERIFIED_SAVED"}


def live_audit():
    import os
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from jra_intake import Ledger

    class Reader(Ledger):
        def __init__(self):
            credentials = service_account.Credentials.from_service_account_info(
                json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
                scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
            self.session = AuthorizedSession(credentials)
            self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + os.environ["JRA_SHEET_ID"]

        def request(self, method, suffix="", **kwargs):
            if method != "GET":
                raise ValueError("audit is read only")
            return super().request(method, suffix, **kwargs)

    rows = read(Reader())
    print(json.dumps({"status":"NAR_RESULTS_READ_ONLY", "races":len(rows)-1,
                      "runner_rows":sum(int(r[4]) for r in rows[1:]), "writes":0}))


if __name__ == "__main__":
    if sys.argv[1:] != ["audit"]:
        raise SystemExit("usage: result_store.py audit")
    live_audit()
