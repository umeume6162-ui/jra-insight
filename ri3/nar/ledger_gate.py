"""Offline NAR ledger row integrity gate. No network or production writes.
Integrity is not official provenance or finality. All candidates remain HOLD.
"""
import hashlib
import json
import re
from datetime import date, datetime

HEADER = ("race_id","race_date","track_code","race_number","runner_count",
          "source_url","observed_at","payload_json","sha256")

def inspect_row(row):
    if len(row) != len(HEADER):
        raise ValueError("ledger width")
    key, day, track, number, count, url, observed, payload, digest = map(str,row)
    date.fromisoformat(day)
    if not re.fullmatch(r"[0-9]{2}",track) or not number.isdecimal() or not 1 <= int(number) <= 12:
        raise ValueError("race identity")
    if key != f"NAR|{day}|{track}|{int(number):02d}":
        raise ValueError("race key mismatch")
    if not count.isdecimal() or not 1 <= int(count) <= 18:
        raise ValueError("runner count")
    if datetime.fromisoformat(observed).utcoffset() is None:
        raise ValueError("missing timezone")
    if not url.startswith("https://www.keiba.go.jp/"):
        raise ValueError("source URL")
    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != digest:
        raise ValueError("payload hash mismatch")
    if not isinstance(json.loads(payload),dict):
        raise ValueError("payload type")
    return key

def classify(candidate, existing):
    key = inspect_row(candidate)
    seen = {}
    for row in existing:
        k = inspect_row(row)
        if k in seen:
            raise ValueError("duplicate existing key")
        seen[k] = tuple(map(str,row))
    if key in seen:
        return "IDENTICAL_REPLAY" if seen[key] == tuple(map(str,candidate)) else "HOLD_CONFLICT"
    return "HOLD_UNVERIFIED_FINALITY"

def self_test():
    payload = '{"synthetic":true}'
    row = ["NAR|2026-12-16|20|01","2026-12-16","20","1","2",
           "https://www.keiba.go.jp/example","2026-12-16T20:00:00+09:00",
           payload,hashlib.sha256(payload.encode()).hexdigest()]
    assert classify(row,[]) == "HOLD_UNVERIFIED_FINALITY"
    assert classify(row,[row]) == "IDENTICAL_REPLAY"
    changed = row.copy()
    changed[6] = "2026-12-16T21:00:00+09:00"
    assert classify(changed,[row]) == "HOLD_CONFLICT"
    for bad, existing in [(row[:-1],[]),(row,[row,row]),(row[:-1]+["bad"],[])]:
        try:
            classify(bad,existing)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid row accepted")
    print("RI3_NAR_OFFLINE_GATE_OK")

if __name__ == "__main__":
    self_test()
