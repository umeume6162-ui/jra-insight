"""Prepare owner-attested prior-day NAR rows; no production writes."""
import hashlib
import json
from datetime import datetime
from csv_intake import inspect_archive, validate_local_prerace_capture
from ledger_gate import inspect_row
from owner_archive import APPROVED_SHA, NAME, OBSERVED, SOURCE, RECEIPT

def check_prerace(row):
    key = inspect_row(row)
    data = json.loads(row[7])
    if (row[5] != SOURCE or row[6] != OBSERVED or
            data.get("owner_receipt") != RECEIPT or
            data.get("direct_provider_acquisition_proven") is not False or
            len(row[7].encode("utf-16-le")) > 100000):
        raise ValueError("owner receipt mismatch")
    record = data["capture"]
    p = record["payload"]
    if p["race_id"] != key or p["archive_filename"] != NAME:
        raise ValueError("capture identity")
    verdict = validate_local_prerace_capture(record, APPROVED_SHA, datetime.fromisoformat(OBSERVED))
    expected = [{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]
    if data["runners"] != expected or verdict["runners"] != int(row[4]):
        raise ValueError("capture roster mismatch")
    return key

def build_rows(name, raw, expected_sha):
    if name != NAME or expected_sha != APPROVED_SHA or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved archive")
    captures = []
    observed = datetime.fromisoformat(OBSERVED)
    inspect_archive(name, raw, capture_sink=captures, observed_at=observed)
    rows = []
    for record in captures:
        p = record["payload"]
        key = p["race_id"]
        _, day, track, number = key.split("|")
        if day <= OBSERVED[:10]:
            continue
        try:
            validate_local_prerace_capture(record, expected_sha, observed)
        except ValueError:
            continue
        data = {"race_id":key, "owner_receipt":RECEIPT,
                "direct_provider_acquisition_proven":False,
                "capture":record,
                "runners":[{"horse_number":int(h["馬番"]), "horse_name":h["馬名"].strip()} for h in p["runners"]]}
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        row = [key,day,track,str(int(number)),str(len(data["runners"])),SOURCE,OBSERVED,payload,hashlib.sha256(payload.encode()).hexdigest()]
        check_prerace(row)
        rows.append(row)
    return rows
