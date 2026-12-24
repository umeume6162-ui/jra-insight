"""Owner-attested official archive intake. Preserve raw values; no direct-source claim."""
import hashlib
import json
from datetime import datetime
from csv_intake import inspect_archive, TRACKS, HEADERS
from ledger_gate import inspect_row

RECEIPT = "RI3-20261221-NAR-OWNER-PROVENANCE"
APPROVED_SHA = "ec3efd670b1db8da0b2a65eee5fc1cc0a13acc210d30f633a4188a3f10975871"
NAME = "202612_1797699657_race.zip"
OBSERVED = "2026-12-20T18:50:37+09:00"
SOURCE = "https://www.keiba.go.jp/KeibaWeb/MonthlyConveneInfo/MonthlyConveneInfoTop?k_year=2026&k_month=12"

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
    if (data.get("owner_receipt") != RECEIPT or data.get("archive_filename") != NAME
            or row[5] != SOURCE or row[6] != OBSERVED or row[1] >= OBSERVED[:10]
            or len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    if data.get("archive_sha256") != APPROVED_SHA:
        raise ValueError("archive hash missing")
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
    if name != NAME or expected_sha != APPROVED_SHA or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    inspect_archive(name,raw,capture_sink=captures,observed_at=datetime.fromisoformat(OBSERVED))
    rows, held = [], 0
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        if not p["roster_complete"] or not p["paybacks"] or day >= OBSERVED[:10]:
            held += 1
            continue
        data = {"race_id":key,"owner_receipt":RECEIPT,"archive_filename":name,
                "archive_sha256":expected_sha,"race":p["race"],"paybacks":p["paybacks"],
                "runners":[{"horse_number":int(h["馬番"]),"horse_name":h["馬名"].strip(),"csv":h} for h in p["runners"]],
                "provenance":"owner_attested_official_csv","direct_provider_acquisition_proven":False}
        if cancelled_race(data):
            data["race_disposition"] = "CANCELLED"
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        row = [key,day,track,str(int(number)),str(len(p["runners"])),SOURCE,OBSERVED,payload,hashlib.sha256(payload.encode()).hexdigest()]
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
    from drive_intake import download_archive
    from jra_intake import Ledger
    from result_store import read_with_backoff, save_batch, partition_archive_rows
    expected = os.environ["RI3_NAR_ARCHIVE_SHA256"]
    creds = service_account.Credentials.from_service_account_info(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),scopes=["https://www.googleapis.com/auth/drive.readonly"])
    with AuthorizedSession(creds) as session:
        name,raw = download_archive(session,os.environ["RI3_NAR_DRIVE_FILE_ID"],expected)
    rows,held = build_rows(name,raw,expected)
    client = Ledger()
    existing = read_with_backoff(client)
    pending, conflicts = partition_archive_rows(rows,existing[1:])
    # Limit request size; each batch is independently reread under the workflow lock.
    saved = 0
    for i in range(0,len(pending),100):
        saved += save_batch(client,pending[i:i+100],owner_archive_sha=expected)["saved"]
    print(json.dumps({"status":"NAR_OWNER_ARCHIVE_SAVED","saved":saved,"existing_keys":len(conflicts),"held":held}))

if __name__ == "__main__":
    main()
