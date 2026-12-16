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
    data = json.loads(payload)
    if not isinstance(data,dict) or data.get("race_id") != key:
        raise ValueError("payload race identity")
    runners = data.get("runners")
    if not isinstance(runners,list) or len(runners) != int(count):
        raise ValueError("payload runner count")
    numbers = set()
    for runner in runners:
        if not isinstance(runner,dict):
            raise ValueError("runner type")
        n = runner.get("horse_number")
        name = runner.get("horse_name")
        if type(n) is not int or not 1 <= n <= 18 or n in numbers:
            raise ValueError("runner number")
        if not isinstance(name,str) or not name.strip():
            raise ValueError("runner name")
        numbers.add(n)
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
    payload = json.dumps({"race_id":"NAR|2026-12-16|20|01","runners":[{"horse_number":1,"horse_name":"TEST A"},{"horse_number":2,"horse_name":"TEST B"}]})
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
    for change in ({"runners":[]},{"race_id":"wrong"},{"runners":[{"horse_number":1,"horse_name":"A"},{"horse_number":1,"horse_name":"B"}]}):
        data = json.loads(payload)
        data.update(change)
        bad = row.copy()
        bad[7] = json.dumps(data)
        bad[8] = hashlib.sha256(bad[7].encode()).hexdigest()
        try:
            inspect_row(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid payload accepted")
    print("RI3_NAR_OFFLINE_GATE_OK")

if __name__ == "__main__":
    self_test()
