"""One reviewed static NAR result bulletin. No dynamic pages or public race rows."""
import hashlib
import json
import re
import subprocess
import sys
import time
from urllib.robotparser import RobotFileParser

URL = "https://www.keiba.go.jp/seisekipdf/20261209/11/20261209_mizusawa.pdf"
PDF = "90932ec20503aea17d3a1bf8a3353fa88512cdeb4c42864238afdad0f517f3a7"
ARCHIVE = "38241d6448b80155f93ee654ae83bdd12c5587594300f6ef5eaf7e8870c63ca2"
# Time of private review of this exact source digest (JST), not the replay time.
OBSERVED = "2026-12-17T06:16:21+09:00"
NUMBERS = (1,2,3,4,5,6,7,9,10,12)
AGENT = "RaceInsightResearch/1.0"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(text):
    rows = {}
    for page in text.split("\f"):
        title = re.search(r"^ *第 *(\d+) *競走 +(\S+)", page, re.M)
        if not title or int(title[1]) not in NUMBERS:
            continue
        number = int(title[1])
        header = "".join(page[:title.start()].split())
        if (number in rows or "競走成績表" not in header or "2026年度" not in header
                or "水沢競馬" not in header or "12月9日" not in header):
            raise ValueError("unexpected race header")
        count = re.search(r"^ *計 *(\d+) *頭", page, re.M)
        if not count:
            raise ValueError("missing runner total")
        key = f"NAR|2026-12-09|11|{number:02d}"
        runners = []
        for line in page[title.end():count.start()].splitlines():
            match = re.match(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\d+\.\d)\s+([★☆◇▲△]?)[^\d]*?\s((?:\d\.)?[0-5]\d\.\d)\s", line)
            if not match:
                continue
            rank, frame, num, name, weight, mark, clock = match.groups()
            csv = {"競馬場":"水沢", "競走年月日":"20261209", "レース番号":str(number),
                   "馬番":num, "枠番":frame, "馬名":name, "着順":rank,
                   "タイム":clock.replace(".", ""), "負担重量":mark+weight}
            runners.append({"horse_number":int(num), "horse_name":name, "csv":csv})
        if (len(runners) != int(count[1]) or len(runners) < 1
                or sorted(r["horse_number"] for r in runners) != list(range(1,len(runners)+1))
                or [int(r["csv"]["着順"]) for r in runners] != list(range(1,len(runners)+1))):
            raise ValueError(f"incomplete ordinary race {number}: {len(runners)}")
        label = title[2]
        if number == 12:
            if not re.search(r"サラブレッド系\s+一般\s+Ａ一組", page):
                raise ValueError("missing class")
            label += "Ａ一組"
        payload = {"race_id":key, "archive_sha256":ARCHIVE, "runners":runners,
                   "race":{"レース名":label,"頭数":count[1],"競馬場":"水沢",
                           "競走年月日":"20261209","レース番号":str(number)},
                   "official_result":{"kind":"direct_verified_result","race_id":key,
                                      "source_url":URL,"sha256":PDF},
                   "quality":"official_pdf_csv_crosschecked_result_only"}
        value = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",",":"))
        rows[number] = [key,"2026-12-09","11",str(number),count[1],URL,OBSERVED,value,sha(value.encode())]
    if set(rows) != set(NUMBERS):
        raise ValueError("missing reviewed race")
    return [rows[n] for n in NUMBERS]


def extract(raw):
    if sha(raw) != PDF:
        raise ValueError("bulletin changed")
    return parse(subprocess.run(["pdftotext","-layout","-","-"], input=raw,
                                stdout=subprocess.PIPE, check=True, timeout=25).stdout.decode("utf8"))

def fetch():
    import requests
    def get(url, limit):
        with requests.get(url, headers={"User-Agent":AGENT}, stream=True,
                          allow_redirects=False, timeout=(10,25)) as res:
            if res.status_code != 200:
                raise RuntimeError("source unavailable: " + str(res.status_code))
            raw = bytearray()
            for block in res.iter_content(16384):
                raw.extend(block)
                if len(raw) > limit:
                    raise ValueError("source too large")
            return bytes(raw)

    robots = get("https://www.keiba.go.jp/robots.txt", 512000).decode("utf-8-sig")
    rules = RobotFileParser()
    rules.parse(robots.splitlines())
    if "user-agent:" not in robots.lower() or not rules.can_fetch(AGENT, URL):
        raise RuntimeError("robots unavailable or disallowed")
    time.sleep(max(10, rules.crawl_delay(AGENT) or 0))
    return get(URL, 2000000)


def run(client, raw, pause=4):
    from result_store import REVIEWED_ROWS, check_result, fingerprint, read, save
    rows = extract(raw)
    existing = {r[0]:r for r in read(client)[1:]}
    for row in rows:
        key = check_result(row)
        if fingerprint(row) not in REVIEWED_ROWS or existing.get(key, row) != row:
            raise ValueError("unreviewed or conflicting row")
    added = 0
    for index, row in enumerate(rows):
        if index:
            time.sleep(pause)
        receipt = save(client, row)
        added += int(receipt != "IDENTICAL_REPLAY")
        print(json.dumps({"receipt":receipt,"runner_count":int(row[4])}), flush=True)
    print(json.dumps({"status":"NAR_BULLETIN_COMPLETE","writes":added,
                      "matched":len(rows),"runner_rows":sum(int(r[4]) for r in rows)}))


if __name__ == "__main__":
    import os
    from jra_intake import Ledger
    if (sys.argv[1:] != ["accept"] or os.getenv("GITHUB_EVENT_NAME") != "push"
            or os.getenv("GITHUB_REF") != "refs/heads/main"
            or not os.getenv("GITHUB_ACTOR")
            or os.getenv("GITHUB_ACTOR") != os.getenv("GITHUB_REPOSITORY_OWNER")):
        raise SystemExit("owner main only")
    run(Ledger(), fetch())
