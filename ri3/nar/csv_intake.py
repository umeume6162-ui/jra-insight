"""RI3 NAR official CSV ZIP validation, local files only.
No network, credentials, publication, or production ledger writes.
Schema reference: NAR data_pdf_manual.pdf, 2026-05-21.
Actual download encoding/header and exception cases still need live acceptance.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

WIDTHS = {"racelist": 66, "horselist": 36, "payback": 54}
MAX_ZIP = 40_000_000
MAX_UNPACKED = 120_000_000
MAX_ROWS = 300_000
TRACKS = {
    "帯広ば": "03", "帯広": "03", "門別": "36", "盛岡": "10", "水沢": "11",
    "浦和": "18", "船橋": "19", "大井": "20", "川崎": "21",
    "金沢": "22", "笠松": "23", "名古屋": "24", "園田": "27",
    "姫路": "28", "高知": "31", "佐賀": "32",
}
# Columns are positional per official manual. Unknown layouts fail closed.
HEADERS = {
  "racelist": [
    "競馬場",
    "競走年月日",
    "レース番号",
    "発走時刻",
    "競走種類名称",
    "レース名",
    "副賞名1",
    "副賞名2",
    "副賞名3",
    "副賞名4",
    "副賞名5",
    "副賞名6",
    "副賞名7",
    "副賞名8",
    "副賞名9",
    "副賞名10",
    "副賞名11",
    "副賞名12",
    "副賞名13",
    "副賞名14",
    "副賞名15",
    "芝ダート区分",
    "回り",
    "距離",
    "天候",
    "馬場",
    "頭数",
    "条件",
    "1着賞金(円)",
    "2着賞金(円)",
    "3着賞金(円)",
    "4着賞金(円)",
    "5着賞金(円)",
    "上がり4F",
    "上がり3F",
    "ハロンタイム1",
    "ハロンタイム2",
    "ハロンタイム3",
    "ハロンタイム4",
    "ハロンタイム5",
    "ハロンタイム6",
    "ハロンタイム7",
    "ハロンタイム8",
    "ハロンタイム9",
    "ハロンタイム10",
    "ハロンタイム11",
    "ハロンタイム12",
    "ハロンタイム13",
    "ハロンタイム14",
    "ハロンタイム15",
    "コーナー名称1",
    "コーナー名称2",
    "コーナー名称3",
    "コーナー名称4",
    "コーナー名称5",
    "コーナー名称6",
    "コーナー名称7",
    "コーナー名称8",
    "コーナー通過順1",
    "コーナー通過順2",
    "コーナー通過順3",
    "コーナー通過順4",
    "コーナー通過順5",
    "コーナー通過順6",
    "コーナー通過順7",
    "コーナー通過順8"
  ],
  "horselist": [
    "競馬場",
    "競走年月日",
    "レース番号",
    "枠番",
    "帽色",
    "馬番",
    "馬名",
    "性",
    "齢",
    "毛色",
    "生年月日",
    "父馬名",
    "母馬名",
    "母父馬名",
    "騎手名",
    "騎手所属",
    "負担重量",
    "騎手成績",
    "調教師",
    "調教師所属",
    "馬主氏名",
    "生産牧場名",
    "馬体重",
    "馬体重増減",
    "全成績",
    "ダート左成績",
    "ダート右成績",
    "当競馬場成績",
    "うち当距離成績",
    "最高タイム",
    "最高タイム良馬場",
    "着順",
    "タイム",
    "着差",
    "上がり3F",
    "人気"
  ],
  "payback": [
    "競馬場",
    "競走年月日",
    "レース番号",
    "レース名",
    "単勝組番",
    "単勝払戻金（円）",
    "単勝人気",
    "複勝組番1",
    "複勝払戻金1（円）",
    "複勝人気1",
    "複勝組番2",
    "複勝払戻金2（円）",
    "複勝人気2",
    "複勝組番3",
    "複勝払戻金3（円）",
    "複勝人気3",
    "枠複組番1",
    "枠複組番2",
    "枠複払戻金（円）",
    "枠複人気",
    "枠単組番1",
    "枠単組番2",
    "枠単払戻金（円）",
    "枠単人気",
    "馬複組番1",
    "馬複組番2",
    "馬複払戻金（円）",
    "馬複人気1",
    "馬単組番1",
    "馬単組番2",
    "馬単払戻金（円）",
    "馬単人気1",
    "ワイド組番1馬番1",
    "ワイド組番1馬番2",
    "ワイド払戻金1（円）",
    "ワイド人気1",
    "ワイド組番2馬番1",
    "ワイド組番2馬番2",
    "ワイド払戻金2（円）",
    "ワイド人気2",
    "ワイド組番3馬番1",
    "ワイド組番3馬番2",
    "ワイド払戻金3（円）",
    "ワイド人気3",
    "３連複組番馬番1",
    "３連複組番馬番2",
    "３連複組番馬番3",
    "３連複払戻金（円）",
    "３連複人気",
    "３連単組番馬番1",
    "３連単組番馬番2",
    "３連単組番馬番3",
    "３連単払戻金（円）",
    "３連単人気"
  ]
}

def race_key(row, period):
    track, day, number = (x.strip() for x in row[:3])
    if track not in TRACKS or not re.fullmatch(r"\d{8}", day):
        raise ValueError("unverified track/date")
    d = datetime.strptime(day, "%Y%m%d").date()
    # Monthly files may include already-published next-month future cards.
    if len(period) == 8 and day != period:
        raise ValueError("daily archive date mismatch")
    if len(period) == 6:
        base = date(int(period[:4]), int(period[4:]), 1)
        if d < base or (d - base).days > 62:
            raise ValueError("monthly archive date out of scope")
    if not re.fullmatch(r"\d{1,2}", number) or not 1 <= int(number) <= 12:
        raise ValueError("unverified race number")
    return f"NAR|{d.isoformat()}|{TRACKS[track]}|{int(number):02d}"

def decode_csv(blob):
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return blob.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError("unverified CSV encoding")

def read_rows(blob, kind):
    rows = csv.reader(io.StringIO(decode_csv(blob), newline=""), strict=True)
    header = next(rows, None)
    # The retained real archive labels the first quinella popularity field
    # 馬複人気1; an earlier documented spelling omits the numeric suffix.
    # Accept only this exact positional alias, not arbitrary header changes.
    if kind == "payback" and header is not None and len(header) == WIDTHS[kind] and header[27] == "馬複人気":
        header = header.copy()
        header[27] = "馬複人気1"
    if header != HEADERS[kind]:
        raise ValueError("unverified CSV header: " + kind)
    for n, row in enumerate(rows):
        if n >= MAX_ROWS or len(row) != WIDTHS[kind]:
            raise ValueError("unverified CSV row width/limit: " + kind)
        yield row

def result_consistency(race, roster, paybacks):
    """Conservative ordinary-finish candidate, not proof of official finality.
    The May 21 manual documents field positions but not all exceptional codes.
    Hold exceptional ranks, dead heats, cancelled runners and missing clocks.
    """
    if not paybacks:
        return "NO_PAYBACK"
    if len(paybacks) != 1:
        return "EXCEPTION_PAYBACK_ROWS"
    ranks = {}
    for num, horse in roster.items():
        rank, clock = horse[31].strip(), horse[32].strip()
        if not re.fullmatch(r"[0-9]{1,2}", rank) or not re.fullmatch(r"[0-9]{3,5}", clock):
            return "EXCEPTION_OR_MISSING_FINISH"
        n = int(rank)
        if not 1 <= n <= len(roster) or n in ranks:
            return "EXCEPTION_RANK_SEQUENCE"
        ranks[n] = num
    if set(ranks) != set(range(1, len(roster)+1)):
        return "EXCEPTION_RANK_SEQUENCE"
    p = next(iter(paybacks))
    if not race[5].strip() or p[3].strip() != race[5].strip():
        return "RACE_NAME_MISMATCH"
    winner, amount = p[4].strip(), p[5].strip()
    if not re.fullmatch(r"[0-9]{1,2}", winner) or int(winner) != ranks[1]:
        return "WINNER_MISMATCH"
    if not re.fullmatch(r"[0-9]+", amount) or int(amount) <= 0:
        return "INVALID_WIN_PAYBACK"
    # If a trifecta is supplied, its ordered numbers must match the
    # three finishers and the amount must be positive. Missing optional
    # bet types are not treated as zero or as evidence of finality.
    fields = [v.strip() for v in p[49:53]]
    if any(fields):
        if (len(ranks) < 3 or not all(re.fullmatch(r"[0-9]+", v) for v in fields)
                or tuple(map(int, fields[:3])) != tuple(ranks[i] for i in (1, 2, 3))
                or int(fields[3]) <= 0):
            return "TRIFECTA_MISMATCH"
    return "ORDINARY_RESULT_STRUCTURE_MATCH"


def prior_day_receipt(races, horses, payouts, observed_at):
    """A local receipt is not proof of direct provider acquisition.
    Only later calendar dates and completely empty result fields qualify.
    No archive filename timestamp, external request, or formal write.
    """
    from zoneinfo import ZoneInfo
    if observed_at.utcoffset() is None:
        raise ValueError("receipt requires timezone-aware clock")
    day = observed_at.astimezone(ZoneInfo("Asia/Tokyo")).date()
    counts = defaultdict(lambda: {"races":0,"runners":0})
    held = 0
    for key, race in races.items():
        race_date = date.fromisoformat(key.split("|")[1])
        if race_date <= day:
            continue
        roster = horses.get(key, {})
        count = race[26].strip()
        if (not count.isdecimal() or int(count) != len(roster) or not roster
                or key in payouts or any(v.strip() for v in race[24:26]+race[33:])
                or any(any(v.strip() for v in h[22:24]+h[31:]) for h in roster.values())):
            held += 1
            continue
        item = counts[race_date.isoformat()]
        item["races"] += 1
        item["runners"] += len(roster)
    return {"local_receipt_at": observed_at.isoformat(),
            "candidate_races":sum(v["races"] for v in counts.values()),
            "candidate_runners":sum(v["runners"] for v in counts.values()),
            "by_date":dict(sorted(counts.items())),
            "held_future_races":held,
            "direct_provider_acquisition_proven":False,
            "formal_prerace_save_proven":False}


def validate_local_prerace_capture(record, expected_archive_sha, trusted_received_at, *, allow_same_day=False):
    """Offline candidate gate only; caller must independently authenticate receipt.
    Never grants formal save or direct provider observation status.
    """
    from zoneinfo import ZoneInfo
    if trusted_received_at.utcoffset() is None:
        raise ValueError("trusted receipt timezone")
    data = record["payload"]
    canonical = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != record["sha256"]:
        raise ValueError("capture hash")
    if (not re.fullmatch(r"[0-9a-f]{64}", expected_archive_sha)
            or data["archive_sha256"] != expected_archive_sha
            or data["provenance"] != "local_archive_receipt"
            or datetime.fromisoformat(data["received_at"]) != trusted_received_at
            or data["official_finality_proven"] is not False
            or data["prerace_observation_proven"] is not False
            or data["roster_complete"] is not True
            or data["result_fields_present"] is not False
            or data["paybacks"] != []):
        raise ValueError("capture evidence mismatch")
    key = data["race_id"]
    period = date.fromisoformat(key.split("|")[1]).strftime("%Y%m%d")
    def ordered(kind, values):
        if set(values) != set(HEADERS[kind]) or any(not isinstance(v,str) for v in values.values()):
            raise ValueError("capture schema")
        return [values[h] for h in HEADERS[kind]]
    race = ordered("racelist",data["race"])
    if race_key(race,period) != key:
        raise ValueError("capture race identity")
    roster = {}
    for item in data["runners"]:
        h = ordered("horselist",item)
        if race_key(h,period) != key or not re.fullmatch(r"[0-9]{1,2}",h[5].strip()) or not h[6].strip():
            raise ValueError("capture runner identity")
        n = int(h[5])
        if not 1 <= n <= 18 or n in roster:
            raise ValueError("capture runner number")
        roster[n] = h
    if allow_same_day:
        at = trusted_received_at.astimezone(ZoneInfo("Asia/Tokyo"))
        day = date.fromisoformat(key.split("|")[1])
        post_text = race[3].strip()
        if not re.fullmatch(r"[0-9]{4}", post_text) or day != at.date():
            raise ValueError("invalid same-day scheduled post")
        post = datetime.strptime(day.isoformat() + post_text, "%Y-%m-%d%H%M").replace(tzinfo=ZoneInfo("Asia/Tokyo"))
        count = race[26].strip()
        if (post <= at or not count.isdecimal() or int(count) != len(roster)
                or not roster or any(v.strip() for v in race[33:])
                or any(h[31].strip() or h[32].strip()
                       or h[33].strip() not in ("", "出走取消")
                       or h[34].strip()
                       or (h[35].strip() and not h[35].strip().isdecimal())
                       for h in roster.values())):
            raise ValueError("capture not same-day clean")
    elif prior_day_receipt({key:race},{key:roster},{},trusted_received_at)["candidate_races"] != 1:
        raise ValueError("capture not prior-day clean")
    return {"status":"HOLD_LOCAL_RECEIPT_ONLY","race_id":key,"runners":len(roster),"writes":0}

def inspect_archive(filename, raw, *, candidate_sink=None, capture_sink=None, source_url=None, observed_at=None):
    match = re.fullmatch(r"(\d{6}|\d{8})_(\d{9,12})_race\.zip", filename)
    if not match or not raw or len(raw) > MAX_ZIP:
        raise ValueError("unverified race ZIP name/size")
    period, stamp = match.groups()
    datetime.strptime(period, "%Y%m%d" if len(period)==8 else "%Y%m")
    races, horses, payouts = {}, defaultdict(dict), defaultdict(set)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        infos = z.infolist()
        expected = {period + "_" + kind + ".csv" for kind in WIDTHS}
        if len(infos) != 3 or {i.filename for i in infos} != expected:
            raise ValueError("unexpected archive members")
        if sum(i.file_size for i in infos) > MAX_UNPACKED or any(i.flag_bits & 1 for i in infos):
            raise ValueError("archive size/encryption guard")
        for info in infos:
            kind = info.filename[len(period)+1:-4]
            for row in read_rows(z.read(info), kind):
                key = race_key(row, period)
                if kind == "racelist":
                    if key in races:
                        raise ValueError("duplicate race key")
                    races[key] = row
                elif kind == "horselist":
                    num = row[5].strip()
                    if not re.fullmatch(r"\d{1,2}", num) or not 1 <= int(num) <= 18 or not row[6].strip():
                        raise ValueError("unverified horse number/name")
                    num = int(num)
                    if num in horses[key]:
                        raise ValueError("duplicate horse key")
                    horses[key][num] = row
                else:
                    # Multiple distinct payback rows are documented for dead heats.
                    if tuple(row) in payouts[key]:
                        raise ValueError("duplicate payback row")
                    payouts[key].add(tuple(row))
    if set(horses) - set(races) or set(payouts) - set(races):
        raise ValueError("orphan horse/payback race")
    pending_candidates = []
    pending_captures = []
    archive_sha = hashlib.sha256(raw).hexdigest()
    if capture_sink is not None and (observed_at is None or observed_at.utcoffset() is None):
        raise ValueError("capture receipt time required")
    eligible, held, incomplete = 0, 0, 0
    reasons = defaultdict(int)
    runner_reasons = defaultdict(int)
    for key, row in races.items():
        roster = horses.get(key, {})
        count = row[26].strip()
        roster_complete = count.isdecimal() and int(count) == len(roster) and bool(roster)
        if capture_sink is not None:
            # Preserve every observed race, even nonstandard finishes or incomplete rosters.
            # Source is a local archive receipt, not a claim of finality or prerace timing.
            capture = {"race_id":key,"archive_filename":filename,"archive_sha256":archive_sha,
                       "received_at":observed_at.isoformat(),"provenance":"local_archive_receipt",
                       "race":dict(zip(HEADERS["racelist"],row)),
                       "runners":[dict(zip(HEADERS["horselist"],h)) for _,h in sorted(roster.items())],
                       "paybacks":[dict(zip(HEADERS["payback"],p)) for p in sorted(payouts.get(key,set()))],
                       "result_fields_present":bool(payouts.get(key)),
                       "roster_complete":roster_complete,"banei":key.split("|")[2]=="03",
                       "quality":result_consistency(row,roster,payouts.get(key,set())) if roster_complete else "ROSTER_INCOMPLETE",
                       "official_finality_proven":False,"prerace_observation_proven":False}
            payload = json.dumps(capture,ensure_ascii=False,sort_keys=True,separators=(",",":"))
            pending_captures.append({"payload":capture,"sha256":hashlib.sha256(payload.encode("utf-8")).hexdigest()})
        if not roster_complete:
            incomplete += 1
            reasons["ROSTER_COUNT_MISMATCH_OR_MISSING"] += 1
            runner_reasons["ROSTER_COUNT_MISMATCH_OR_MISSING"] += len(roster)
            continue
        # This is ONLY a structural candidate: payback presence alone does
        # not prove finality or resolve withdrawals/dead heats/corrections.
        verdict = result_consistency(row, roster, payouts.get(key, set()))
        reasons[verdict] += 1
        runner_reasons[verdict] += len(roster)
        if verdict == "ORDINARY_RESULT_STRUCTURE_MATCH":
            eligible += 1
            if candidate_sink is not None and key.split('|')[2] != '03':
                from ledger_gate import inspect_row
                if observed_at is None or observed_at.utcoffset() is None:
                    raise ValueError('candidate receipt time required')
                _, day, track, number = key.split('|')
                payload = json.dumps({'race_id':key, 'archive_sha256':hashlib.sha256(raw).hexdigest(), 'race':dict(zip(HEADERS['racelist'],row)), 'runners':[{'horse_number':n,'horse_name':h[6].strip(),'csv':dict(zip(HEADERS['horselist'],h))} for n,h in sorted(roster.items())], 'payback':dict(zip(HEADERS['payback'],next(iter(payouts[key]))))}, ensure_ascii=False, sort_keys=True)
                candidate = [key,day,track,str(int(number)),str(len(roster)),source_url,observed_at.isoformat(),payload,hashlib.sha256(payload.encode('utf-8')).hexdigest()]
                inspect_row(candidate)
                pending_candidates.append(candidate)
        else:
            held += 1
    from zoneinfo import ZoneInfo
    receipt = prior_day_receipt(races, horses, payouts, observed_at if observed_at is not None else datetime.now(ZoneInfo("Asia/Tokyo")))
    if candidate_sink is not None:
        candidate_sink.extend(pending_candidates)
    if capture_sink is not None:
        capture_sink.extend(pending_captures)
    return {
        "status":"RI3_NAR_LOCAL_ARCHIVE_INSPECTED",
        "prior_day_local_receipt":receipt,
        "period":period, "provider_filename_timestamp":stamp,
        "archive_sha256":hashlib.sha256(raw).hexdigest(),
        "listed_races":len(races), "listed_horses":sum(map(len,horses.values())),
        "result_structure_candidates":eligible, "unconfirmed_result_races":held,
        "roster_count_mismatch_or_missing":incomplete,
        "validation_reason_counts":dict(sorted(reasons.items())),
        "runner_rows_by_validation_reason":dict(sorted(runner_reasons.items())),
        "payout_races":len(payouts),
        "raw_capture_races":len(pending_captures),
        "raw_capture_runners":sum(len(x["payload"]["runners"]) for x in pending_captures),
        "distinct_tracks":len({k.split("|")[2] for k in races}),
        "banei_listed_races":sum(k.split("|")[2]=="03" for k in races),
        "prerace_observation_proven":False, "official_finality_proven":False,
        "horse_id_linkage_proven":False, "source_requests":0, "writes":0,
    }

def inspect_prerace_batch(filename, raw, expected_sha, received_at):
    """Rebuild captures from actual archive bytes; aggregate only, no writes."""
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("archive hash mismatch")
    captures = []
    report = inspect_archive(filename, raw, capture_sink=captures, observed_at=received_at)
    from zoneinfo import ZoneInfo
    day = received_at.astimezone(ZoneInfo("Asia/Tokyo")).date()
    counts = defaultdict(lambda: {"races":0,"runners":0})
    held = 0
    for record in captures:
        key = record["payload"]["race_id"]
        race_day = date.fromisoformat(key.split("|")[1])
        if race_day <= day:
            continue
        try:
            verdict = validate_local_prerace_capture(record,expected_sha,received_at)
        except ValueError:
            held += 1
            continue
        counts[race_day.isoformat()]["races"] += 1
        counts[race_day.isoformat()]["runners"] += verdict["runners"]
    return {"status":"HOLD_LOCAL_RECEIPT_ONLY","archive_sha256":expected_sha,
            "supplied_receipt_at":received_at.isoformat(),"by_date":dict(sorted(counts.items())),
            "candidate_races":sum(v["races"] for v in counts.values()),
            "candidate_runners":sum(v["runners"] for v in counts.values()),
            "held_future_races":held,"receipt_authenticity_proven":False,
            "formal_prerace_save_proven":False,"writes":0}

def self_test():
    period = "20261216"
    name = period+"_1797379200_race.zip"
    def archive(duplicate=False, orphan=False, short=False, extra=False, bad_winner=False, bad_rank=False, missing_clock=False, bad_name=False, dead_heat=False, future=False, banei=False, bad_header=False):
        r=[""]*66; r[:3]=["大井",period,"1"];r[26]="2"; r[5]="TEST RACE"
        h=[""]*36; h[:3]=["大井",period,"1"];h[5]="1";h[6]="テスト馬甲";h[31]="" if future else "1"; h[32]="" if missing_clock or future else "1000"
        h2=h.copy();h2[5]="2";h2[6]="テスト馬乙";h2[31]="1" if bad_rank else (" " if future else "2"); h2[32]="" if future else "1001"
        p=[""]*54;p[:3]=["大井",period,"2" if orphan else "1"];p[3]="OTHER" if bad_name else "TEST RACE";p[4]="2" if bad_winner else "1";p[5]="100"
        p2=p.copy();p2[4]="2"
        if banei:
            for row in (r,h,h2,p,p2): row[0]="帯広ば"
        rows={"racelist":[r[:-1] if short else r],"horselist":[h,h if duplicate else h2],"payback":[] if future else ([p,p2] if dead_heat else [p])}
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
            for k, rr in rows.items():
                out=io.StringIO(newline="");writer=csv.writer(out)
                header=HEADERS[k].copy()
                if bad_header and k=="horselist": header[31],header[32]=header[32],header[31]
                writer.writerow(header);writer.writerows(rr)
                z.writestr(period+"_"+k+".csv",out.getvalue().encode("utf-8-sig"))
            if extra:z.writestr("../unexpected.txt","x")
        return buf.getvalue()
    result=inspect_archive(name,archive())
    # The exact legacy spelling is the only permitted payback header alias.
    header = HEADERS["payback"].copy()
    header[27] = "馬複人気"
    out = io.StringIO(newline="")
    csv.writer(out).writerow(header)
    assert list(read_rows(out.getvalue().encode("utf-8-sig"),"payback")) == []
    header[28] = "unexpected"
    out = io.StringIO(newline="")
    csv.writer(out).writerow(header)
    try:
        list(read_rows(out.getvalue().encode("utf-8-sig"),"payback"))
    except ValueError:
        pass
    else:
        raise AssertionError("unrecognized neighboring header accepted")
    candidates=[]
    observed=datetime.fromisoformat("2026-12-16T23:00:00+09:00")
    inspect_archive(name,archive(),candidate_sink=candidates,source_url="https://www.keiba.go.jp/example",observed_at=observed)
    captures=[]
    for opts in ({},{"dead_heat":True},{"bad_rank":True},{"future":True},{"banei":True},{"missing_clock":True}):
        report=inspect_archive(name,archive(**opts),capture_sink=captures,observed_at=observed)
        assert report["raw_capture_races"]==1 and report["raw_capture_runners"]==2
        assert not captures[-1]["payload"]["official_finality_proven"] and not captures[-1]["payload"]["prerace_observation_proven"]
        assert len(captures[-1]["payload"]["runners"])==2
    assert inspect_archive(name,archive(future=True),observed_at=datetime.fromisoformat("2026-12-15T23:00:00+09:00"))["prior_day_local_receipt"]["candidate_races"] == 1
    assert inspect_archive(name,archive(future=True),observed_at=observed)["prior_day_local_receipt"]["candidate_races"] == 0
    local=[]
    prior=datetime.fromisoformat("2026-12-15T23:00:00+09:00")
    raw=archive(future=True)
    inspect_archive(name,raw,capture_sink=local,observed_at=prior)
    digest=hashlib.sha256(raw).hexdigest()
    assert validate_local_prerace_capture(local[0],digest,prior)["status"]=="HOLD_LOCAL_RECEIPT_ONLY"
    for rec,sha,clock in [(local[0],"0"*64,prior),(local[0],digest,observed),(captures[0],captures[0]["payload"]["archive_sha256"],observed)]:
        try:
            validate_local_prerace_capture(rec,sha,clock)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid local capture accepted")
    batch=inspect_prerace_batch(name,raw,digest,prior)
    assert batch["candidate_races"]==1 and batch["candidate_runners"]==2 and batch["writes"]==0
    assert not batch["receipt_authenticity_proven"]
    assert inspect_prerace_batch(name,raw,digest,observed)["candidate_races"]==0
    try:
        inspect_prerace_batch(name,raw,"0"*64,prior)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong archive digest accepted")
    assert len(captures)==6 and len(captures[1]["payload"]["paybacks"])==2
    assert captures[3]["payload"]["result_fields_present"] is False and captures[4]["payload"]["banei"] is True
    from ledger_gate import classify
    assert len(candidates)==1 and classify(candidates[0],[])=="HOLD_UNVERIFIED_FINALITY"
    inspect_archive(name,archive(banei=True),candidate_sink=candidates,source_url="https://www.keiba.go.jp/example",observed_at=observed)
    assert len(candidates)==1
    # Inject a failure after a valid candidate has been staged.
    from unittest.mock import patch
    before = candidates.copy()
    with patch(__name__ + ".prior_day_receipt", side_effect=ValueError("synthetic late failure")):
        try:
            inspect_archive(name,archive(),candidate_sink=candidates,source_url="https://www.keiba.go.jp/example",observed_at=observed)
        except ValueError as exc:
            assert str(exc) == "synthetic late failure"
        else:
            raise AssertionError("late failure not propagated")
    assert candidates == before, "partial candidate escaped staging"
    assert result["listed_races"]==1 and result["listed_horses"]==2
    assert result["result_structure_candidates"]==1 and result["writes"]==0
    assert not result["prerace_observation_proven"] and not result["official_finality_proven"]
    assert inspect_archive(name,archive(banei=True))["banei_listed_races"]==1
    for kwargs in ({"duplicate":True},{"orphan":True},{"short":True},{"extra":True},{"bad_header":True}):
        try:
            inspect_archive(name,archive(**kwargs))
        except ValueError:
            pass
        else:
            raise AssertionError("invalid input accepted")
    for kwargs, reason in (({"bad_winner":True},"WINNER_MISMATCH"),
                           ({"bad_rank":True},"EXCEPTION_RANK_SEQUENCE"),
                           ({"missing_clock":True},"EXCEPTION_OR_MISSING_FINISH"),
                           ({"bad_name":True},"RACE_NAME_MISMATCH"),
                           ({"dead_heat":True},"EXCEPTION_PAYBACK_ROWS"),
                           ({"future":True},"NO_PAYBACK")):
        report=inspect_archive(name,archive(**kwargs))
        assert report["result_structure_candidates"] == 0
        assert report["unconfirmed_result_races"] == 1
        assert report["validation_reason_counts"] == {reason:1}
        assert not report["official_finality_proven"] and report["writes"] == 0
    from zoneinfo import ZoneInfo
    clock=datetime(2026,12,16,1,40,tzinfo=ZoneInfo("Asia/Tokyo"))
    key="NAR|2026-12-17|21|01"
    r=[""]*66; r[26]="1"
    h=[""]*36
    receipt=prior_day_receipt({key:r},{key:{1:h}}, {},clock)
    assert receipt["candidate_races"]==1 and receipt["candidate_runners"]==1
    assert not receipt["direct_provider_acquisition_proven"]
    assert prior_day_receipt({key:r},{key:{1:h}}, {key:{("payout",)}},clock)["candidate_races"]==0
    h[31]="1"
    assert prior_day_receipt({key:r},{key:{1:h}}, {},clock)["candidate_races"]==0
    h[31]=""
    assert prior_day_receipt({key:r},{key:{1:h}}, {},clock.replace(day=17))["candidate_races"]==0
    r[33]="123"
    assert prior_day_receipt({key:r},{key:{1:h}}, {},clock)["candidate_races"]==0
    print("RI3_NAR_CSV_SELF_TEST_OK")

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","inspect","inspect-prerace"])
    p.add_argument("archive",nargs="?")
    p.add_argument("--expected-sha")
    p.add_argument("--received-at")
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        if not args.archive:p.error("local archive required")
        path=Path(args.archive)
        if path.stat().st_size>MAX_ZIP:p.error("archive too large")
        if args.mode=="inspect-prerace":
            if not args.expected_sha or not args.received_at:
                p.error("expected archive SHA and receipt timestamp required")
            result=inspect_prerace_batch(path.name,path.read_bytes(),args.expected_sha,datetime.fromisoformat(args.received_at))
        else:
            result=inspect_archive(path.name,path.read_bytes())
        print(json.dumps(result,ensure_ascii=False,sort_keys=True))
