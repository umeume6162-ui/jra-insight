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
    "帯広": "03", "門別": "36", "盛岡": "10", "水沢": "11",
    "浦和": "18", "船橋": "19", "大井": "20", "川崎": "21",
    "金沢": "22", "笠松": "23", "名古屋": "24", "園田": "27",
    "姫路": "28", "高知": "31", "佐賀": "32",
}
# Columns are positional per official manual. Unknown layouts fail closed.
HEADER = ("競馬場", "競走年月日", "レース番号")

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
    for n, row in enumerate(rows):
        if n >= MAX_ROWS or len(row) != WIDTHS[kind]:
            raise ValueError("unverified CSV row width/limit: " + kind)
        if n == 0 and tuple(row[:3]) == HEADER:
            continue
        yield row

def inspect_archive(filename, raw):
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
    eligible, held, incomplete = 0, 0, 0
    for key, row in races.items():
        roster = horses.get(key, {})
        count = row[26].strip()
        if not count.isdecimal() or int(count) != len(roster) or not roster:
            incomplete += 1
            continue
        # This is ONLY a structural candidate: payback presence alone does
        # not prove finality or resolve withdrawals/dead heats/corrections.
        if key in payouts and all(h[31].strip() for h in roster.values()):
            eligible += 1
        else:
            held += 1
    return {
        "status":"RI3_NAR_LOCAL_ARCHIVE_INSPECTED",
        "period":period, "provider_filename_timestamp":stamp,
        "archive_sha256":hashlib.sha256(raw).hexdigest(),
        "listed_races":len(races), "listed_horses":sum(map(len,horses.values())),
        "result_structure_candidates":eligible, "unconfirmed_result_races":held,
        "roster_count_mismatch_or_missing":incomplete,
        "banei_listed_races":sum(k.split("|")[2]=="03" for k in races),
        "prerace_observation_proven":False, "official_finality_proven":False,
        "horse_id_linkage_proven":False, "source_requests":0, "writes":0,
    }

def self_test():
    period = "20261216"
    name = period+"_1797379200_race.zip"
    def archive(duplicate=False, orphan=False, short=False, extra=False):
        r=[""]*66; r[:3]=["大井",period,"1"];r[26]="2"
        h=[""]*36; h[:3]=["大井",period,"1"];h[5]="1";h[6]="テスト馬甲";h[31]="1"
        h2=h.copy();h2[5]="2";h2[6]="テスト馬乙";h2[31]="2"
        p=[""]*54;p[:3]=["大井",period,"2" if orphan else "1"]
        rows={"racelist":[r[:-1] if short else r],"horselist":[h,h if duplicate else h2],"payback":[p]}
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
            for k, rr in rows.items():
                out=io.StringIO(newline="");csv.writer(out).writerows(rr)
                z.writestr(period+"_"+k+".csv",out.getvalue().encode("cp932"))
            if extra:z.writestr("../unexpected.txt","x")
        return buf.getvalue()
    result=inspect_archive(name,archive())
    assert result["listed_races"]==1 and result["listed_horses"]==2
    assert result["result_structure_candidates"]==1 and result["writes"]==0
    assert not result["prerace_observation_proven"] and not result["official_finality_proven"]
    for kwargs in ({"duplicate":True},{"orphan":True},{"short":True},{"extra":True}):
        try:
            inspect_archive(name,archive(**kwargs))
        except ValueError:
            pass
        else:
            raise AssertionError("invalid input accepted")
    print("RI3_NAR_CSV_SELF_TEST_OK")

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","inspect"])
    p.add_argument("archive",nargs="?")
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        if not args.archive:p.error("local archive required")
        path=Path(args.archive)
        if path.stat().st_size>MAX_ZIP:p.error("archive too large")
        print(json.dumps(inspect_archive(path.name,path.read_bytes()),ensure_ascii=False,sort_keys=True))
