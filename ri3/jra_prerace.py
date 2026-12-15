"""RI3 prerace source boundary. A past card is never a prerace observation.

The explicit shape probe reads one published example without saving horse data.
A production capture adapter must pass the timestamp gate before persistence.
"""
import hashlib
import json
import re
from datetime import datetime, date, timedelta
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tokyo")
SAMPLE = "https://www.jra.go.jp/JRADB/accessD.html?CNAME=pw01dde1006202605031220261212%2F1D"
TRACKS = ("SAPPORO","HAKODATE","FUKUSHIMA","NIIGATA","TOKYO",
          "NAKAYAMA","CHUKYO","KYOTO","HANSHIN","KOKURA")


def card_identity(url):
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    if (parts.scheme != "https" or parts.netloc != "www.jra.go.jp"
        or parts.path != "/JRADB/accessD.html" or parts.fragment
        or set(query) != {"CNAME"} or len(query["CNAME"]) != 1):
        raise ValueError("RI3_INVALID_CARD_URL")
    match = re.fullmatch(r"pw01dde(?:01|10)(\d{2})(\d{4})(\d{2})(\d{2})(\d{2})(\d{8})/[0-9A-Fa-f]{2}",query["CNAME"][0])
    if not match:
        raise ValueError("RI3_INVALID_CARD_TOKEN")
    venue,year,meeting,day,race,stamp = match.groups()
    d = date.fromisoformat(stamp[:4]+"-"+stamp[4:6]+"-"+stamp[6:])
    if str(d.year)!=year or not 1<=int(venue)<=10 or not 1<=int(race)<=12:
        raise ValueError("RI3_INVALID_CARD_IDENTITY")
    return f"{d.isoformat()}-{TRACKS[int(venue)-1]}-{race}"


def time_gate(url, *, expected_key, started, completed, scheduled_post, checked_at):
    """Validate actual observation interval; not a source of timing evidence."""
    key=card_identity(url)
    if key!=expected_key:
        raise ValueError("RI3_CARD_IDENTITY_MISMATCH")
    values = [started,completed,scheduled_post,checked_at]
    if any(v.tzinfo is None or v.utcoffset() is None for v in values):
        raise ValueError("RI3_TIMEZONE_REQUIRED")
    post = scheduled_post.astimezone(TZ)
    if post.date().isoformat()!=key[:10]:
        raise ValueError("RI3_POST_DATE_MISMATCH")
    if not started <= completed <= checked_at < scheduled_post:
        raise ValueError("RI3_PRERACE_TIME_UNPROVEN")
    # Strict guard with a margin for clock uncertainty and early starts.
    if completed > scheduled_post-timedelta(minutes=2) or checked_at > scheduled_post-timedelta(minutes=2):
        raise ValueError("RI3_TOO_CLOSE_TO_POST")
    return {"race_id":key,"observed_started_at":started.astimezone(TZ).isoformat(),
            "observed_completed_at":completed.astimezone(TZ).isoformat(),
            "scheduled_post_at":post.isoformat(),"checked_at":checked_at.astimezone(TZ).isoformat(),
            "time_gate":"PASS_SCHEDULED_POST_ONLY"}


def shape_probe():
    from jra_source import retrieve_document, SourceRetrievalError
    from lxml import html
    key=card_identity(SAMPLE)
    try:
        raw=retrieve_document(SAMPLE)
        root=html.fromstring(raw)
        # Only structural facts, not names, times, odds or runner records.
        tables=root.xpath("//table")
        def classes(nodes):
            return sorted({c for node in nodes for c in (node.get("class") or "").split()
                           if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}",c)})[:100]
        print(json.dumps({"status":"RI3_CARD_SHAPE_OBSERVED","sample_key":key,
                          "usage":"SCHEMA_ONLY_NOT_PRERACE","table_count":len(tables),
                          "table_classes":classes(tables),"row_classes":classes(root.xpath("//table//tr")),
                          "cell_classes":classes(root.xpath("//table//td")),
                          "header_classes":classes(root.xpath("//div[contains(@class,'race_header')]//*")),
                          "decoded_text_sha256":hashlib.sha256(raw.encode()).hexdigest(),
                          "saved_races":0,"writes":0,"production_capture_enabled":False},ensure_ascii=False))
    except (SourceRetrievalError,ValueError) as exc:
        print(json.dumps({"status":"RI3_CARD_SHAPE_HELD","error_type":type(exc).__name__,
                          "writes":0,"production_capture_enabled":False}))
        raise


def self_test():
    key="2026-12-12-NAKAYAMA-12"
    assert card_identity(SAMPLE)==key
    p=datetime(2026,12,12,16,0,tzinfo=TZ)
    start=p-timedelta(minutes=10)
    finish=p-timedelta(minutes=9)
    check=p-timedelta(minutes=8)
    assert time_gate(SAMPLE,expected_key=key,started=start,completed=finish,scheduled_post=p,checked_at=check)["time_gate"]=="PASS_SCHEDULED_POST_ONLY"
    for changes in ({"checked_at":p},{"completed":p+timedelta(seconds=1)},
                    {"started":finish+timedelta(seconds=1)},{"checked_at":p-timedelta(seconds=10)},
                    {"scheduled_post":p+timedelta(days=1)},{"started":start.replace(tzinfo=None)},
                    {"expected_key":"2026-12-12-NAKAYAMA-11"}):
        args={"expected_key":key,"started":start,"completed":finish,"scheduled_post":p,"checked_at":check}
        args.update(changes)
        try:
            time_gate(SAMPLE,**args)
        except ValueError:
            continue
        raise AssertionError("invalid timing accepted")
    for invalid in (SAMPLE.replace("www.jra.go.jp","example.test"),SAMPLE+"&x=1",SAMPLE.replace("accessD","accessS")):
        try:
            card_identity(invalid)
        except ValueError:
            continue
        raise AssertionError("invalid source accepted")
    print("RI3_PRERACE_TIME_GATE_SELF_TEST_OK")


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","shape-probe"])
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        shape_probe()
