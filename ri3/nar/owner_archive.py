"""Owner-attested official archive intake. Preserve raw values; no direct-source claim."""
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import urlsplit, parse_qs
from csv_intake import inspect_archive, TRACKS, HEADERS
from ledger_gate import inspect_row

MANIFEST = Path(__file__).with_name("owner_archive_receipts.json")
# The original approval also anchors the existing pre-race receipt; do not rotate it.
APPROVED_SHA = "ec3efd670b1db8da0b2a65eee5fc1cc0a13acc210d30f633a4188a3f10975871"

def validate_receipts(manifest):
    if (not isinstance(manifest, dict) or manifest.get("schema") != "ri3.nar.owner-archive-receipts.v1"
            or not isinstance(manifest.get("receipts"), dict) or not manifest["receipts"]):
        raise ValueError("invalid owner archive receipt manifest")
    seen = set()
    for digest, receipt in manifest["receipts"].items():
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not isinstance(receipt, dict)
                or set(receipt) != {"receipt", "filename", "observed_at", "source_url"}
                or any(not isinstance(v, str) for v in receipt.values())
                or not receipt["receipt"].strip() or receipt["receipt"] in seen):
            raise ValueError("invalid owner archive receipt")
        name = re.fullmatch(r"(\d{6}|\d{8})_\d{9,12}_race\.zip", receipt["filename"])
        if not name:
            raise ValueError("invalid owner archive filename")
        period = name[1]
        datetime.strptime(period, "%Y%m%d" if len(period)==8 else "%Y%m")
        observed = datetime.fromisoformat(receipt["observed_at"])
        if observed.utcoffset() != timedelta(hours=9) or observed.isoformat() != receipt["observed_at"]:
            raise ValueError("owner archive receipt must use canonical JST")
        url = urlsplit(receipt["source_url"])
        query = parse_qs(url.query, strict_parsing=True)
        if url.scheme != "https" or url.netloc != "www.keiba.go.jp" or url.fragment:
            raise ValueError("invalid official archive source")
        if len(period) == 8:
            # The official daily download is a distinct, interactive source.
            # The receipt timestamp is local availability, not provider capture proof.
            if (url.path != "/KeibaWeb/TodayRaceInfo/TodayRaceInfoTop"
                    or query not in ({}, {"vm":["r"]})
                    or period > observed.strftime("%Y%m%d")):
                raise ValueError("invalid daily archive source or date")
        elif (url.path != "/KeibaWeb/MonthlyConveneInfo/MonthlyConveneInfoTop"
                or query != {"k_year":[period[:4]], "k_month":[str(int(period[4:6]))]}):
            raise ValueError("invalid official archive source")
        seen.add(receipt["receipt"])
    return manifest["receipts"]

def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate owner archive manifest key")
        out[key] = value
    return out

@lru_cache(maxsize=1)
def load_receipts():
    return validate_receipts(json.loads(MANIFEST.read_text(encoding="utf-8"), object_pairs_hook=unique_object))

def receipt_for(digest):
    if not isinstance(digest, str) or digest not in load_receipts():
        raise ValueError("unapproved archive")
    return load_receipts()[digest]

# Legacy constants are retained for owner_prerace's separately approved scope.
_legacy = receipt_for(APPROVED_SHA)
RECEIPT = _legacy["receipt"]
NAME = _legacy["filename"]
OBSERVED = _legacy["observed_at"]
SOURCE = _legacy["source_url"]

def cancelled_race(data):
    """Official whole-race cancellation, not a normal finish or a blank result."""
    runners = data["runners"]
    payouts = data["paybacks"]
    labels = [r["csv"]["着差"].strip() for r in runners]
    return (bool(labels) and "競走取止め" in labels
            and all(x in {"競走取止め", "出走取消"} for x in labels)
            and all(not r["csv"]["着順"].strip() for r in runners)
            and len(payouts) == 1
            and not payouts[0]["単勝組番"].strip()
            and payouts[0]["単勝払戻金（円）"].strip() == "100")

def check_owner_row(row):
    key = inspect_row(row)
    data = json.loads(row[7])
    receipt = receipt_for(data.get("archive_sha256"))
    if (data.get("owner_receipt") != receipt["receipt"] or data.get("archive_filename") != receipt["filename"]
            or row[5] != receipt["source_url"] or row[6] != receipt["observed_at"] or row[1] > receipt["observed_at"][:10]
            or len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    period = receipt["filename"].split("_", 1)[0]
    if len(period) == 8 and row[1].replace("-", "") != period:
        raise ValueError("daily archive row date mismatch")
    race = data["race"]
    def identity(csv):
        return (TRACKS.get(csv["競馬場"]) == row[2]
                and csv["競走年月日"] == row[1].replace("-","")
                and int(csv["レース番号"]) == int(row[3]))
    if set(race) != set(HEADERS["racelist"]) or not identity(race) or int(race["頭数"]) != int(row[4]):
        raise ValueError("race identity mismatch")
    cancelled = cancelled_race(data)
    if (data.get("race_disposition") == "CANCELLED") != cancelled:
        raise ValueError("race disposition mismatch")
    for runner in data["runners"]:
        csv = runner["csv"]
        # Official non-finish labels are valid result values even when rank is blank.
        finish_recorded = bool(csv["着順"].strip()) or csv["着差"].strip() in {
            "出走取消", "競走中止", "競走除外", "失格"} or cancelled
        if (set(csv) != set(HEADERS["horselist"]) or not identity(csv)
                or int(csv["馬番"]) != runner["horse_number"]
                or csv["馬名"].strip() != runner["horse_name"] or not finish_recorded):
            raise ValueError("runner identity or result missing")
    if not data["paybacks"] or any(set(p) != set(HEADERS["payback"]) or not identity(p)
            or p["レース名"].strip() != race["レース名"].strip() for p in data["paybacks"]):
        raise ValueError("payout identity missing")
    if not cancelled and not any(p["単勝組番"].strip() and p["単勝払戻金（円）"].strip() for p in data["paybacks"]):
        raise ValueError("payout result missing")
    return key

def build_rows(name, raw, expected_sha):
    receipt = receipt_for(expected_sha)
    observed = receipt["observed_at"]
    if name != receipt["filename"] or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    inspect_archive(name,raw,capture_sink=captures,observed_at=datetime.fromisoformat(observed))
    rows, held = [], 0
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        # Completed official results may be present in an approved same-day ZIP.
        # Future dates and unfinished races still cannot enter the result ledger.
        if not p["roster_complete"] or not p["paybacks"] or day > observed[:10]:
            held += 1
            continue
        data = {"race_id":key,"owner_receipt":receipt["receipt"],"archive_filename":name,
                "archive_sha256":expected_sha,"race":p["race"],"paybacks":p["paybacks"],
                "runners":[{"horse_number":int(h["馬番"]),"horse_name":h["馬名"].strip(),"csv":h} for h in p["runners"]],
                "provenance":"owner_attested_official_csv","direct_provider_acquisition_proven":False}
        if cancelled_race(data):
            data["race_disposition"] = "CANCELLED"
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        row = [key,day,track,str(int(number)),str(len(p["runners"])),receipt["source_url"],observed,payload,hashlib.sha256(payload.encode()).hexdigest()]
        try:
            check_owner_row(row)
        except (ValueError,KeyError,TypeError):
            held += 1
            continue
        rows.append(row)
    return rows, held

def main():
    import os
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from drive_intake import download_archive, explicit_receipt_digest, find_approved_archive
    from jra_intake import Ledger
    from result_store import read_with_backoff, save_batch, partition_archive_rows
    selected = explicit_receipt_digest(os.environ.get("RI3_NAR_REQUEST_MESSAGE", ""), "RI3-NAR-OWNER-RECEIPT:")
    expected = selected or os.environ["RI3_NAR_ARCHIVE_SHA256"]
    receipt = receipt_for(expected)  # Reject unapproved input before Drive or ledger access.
    creds = service_account.Credentials.from_service_account_info(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(creds) as session:
        if selected:
            name,raw = find_approved_archive(session,receipt["filename"],expected,
                                             direct_file_id=os.environ.get("RI3_NAR_DRIVE_FILE_ID"),
                                             direct_sha=os.environ.get("RI3_NAR_ARCHIVE_SHA256"),
                                             empty_retry_delays=(30,60,90))
        else:
            name,raw = download_archive(session,os.environ["RI3_NAR_DRIVE_FILE_ID"],expected)
    rows,held = build_rows(name,raw,expected)
    client = Ledger()
    existing = read_with_backoff(client)
    pending, conflicts = partition_archive_rows(rows,existing[1:])
    # Limit request size; each batch is independently reread under the workflow lock.
    saved = 0
    for i in range(0,len(pending),100):
        receipt = save_batch(client,pending[i:i+100],owner_archive_sha=expected)
        saved += receipt["saved"]
        if receipt["saved"]:
            print(json.dumps({"receipt":receipt["status"],"saved":receipt["saved"]}),flush=True)
    print(json.dumps({"status":"NAR_OWNER_ARCHIVE_SAVED","saved":saved,"existing_keys":len(conflicts),"held":held}))

if __name__ == "__main__":
    main()
