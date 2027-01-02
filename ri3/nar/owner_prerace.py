"""Prepare owner-attested prior-day NAR rows; no production writes."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from csv_intake import inspect_archive, validate_local_prerace_capture
from ledger_gate import inspect_row
from owner_archive import APPROVED_SHA, NAME, OBSERVED, SOURCE, RECEIPT, receipt_for, unique_object

APPROVAL = "RI3-20261221-NAR-PRERACE-OWNER-APPROVAL"
# A result-archive receipt alone never authorizes limited pre-race acceptance.
MANIFEST = Path(__file__).with_name("owner_prerace_receipts.json")

def validate_approvals(manifest):
    if (not isinstance(manifest, dict) or manifest.get("schema") != "ri3.nar.owner-prerace-receipts.v1"
            or not isinstance(manifest.get("approvals"), dict) or not manifest["approvals"]):
        raise ValueError("invalid pre-race approvals")
    identities, scopes, seen = {}, {}, set()
    for approval, entry in manifest["approvals"].items():
        if (not isinstance(approval, str) or not approval.strip()
                or not isinstance(entry, dict) or set(entry) not in ({"archive_sha256", "days"}, {"archive_sha256", "days", "same_day_keys"}, {"archive_sha256", "days", "future_keys"})):
            raise ValueError("invalid pre-race approval")
        sha = entry["archive_sha256"]
        receipt = receipt_for(sha)
        if sha in seen or not isinstance(entry["days"], dict) or not entry["days"]:
            raise ValueError("ambiguous or empty pre-race approval")
        keys = entry.get("same_day_keys")
        if "same_day_keys" in entry:
            observed_day = receipt["observed_at"][:10]
            if (not isinstance(keys,list) or not keys or not all(isinstance(k,str) and
                    re.fullmatch(r"NAR\|" + re.escape(observed_day) + r"\|[0-9]{2}\|(0[1-9]|1[0-2])",k) for k in keys)
                    or len(set(keys)) != len(keys)
                    or set(entry["days"]) != {observed_day}
                    or not receipt["filename"].startswith(observed_day.replace("-","")+"_")):
                raise ValueError("invalid explicit same-day scope")
        future = entry.get("future_keys")
        if "future_keys" in entry:
            if (not isinstance(future,list) or not future or not all(isinstance(k,str) and
                    re.fullmatch(r"NAR\|[0-9]{4}-[0-9]{2}-[0-9]{2}\|[0-9]{2}\|(0[1-9]|1[0-2])",k) for k in future)
                    or len(set(future)) != len(future)
                    or {k.split("|")[1] for k in future} != set(entry["days"])):
                raise ValueError("invalid explicit future scope")
        days = {}
        for day, counts in entry["days"].items():
            if (datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day
                    or (day <= receipt["observed_at"][:10] if keys is None else day != receipt["observed_at"][:10])
                    or not isinstance(counts, list) or len(counts) != 2
                    or any(type(n) is not int for n in counts)
                    or not 0 < counts[0] <= counts[1] <= 18 * counts[0]):
                raise ValueError("invalid approved day counts")
            if keys is not None and counts[0] != len(keys):
                raise ValueError("same-day key count mismatch")
            if future is not None and counts[0] != sum(k.split("|")[1] == day for k in future):
                raise ValueError("future key count mismatch")
            days[day] = tuple(counts)
        identities[approval] = (receipt["filename"], sha, receipt["observed_at"],
                                receipt["source_url"], receipt["receipt"])
        scopes[approval] = days
        seen.add(sha)
    return identities, scopes

_MANIFEST = json.loads(MANIFEST.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
APPROVAL_IDENTITIES, NAR_PRERACE_SCOPES = validate_approvals(_MANIFEST)
SAME_DAY_KEYS = {a:set(e["same_day_keys"]) for a,e in _MANIFEST["approvals"].items() if "same_day_keys" in e}
FUTURE_KEYS = {a:set(e["future_keys"]) for a,e in _MANIFEST["approvals"].items() if "future_keys" in e}

def receipt_identity(approval):
    if approval not in APPROVAL_IDENTITIES or approval not in NAR_PRERACE_SCOPES:
        raise ValueError("unknown receipt approval")
    return APPROVAL_IDENTITIES[approval]

def select_approval(sha):
    matches = [approval for approval, identity in APPROVAL_IDENTITIES.items() if identity[1] == sha]
    if len(matches) != 1:
        raise ValueError("no unique approved pre-race scope for archive")
    return matches[0]


def matches_scope(rows, approval):
    days = {}
    seen = set()
    for row in rows:
        if row[0] in seen or json.loads(row[7]).get("acceptance_approval") != approval:
            return False
        seen.add(row[0])
        races, heads = days.get(row[1], (0, 0))
        days[row[1]] = (races + 1, heads + int(row[4]))
    return (approval in NAR_PRERACE_SCOPES and days == NAR_PRERACE_SCOPES[approval]
            and (approval not in SAME_DAY_KEYS or seen == SAME_DAY_KEYS[approval])
            and (approval not in FUTURE_KEYS or seen == FUTURE_KEYS[approval]))


def check_prerace(row):
    key = inspect_row(row)
    data = json.loads(row[7])
    approval = data.get("acceptance_approval")
    name, sha, observed, source, receipt = receipt_identity(approval)
    same_day = approval in SAME_DAY_KEYS
    if (row[1] not in NAR_PRERACE_SCOPES[approval] or (same_day and key not in SAME_DAY_KEYS[approval])
            or (approval in FUTURE_KEYS and key not in FUTURE_KEYS[approval])):
        raise ValueError("unapproved receipt date")
    if (row[5] != source or row[6] != observed or
            data.get("owner_receipt") != receipt or
            data.get("research_eligible") is not False or
            data.get("provenance") != ("owner_attested_same_day_receipt" if same_day else "owner_attested_prior_day_receipt") or
            data.get("direct_provider_acquisition_proven") is not False or
            len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    record = data["capture"]
    p = record["payload"]
    if p["race_id"] != key or p["archive_filename"] != name:
        raise ValueError("capture identity")
    verdict = validate_local_prerace_capture(record, sha, datetime.fromisoformat(observed), allow_same_day=same_day)
    expected = [{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]
    if data["runners"] != expected or verdict["runners"] != int(row[4]):
        raise ValueError("capture roster mismatch")
    return key

def build_rows(name, raw, expected_sha, approval=None):
    approval = select_approval(expected_sha) if approval is None else approval
    approved_name, approved_sha, observed_text, source, receipt = receipt_identity(approval)
    if name != approved_name or expected_sha != approved_sha or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    observed = datetime.fromisoformat(observed_text)
    inspect_archive(name, raw, capture_sink=captures, observed_at=observed)
    rows = []
    same_day = approval in SAME_DAY_KEYS
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        if (key not in SAME_DAY_KEYS[approval] if same_day else day <= observed_text[:10]):
            continue
        if approval in FUTURE_KEYS and key not in FUTURE_KEYS[approval]:
            continue
        try:
            validate_local_prerace_capture(record, expected_sha, observed, allow_same_day=same_day)
        except ValueError:
            continue
        data = {"race_id":key, "owner_receipt":receipt,
                "direct_provider_acquisition_proven":False,
                "acceptance_approval":approval, "research_eligible":False,
                "provenance":"owner_attested_same_day_receipt" if same_day else "owner_attested_prior_day_receipt",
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
