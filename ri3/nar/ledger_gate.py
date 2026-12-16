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

def compare_result_evidence(candidate, evidence, raw_evidence):
    """Compare independently supplied normalized evidence; never authorize a write.
    Caller must separately establish authenticity and extraction provenance.
    """
    key = inspect_row(candidate)
    data = json.loads(candidate[7])
    if not isinstance(raw_evidence,bytes) or not raw_evidence:
        return "HOLD_MISSING_EVIDENCE"
    if evidence.get("sha256") != hashlib.sha256(raw_evidence).hexdigest():
        return "HOLD_EVIDENCE_HASH"
    if evidence.get("race_id") != key:
        return "HOLD_EVIDENCE_RACE"
    try:
        observed = datetime.fromisoformat(evidence["observed_at"])
        if observed.utcoffset() is None or observed < datetime.fromisoformat(candidate[6]):
            return "HOLD_EVIDENCE_TIME"
        expected = sorted((r["horse_number"],r["horse_name"],int(r["csv"]["着順"])) for r in data["runners"])
        actual = sorted((r["horse_number"],r["horse_name"],r["finish_rank"]) for r in evidence["runners"])
    except (KeyError, TypeError, ValueError):
        return "HOLD_EVIDENCE_SCHEMA"
    if expected != actual:
        return "HOLD_EVIDENCE_MISMATCH"
    return "HOLD_MATCH_AUTHENTICITY_UNVERIFIED"


def compare_indexed_table(candidate, table, source_url):
    """Compare a single cached result table offline. Never authorize writes."""
    from urllib.parse import urlsplit, parse_qs
    from unicodedata import normalize
    from csv_intake import TRACKS
    key = inspect_row(candidate)
    _, day, track, number = key.split("|")
    data = json.loads(candidate[7])
    race, pay = data["race"], data["payback"]
    url = urlsplit(source_url)
    params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
    if (url.scheme != "https" or url.netloc not in {"www.keiba.go.jp", "sp.keiba.go.jp"}
            or url.path != "/KeibaWeb/TodayRaceInfo/RaceMarkTable" or url.fragment
            or params != {"k_raceDate":[day.replace("-", "/")], "k_babaCode":[track],
                          "k_raceNo":[str(int(number))]}):
        raise ValueError("result URL mismatch")
    def compact(s):
        return "".join(normalize("NFKC", s).split())
    d = date.fromisoformat(day)
    venue = race["競馬場"]
    if (track == "03" or TRACKS.get(venue) != track or
            race["競走年月日"] != day.replace("-", "") or int(race["レース番号"]) != int(number)):
        raise ValueError("race metadata mismatch")
    title = rf"{d.year}年{d.month}月{d.day}日\([月火水木金土日]\){compact(venue)}第{int(number)}競走競走成績"
    lines = [line.strip() for line in table.splitlines() if line.strip()]
    if (not re.fullmatch(title, compact(lines[0]).removeprefix("####"))
            or compact(lines[1]) != "###" + compact(race["レース名"])
            or table.count("競走成績") != 1 or table.count("#### 払戻金") != 1):
        raise ValueError("result heading mismatch")
    body, payout = table.split("#### 払戻金")
    rows = [[v.strip() for v in line.split("|")] for line in body.splitlines()
            if re.match(r"^\s*\d+\s*\|", line)]
    if len(rows) != len(data["runners"]) or len(rows) != int(race["頭数"]):
        raise ValueError("incomplete table")
    by_num = {r["horse_number"]:r for r in data["runners"]}
    seen = set()
    for rank, fields in enumerate(rows, 1):
        if len(fields) != 16 or fields[0] != str(rank):
            raise ValueError("rank or layout mismatch")
        num = int(fields[2])
        horse = by_num.get(num)
        if not horse or num in seen or fields[3] != horse["horse_name"]:
            raise ValueError("horse mismatch")
        seen.add(num)
        csv = horse["csv"]
        if (int(csv["着順"]) != rank or int(csv["枠番"]) != int(fields[1])
                or not re.fullmatch(r"\d+:[0-5]\d\.\d", fields[10])
                or re.sub(r"[:.]", "", fields[10]) != csv["タイム"]):
            raise ValueError("finish mismatch")
    for label, combination, amount in [
        ("単勝", pay["単勝組番"], pay["単勝払戻金（円）"]),
        ("三連単", "-".join(pay[f"３連単組番馬番{i}"] for i in (1,2,3)), pay["３連単払戻金（円）"])
    ]:
        matches = [[v.strip() for v in line.split("|")] for line in payout.splitlines()
                   if line.strip().split("|")[0].strip() == label]
        if len(matches) != 1 or matches[0][1:3] != [combination, f"{int(amount):,}円"]:
            raise ValueError("payout mismatch")
    return {"status":"HOLD_INDEX_MATCH_NOT_DIRECT", "race_id":key,
            "runners":len(rows), "source_url":source_url, "candidate_sha256":candidate[8],
            "table_sha256":hashlib.sha256(table.encode()).hexdigest(), "writes":0}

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
    raw = b"synthetic evidence"
    data = json.loads(payload)
    for i,r in enumerate(data["runners"],1):
        r["csv"] = {"着順":str(i)}
    result_row = row.copy()
    result_row[7] = json.dumps(data)
    result_row[8] = hashlib.sha256(result_row[7].encode()).hexdigest()
    evidence = {"race_id":row[0],"sha256":hashlib.sha256(raw).hexdigest(),"observed_at":row[6],"runners":[{"horse_number":1,"horse_name":"TEST A","finish_rank":1},{"horse_number":2,"horse_name":"TEST B","finish_rank":2}]}
    assert compare_result_evidence(result_row,evidence,raw) == "HOLD_MATCH_AUTHENTICITY_UNVERIFIED"
    assert compare_result_evidence(result_row,evidence,b"changed") == "HOLD_EVIDENCE_HASH"
    evidence["runners"][0]["finish_rank"] = 2
    assert compare_result_evidence(result_row,evidence,raw) == "HOLD_EVIDENCE_MISMATCH"
    test_key = "NAR|2026-12-01|11|02"
    case = {"race_id":test_key, "race":{"競馬場":"水沢","競走年月日":"20261201","レース番号":"2",
            "レース名":"TEST","頭数":"3"}, "runners":[{"horse_number":i,"horse_name":f"H{i}",
            "csv":{"着順":str(i),"枠番":str(i),"タイム":"1300"}} for i in range(1,4)],
            "payback":{"単勝組番":"1","単勝払戻金（円）":"100","３連単払戻金（円）":"1200",
                       **{f"３連単組番馬番{i}":str(i) for i in range(1,4)}}}
    content = json.dumps(case)
    sample = [test_key,"2026-12-01","11","2","3",row[5],row[6],content,hashlib.sha256(content.encode()).hexdigest()]
    link = "https://sp.keiba.go.jp/KeibaWeb/TodayRaceInfo/RaceMarkTable?k_babaCode=11&k_raceDate=2026%2F12%2F01&k_raceNo=2"
    table = "#### 2026年12月1日（火） 水沢 第2競走 競走成績\n### TEST\n"
    table += "".join(f"{i}|{i}|{i}|H{i}|||||||1:30.0|||||\n" for i in range(1,4))
    table += "#### 払戻金\n単勝|1|100円\n三連単|1-2-3|1,200円"
    assert compare_indexed_table(sample,table,link)["status"] == "HOLD_INDEX_MATCH_NOT_DIRECT"
    for broken, url in [(table.replace("H2","H1"),link),(table.replace("1:30.0","1:31.0"),link),
                        (table.replace("1,200","1,201"),link),(table,link+"0"),(table+table,link)]:
        try:
            compare_indexed_table(sample,broken,url)
        except ValueError:
            continue
        raise AssertionError("bad indexed evidence accepted")
    print("RI3_NAR_OFFLINE_GATE_OK")

if __name__ == "__main__":
    self_test()
