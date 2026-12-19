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



# Explicit, reviewed private archive comparison. Only counts and race-level hashes
# are stored here; raw source and CSV rows are not committed.
PROBE_URL = "https://www.keiba.go.jp/seisekipdf/20261207/19/20261207_funabashi.pdf"
PROBE_EXPECTED = {
    1: (12, "681037145caa47e3be177e09c733d5715b8eff12e686ed71f00d4fcdbe67a02d"),
    2: (12, "7e5396023b9eb49e99e78b137b841ee35b302d165447595ce19fd5e7afcc46da"),
    3: (10, "accb1f2cd4c7f9f978ece5b2bb9a896ebec53091b1f7880ed7033821cfa2df8a"),
    4: (12, "518437e447aac8132729a9c6deeb1d8019b6394cca392018e4e5752987aa24fb"),
    5: (12, "a0c77984f813fd86cb126c661b7d07dd30281cb939bc9384d9018514092c2b3f"),
    6: (11, "722d08ff9f24765f924628043d47d22f773c6410695e13090fc1e115e2abb5ee"),
    7: (12, "c617bd38671f1c82df22e1634e04d15c873b235bf2ab52ddcef788348c0c5950"),
    8: (12, "5ff17c02ad4c408e4317df8307b8592f62d6c35c1379af0b59eea0c683347a84"),
    9: (12, "2be5d25e2c171e29982fc0dcf7b3f6b8950380a38386cd2a5a1657b161ed0301"),
    10: (14, "c76259458c92d92c719e09930c0bb35d443812ad783cc879ef775e2df6694045"),
    11: (14, "b5db987680c1ec423581d01a53b3dbc5f769d23a80ee70f921a8da75ba1c332d"),
    12: (14, "7b7a343316166b5e9173b01de659e0090888591ecc55c9e4985e39e4020623cb"),
}


def normalized_roster(rows):
    """Horse-number order, six values, only numeric formatting normalization."""
    from decimal import Decimal
    from unicodedata import normalize
    def n(value):
        return normalize("NFKC", value).strip()
    out = []
    for rank, frame, num, name, weight, mark, clock in rows:
        out.append([int(num), n(name), int(frame), int(rank), int(clock.replace(".", "")),
                    mark + format(Decimal(weight).normalize(), "f")])
    out.sort()
    if (not out or [r[0] for r in out] != list(range(1,len(out)+1))
            or sorted(r[3] for r in out) != list(range(1,len(out)+1))):
        raise ValueError("incomplete or exceptional roster")
    return out


def digest_roster(entries):
    return sha(json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",",":")).encode())


def roster_digest(rows):
    return digest_roster(normalized_roster(rows))


# The independent verified read-only receipt from run 50045477732.
FUNABASHI_PDF = "1809b9a8579ddc87870dacf385a88e7399ed411ce734136680ec04e1565cd595"
FUNABASHI_OBSERVED = "2026-12-17T20:47:25+09:00"


# Private receipt-derived comparison digests; not acceptance or fetch authorization.
NEXT_PROBE_CONFIG = {
    "kasamatsu": (("競走成績表", "2026年度", "笠松競馬", "12月2日"), {
        2: (8, "7d42ef9087c3c8373bd555f3d761d2657c179fa7abd46fee0057814c3d17a460"),
        3: (12, "1a34bbb336a652b1be54106342712e220e0efe87d87a977e4057a48499c0bb57"),
        6: (12, "aab5ff31ecaab521360ae8c1ea9d5823751f2bb03b30667208520f70fb81c98d"),
        7: (10, "abd162af10bdc5f9178a7fab0bd12e3cec243d3587bf7800d4200516ac9b7cce"),
        8: (10, "b466118a43171c7a877e2cec605af23fb5180b549e3cebe823088c09ece1dc4b"),
        9: (12, "944eb19408927a170f4db125b0c71183095d31119f49be7ccea12e580af05f1b"),
        10: (10, "84d18780fe943cdb8b5d572c10c34916c244211ee76a734ac7a7938c13ed0a01"),
        11: (10, "fc691486737b5c56febe8dcd56019c7b86e70077bd01def52616cc83a65a2308"),
        12: (12, "68bfb1847635b3fecf3bb0914f6179b4f4df6b702e27a06411ef82c2036683cf"),
    }),
    "kanazawa": (("競走成績表", "2026年度", "金沢競馬", "12月11日"), {
        1: (8, "79f877c842555a99f77001fa5380834c74f4536bff55b1ef163cd2a9e32e663a"),
        2: (7, "83dea1559942c866213d4c9a466ed775de52f177ba3da936c9c4745eca1204c2"),
        4: (7, "5780ea26cdf72f860572635d1a7e11ed0958ebdcc4447f422b873d0dc61dd59c"),
        5: (7, "3eef809230f45c65b115b895a5cc15c1ab5b595bfdff5007d7f40a7d133ead84"),
        6: (8, "cad79e311cd1b203636a690c11ba1c00bdfefce0328aa245b8b7612fbf04b178"),
        8: (10, "081388793058a674c11d27fa09bd84733238ec40e3dac1a79f28a408d3b6cc1b"),
        9: (12, "cb7e73405962a6b6ab21d2ab0d1c128f93da8920047f68efc226592afe2b2217"),
        10: (9, "bc506d52a9285ccd42e25d634e02cccd0f2522bb14bbd8ff77586b44c9507005"),
    }),
}


def compare_next_probe_text(text, venue):
    header, expected = NEXT_PROBE_CONFIG[venue]
    return compare_probe_text(text, expected, header_tokens=header)[0]


def compare_probe_text(text, expected=None, *, header_tokens=None):
    """Compare a bounded ordinary-result bulletin without creating ledger rows."""
    if expected is None:
        expected = PROBE_EXPECTED
    if header_tokens is None:
        header_tokens = ("競走成績表", "2026年度", "船橋競馬", "12月7日")
    if len(header_tokens) != 4 or not all(isinstance(v, str) and v.strip() for v in header_tokens):
        raise ValueError("invalid bulletin header tokens")
    from unicodedata import normalize
    found = {}
    held = {}
    pattern = r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\d+\.\d)\s+([★☆◇▲△]?)[^\d]*?\s((?:\d\.)?[0-5]\d\.\d)\s"
    for page in text.split("\f"):
        title = re.search(r"^ *第 *(\d+) *競走(?:\s|$)", page, re.M)
        if not title:
            continue
        number = int(title[1])
        if number not in expected:
            continue
        if number in found or number in held:
            found.pop(number,None)
            held[number] = "DUPLICATE_HEADER"
            continue
        header = "".join(normalize("NFKC", page[:title.start()]).split())
        if (not all(v in header for v in header_tokens)):
            held[number] = "HEADER"
            continue
        count = re.search(r"^ *計 *(\d+) *頭", page[title.end():], re.M)
        if count is None:
            held[number] = "MISSING_COUNT"
            continue
        matches = [m.groups() for line in page[title.end():title.end()+count.start()].splitlines()
                   if (m := re.match(pattern, line))]
        n, digest = expected[number]
        if len(matches) != int(count[1]) or len(matches) != n:
            held[number] = "ROSTER_COUNT"
            continue
        try:
            entries = normalized_roster(matches)
            actual = digest_roster(entries)
        except ValueError:
            held[number] = "ROSTER_STRUCTURE"
            continue
        if actual != digest:
            held[number] = "ROSTER_DIGEST"
            continue
        found[number] = entries
    for n in expected:
        if n not in found and n not in held:
            held[n] = "MISSING_RACE"
    return ({"matched_races":len(found), "matched_runner_rows":sum(len(x) for x in found.values()),
             "matched_numbers":sorted(found), "held":held,"writes":0}, found)


def probe_text(text, expected=None):
    return compare_probe_text(text, expected)[0]


def funabashi_row(number, entries):
    """Canonical six-field official result; optional race name not independently compared."""
    from decimal import Decimal
    n, expected = PROBE_EXPECTED[number]
    if len(entries) != n or digest_roster(entries) != expected:
        raise ValueError("Funabashi roster not reviewed")
    key = f"NAR|2026-12-07|19|{number:02d}"
    runners = []
    for num, name, frame, rank, clock, weight in sorted(entries,key=lambda r:r[3]):
        mark = weight[0] if weight[0] in "★☆◇▲△" else ""
        weight = mark + format(Decimal(weight[len(mark):]),".1f")
        csv = {"競馬場":"船橋","競走年月日":"20261207","レース番号":str(number),
               "馬番":str(num),"枠番":str(frame),"馬名":name,"着順":str(rank),
               "タイム":str(clock),"負担重量":weight}
        runners.append({"horse_number":num,"horse_name":name,"csv":csv})
    payload = {"race_id":key,"archive_sha256":ARCHIVE,"runners":runners,
               "race":{"頭数":str(n),"競馬場":"船橋","競走年月日":"20261207","レース番号":str(number)},
               "official_result":{"kind":"direct_verified_result","race_id":key,
                                  "source_url":PROBE_URL,"sha256":FUNABASHI_PDF},
               "quality":"official_pdf_csv_crosschecked_result_only"}
    value = json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return [key,"2026-12-07","19",str(number),str(n),PROBE_URL,FUNABASHI_OBSERVED,
            value,sha(value.encode())]


def extract_funabashi(raw):
    """Re-fetch exact reviewed PDF, require all 12 rosters before any write."""
    if not raw.startswith(b"%PDF-") or sha(raw) != FUNABASHI_PDF:
        raise ValueError("reviewed Funabashi PDF changed")
    text = subprocess.run(["pdftotext","-layout","-","-"],input=raw,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          check=True,timeout=25).stdout.decode("utf8")
    report, entries = compare_probe_text(text)
    if report["held"] or report["matched_races"] != 12 or report["matched_runner_rows"] != 147:
        raise ValueError("Funabashi full roster comparison incomplete")
    return [funabashi_row(n,entries[n]) for n in sorted(entries)]


def probe(raw, venue=None):
    """Only a private-input digest comparison receipt, never formal acceptance."""
    from datetime import datetime, timezone, timedelta
    if not raw.startswith(b"%PDF-"):
        raise ValueError("not a PDF")
    observed = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    text = subprocess.run(["pdftotext","-layout","-","-"], input=raw,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=25).stdout.decode("utf8")
    result = probe_text(text) if venue is None else compare_next_probe_text(text, venue)
    print(json.dumps({"status":"NAR_BULLETIN_PROBE", "source_url":PROBE_URL if venue is None else NEXT_PROBE_URLS[venue],
                      "source_sha256":sha(raw), "observed_at":observed,
                      "archive_sha256":ARCHIVE, **result},sort_keys=True),flush=True)
    return not result["held"]


def extract(raw):
    if sha(raw) != PDF:
        raise ValueError("bulletin changed")
    return parse(subprocess.run(["pdftotext","-layout","-","-"], input=raw,
                                stdout=subprocess.PIPE, check=True, timeout=25).stdout.decode("utf8"))

NEXT_PROBE_URLS = {
    "kasamatsu": "https://www.keiba.go.jp/seisekipdf/20261202/23/20261202_kasamatsu.pdf",
    "kanazawa": "https://www.keiba.go.jp/seisekipdf/20261211/22/20261211_kanazawa.pdf",
}



# Exact read-only receipts from run 50054661791.
NEXT_ACCEPT = {
    "kasamatsu": ("笠松", "2026-12-02", "23", "21e83974dbdbca7e95887b29e849b77b8d00b2e525fbe85aeb0a0c3af0ab2184", "2026-12-17T21:38:43+09:00"),
    "kanazawa": ("金沢", "2026-12-11", "22", "44ffb956025adb9135ee275f1b4dbc3b361d4607c65417ea804c862f3f3d6b58", "2026-12-17T21:38:54+09:00"),
}


def next_row(venue, number, entries):
    from decimal import Decimal
    name, date, code, pdf, observed = NEXT_ACCEPT[venue]
    n, expected = NEXT_PROBE_CONFIG[venue][1][number]
    if len(entries) != n or digest_roster(entries) != expected:
        raise ValueError("next roster not reviewed")
    key = f"NAR|{date}|{code}|{number:02d}"
    url = NEXT_PROBE_URLS[venue]
    runners = []
    for num, horse, frame, rank, clock, weight in sorted(entries, key=lambda r:r[3]):
        mark = weight[0] if weight[0] in "★☆◇▲△" else ""
        csv = {"競馬場":name,"競走年月日":date.replace("-",""),"レース番号":str(number),
               "馬番":str(num),"枠番":str(frame),"馬名":horse,"着順":str(rank),
               "タイム":str(clock),"負担重量":mark+format(Decimal(weight[len(mark):]),".1f")}
        runners.append({"horse_number":num,"horse_name":horse,"csv":csv})
    payload = {"race_id":key,"archive_sha256":ARCHIVE,"runners":runners,
               "race":{"頭数":str(n),"競馬場":name,"競走年月日":date.replace("-",""),"レース番号":str(number)},
               "official_result":{"kind":"direct_verified_result","race_id":key,"source_url":url,"sha256":pdf},
               "quality":"official_pdf_csv_crosschecked_result_only"}
    value = json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return [key,date,code,str(number),str(n),url,observed,value,sha(value.encode())]


def extract_next(raw, venue):
    if not raw.startswith(b"%PDF-") or sha(raw) != NEXT_ACCEPT[venue][3]:
        raise ValueError("reviewed next PDF changed")
    header, expected = NEXT_PROBE_CONFIG[venue]
    text = subprocess.run(["pdftotext","-layout","-","-"],input=raw,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          check=True,timeout=25).stdout.decode("utf8")
    report, entries = compare_probe_text(text, expected, header_tokens=header)
    if report["held"] or set(entries) != set(expected):
        raise ValueError("next full roster comparison incomplete")
    rows = [next_row(venue,n,entries[n]) for n in sorted(entries)]
    from result_store import REVIEWED_ROWS, fingerprint, check_result
    for row in rows:
        check_result(row)
        if fingerprint(row) not in REVIEWED_ROWS:
            raise ValueError("next canonical row fingerprint mismatch")
    print(json.dumps({"status":"NAR_NEXT_CANONICAL_VERIFIED","venue":venue,
                      "races":len(rows),"runner_rows":sum(int(r[4]) for r in rows),
                      "writes":0}),flush=True)
    return rows


def fetch(url=URL):
    if url not in (URL, PROBE_URL, *NEXT_PROBE_URLS.values()):
        raise ValueError("source not reviewed")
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
    if "user-agent:" not in robots.lower() or not rules.can_fetch(AGENT, url):
        raise RuntimeError("robots unavailable or disallowed")
    time.sleep(max(10, rules.crawl_delay(AGENT) or 0))
    return get(url, 2000000)


def run(client, raw, pause=4, extractor=None):
    from result_store import REVIEWED_ROWS, check_result, fingerprint, read, save
    rows = (extract if extractor is None else extractor)(raw)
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
        print(json.dumps({"receipt":receipt,"race_id":row[0],"runner_count":int(row[4])}), flush=True)
    print(json.dumps({"status":"NAR_BULLETIN_COMPLETE","writes":added,
                      "matched":len(rows),"runner_rows":sum(int(r[4]) for r in rows)}))


if __name__ == "__main__":
    import os
    verify = sys.argv[1:] in (["verify-kasamatsu"], ["verify-kanazawa"])
    owner_main = (os.getenv("GITHUB_EVENT_NAME") == "push"
                  and os.getenv("GITHUB_REF") == "refs/heads/main"
                  and bool(os.getenv("GITHUB_ACTOR"))
                  and os.getenv("GITHUB_ACTOR") == os.getenv("GITHUB_REPOSITORY_OWNER"))
    owner_pr = (os.getenv("GITHUB_EVENT_NAME") == "pull_request"
                and os.getenv("GITHUB_HEAD_REF") == "ri3/nar-next-accept"
                and bool(os.getenv("GITHUB_ACTOR"))
                and os.getenv("GITHUB_ACTOR") == os.getenv("GITHUB_REPOSITORY_OWNER"))
    if not (owner_main or (verify and owner_pr)):
        raise SystemExit("owner main or read-only owner PR only")
    if sys.argv[1:] not in (["accept"], ["probe-funabashi"], ["accept-funabashi"],
                            ["probe-kasamatsu"], ["probe-kanazawa"], ["accept-kasamatsu"],
                            ["accept-kanazawa"], ["verify-kasamatsu"], ["verify-kanazawa"]):
        raise SystemExit("unknown command")
    if sys.argv[1:] in (["verify-kasamatsu"], ["verify-kanazawa"]):
        venue = sys.argv[1][7:]
        extract_next(fetch(NEXT_PROBE_URLS[venue]), venue)
    elif sys.argv[1:] == ["probe-funabashi"]:
        if not probe(fetch(PROBE_URL)):
            raise SystemExit("review incomplete; no write")
    elif sys.argv[1] in ("probe-kasamatsu", "probe-kanazawa"):
        venue = sys.argv[1][6:]
        if not probe(fetch(NEXT_PROBE_URLS[venue]), venue):
            raise SystemExit("review incomplete; no write")
    else:
        from jra_intake import Ledger
        if sys.argv[1:] == ["accept-funabashi"]:
            run(Ledger(),fetch(PROBE_URL),extractor=extract_funabashi)
        elif sys.argv[1] in ("accept-kasamatsu", "accept-kanazawa"):
            venue = sys.argv[1][7:]
            run(Ledger(), fetch(NEXT_PROBE_URLS[venue]), extractor=lambda raw: extract_next(raw, venue))
        else:
            run(Ledger(),fetch())
