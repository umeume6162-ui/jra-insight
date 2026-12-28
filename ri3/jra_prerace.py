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
    if not started <= completed <= checked_at:
        raise ValueError("RI3_PRERACE_TIME_UNPROVEN")
    # Strict guard with a margin for clock uncertainty and early starts.
    if completed > scheduled_post-timedelta(minutes=2) or checked_at > scheduled_post-timedelta(minutes=2):
        raise ValueError("RI3_TOO_CLOSE_TO_POST")
    return {"race_id":key,"observed_started_at":started.astimezone(TZ).isoformat(),
            "observed_completed_at":completed.astimezone(TZ).isoformat(),
            "scheduled_post_at":post.isoformat(),"checked_at":checked_at.astimezone(TZ).isoformat(),
            "time_gate":"PASS_SCHEDULED_POST_ONLY"}


def shape_probe(reviewed_key=None):
    from jra_source import retrieve_document, SourceRetrievalError
    from lxml import html
    if reviewed_key is not None:
        # Owner-selected one-time probe for the exact held race, using only
        # future URLs discovered by the existing bounded official navigator.
        if reviewed_key != "2026-12-20-CHUKYO-09":
            raise ValueError("RI3_REVIEWED_SHAPE_KEY_NOT_ALLOWED")
        from jra_card_discovery import discover
        try:
            eligible=discover()
            if reviewed_key not in eligible:
                raise ValueError("RI3_REVIEWED_SHAPE_KEY_NOT_PUBLISHED")
            url=eligible[reviewed_key]
            raw=retrieve_document(url)
        except SourceRetrievalError as exc:
            print(json.dumps(exc.diagnostic(),ensure_ascii=False),flush=True)
            raise SystemExit(1) from None
        except (ValueError,RuntimeError,KeyError,TypeError) as exc:
            reason="RI3_REVIEWED_SHAPE_KEY_NOT_PUBLISHED" if str(exc)=="RI3_REVIEWED_SHAPE_KEY_NOT_PUBLISHED" else "RI3_REVIEWED_SHAPE_DISCOVERY_UNVERIFIED"
            print(json.dumps({"status":"RI3_REVIEWED_CARD_SHAPE_HELD",
                              "race_id":reviewed_key,"reason":reason,"writes":0}),flush=True)
            raise ValueError(reason) from None
        try:
            card=parse_card(raw,url)
        except ValueError as exc:
            reason=str(exc)
            if not re.fullmatch(r"RI3_[A-Z_]+",reason):
                reason="RI3_CARD_STRUCTURE_UNVERIFIED"
            print(json.dumps({"status":"RI3_REVIEWED_CARD_SHAPE_HELD",
                              "race_id":reviewed_key,"reason":reason,
                              "usage":"SCHEMA_ONLY_NOT_PRERACE","writes":0,
                              "production_capture_enabled":False}),flush=True)
            raise ValueError(reason) from None
        print(json.dumps({"status":"RI3_REVIEWED_CARD_SHAPE_VERIFIED",
                          "race_id":reviewed_key,"runner_count":len(card["runners"]),
                          "usage":"SCHEMA_ONLY_NOT_PRERACE","writes":0,
                          "production_capture_enabled":False}),flush=True)
        return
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


def frame_label(cell):
    """Accept explicit matching labels only, including nested image layouts."""
    from unicodedata import normalize
    candidates = [cell.text_content(), *cell.xpath(".//img/@alt"), *cell.xpath(".//img/@title"),
                  *cell.xpath(".//@aria-label"), *cell.xpath("./@aria-label")]
    labels = set()
    for raw in candidates:
        label = re.sub(r"\s+", "", normalize("NFKC",raw))
        # Official JRA racecards use image alt text such as "枠1白".
        # https://www.jra.go.jp/kouza/yougo/c10040_list.html
        colors = "白黒赤青黄緑橙桃"
        match = re.fullmatch(r"(?:枠番?|第)?([1-8])(?:枠(?:目)?)?([白黒赤青黄緑橙桃])?",label)
        if match:
            number=int(match[1])
            if match[2] and colors[number-1]!=match[2]:
                raise ValueError("RI3_CARD_FRAME_COLOR_MISMATCH")
            labels.add(number)
    if len(labels)!=1:
        # No name, runner statistics, raw markup or URLs in diagnostics.
        def safe_label(raw):
            v=normalize("NFKC",raw).strip()
            return v if re.fullmatch(r"[0-9枠番第目白黒赤青黄緑橙桃\s]{1,24}",v) else ("EMPTY" if not v else "OTHER")
        images=cell.xpath(".//img")
        print(json.dumps({"status":"RI3_CARD_FRAME_LAYOUT",
                          "explicit_labels":[safe_label(v) for v in candidates],
                          "img_count":len(images),
                          "image_src_basename":[
                              re.sub(r"[^A-Za-z0-9_.-]","",urlsplit(i.get("src","")).path.rsplit("/",1)[-1])[:60]
                              for i in images],
                          "classes":cell.get("class","").split(),
                          "rowspan":cell.get("rowspan","1")},ensure_ascii=False),flush=True)
        raise ValueError("RI3_CARD_FRAME")
    return labels.pop()


class CardNumberingPending(ValueError):
    """A recognized horse table has no assigned horse numbers."""


def parse_card(document, url, *, before_runners=None):
    """Extract one complete card; an optional caller gate runs after identity/post validation."""
    from lxml import html
    from unicodedata import normalize
    from jra_source import nodes, one, value, profile_id
    key = card_identity(url)
    root = html.fromstring(document)
    def clean(v):
        return " ".join(normalize("NFKC", v).split())
    def field(parent, tag, cls):
        return clean(value(one(nodes(parent, tag, cls))))
    header = one(nodes(root, "div", "race_header"))
    date_text = field(header, "*", "date")
    day = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日\([^)]+\)\s*(\d+)回(\D+?)(\d+)日", date_text)
    number = one(nodes(header,"div","race_number"))
    race_text = clean(number.xpath("string(./img/@alt)") or value(number))
    rn = re.fullmatch(r"(\d+)(?:レース|R)",race_text)
    if not day or not rn:
        raise ValueError("RI3_CARD_HEADER_IDENTITY")
    from jra_source import TRACKS as track_names
    track = day[5].strip()
    if track not in track_names:
        raise ValueError("RI3_CARD_VENUE")
    event = date(int(day[1]),int(day[2]),int(day[3]))
    race = int(rn[1])
    expected=f"{event.isoformat()}-{track_names[track]}-{race:02d}"
    token=parse_qs(urlsplit(url).query)["CNAME"][0][9:-3]
    track_code=tuple(track_names).index(track)+1
    if key!=expected or token!=f"{track_code:02d}{event.year:04d}{int(day[4]):02d}{int(day[6]):02d}{race:02d}{event:%Y%m%d}":
        raise ValueError("RI3_CARD_URL_PAGE_MISMATCH")
    post_text=field(header,"*","time")
    t=re.fullmatch(r"(?:発走時刻\s*[:：]?\s*)?(\d{1,2})(?:時|:)(\d{2})(?:分)?",post_text)
    if not t:
        raise ValueError("RI3_CARD_POST_TIME")
    post=datetime(event.year,event.month,event.day,int(t[1]),int(t[2]),tzinfo=TZ)
    # A capture can reject a closed observation window before inspecting runner
    # tables that may already reflect race-day changes. No runner is accepted here.
    if before_runners is not None:
        before_runners(post)
    course=field(header,"*","course")
    race_name=field(header,"*","race_name")
    if not course or not race_name:
        raise ValueError("RI3_CARD_RACE_METADATA")
    def direct_cells(row, cls):
        return [cell for cell in row.xpath("./td") if cls in (cell.get("class") or "").split()]
    tables=[table for table in root.xpath("//table")
            if any(direct_cells(row,"horse") for row in table.xpath("./tbody/tr | ./tr"))]
    if len(tables)!=1:
        # Report bounded structure only. Do not emit text, IDs, URLs, markup or odds.
        # Distinguish duplicate-looking layouts from partial or unrelated tables
        # without changing the acceptance rule.
        shapes=[]
        # Fixed labels only: enough to distinguish a current numbered entry
        # table from a past-performance or history table without exposing text.
        header_tokens={"馬番":"HORSE_NUMBER","枠番":"FRAME","馬名":"HORSE_NAME",
                       "性齢":"SEX_AGE","騎手":"JOCKEY","斤量":"WEIGHT",
                       "負担重量":"WEIGHT","着順":"FINISH","タイム":"TIME",
                       "開催日":"RACE_DATE","年月日":"RACE_DATE","年":"YEAR",
                       "単勝人気":"POPULARITY","単勝オッズ":"ODDS",
                       "優勝馬":"WINNER","勝馬":"WINNER","調教師":"TRAINER"}
        heading_tokens={"出馬表":"CARD","出走馬":"ENTRIES","出走馬情報":"ENTRIES",
                        "過去の成績":"HISTORY","過去5年":"HISTORY",
                        "過去5年の成績":"HISTORY","過去5年の結果":"HISTORY",
                        "過去5年間の成績":"HISTORY","過去のレース結果":"HISTORY",
                        "過去の結果":"HISTORY"}
        known_classes={"race_table","result_table","racecard","race_card",
                       "shutuba","data_table","entry","past","history",
                       "previous","result","race_result","horse_list","racecard_table"}
        for candidate in tables[:12]:
            rows=[r for r in candidate.xpath("./tbody/tr | ./tr") if r.xpath("./td")]
            horse_rows=[r for r in rows if direct_cells(r,"horse")]
            nums=[clean(value(c)) for r in horse_rows for c in direct_cells(r,"num")]
            numeric=[int(n) for n in nums if re.fullmatch(r"[0-9]{1,2}",n)]
            headings=candidate.xpath("./caption | preceding-sibling::*[1] | ../preceding-sibling::*[1]")
            cells=candidate.xpath("./thead/tr/th | ./thead/tr/td | ./tr/th | ./tbody/tr/th")
            header_roles=sorted({role for cell in cells for label,role in header_tokens.items()
                                 if clean(value(cell))==label})
            heading_roles=sorted({role for node in headings for label,role in heading_tokens.items()
                                  if clean(value(node))==label})
            class_roles=sorted({c.lower() for node in [candidate,candidate.getparent()]
                                if node is not None for c in (node.get("class") or "").split()
                                if c.lower() in known_classes})
            shapes.append({"header_roles":header_roles,"heading_roles":heading_roles,
                           "table_class_roles":class_roles,
                           "frame_cell_rows":sum(bool(direct_cells(r,"waku")) for r in horse_rows),
                           "jockey_cell_rows":sum(bool(direct_cells(r,"jockey")) for r in horse_rows),
                           "data_rows":len(rows),"horse_rows":len(horse_rows),
                           "number_cells":len(nums),"numeric_cells":len(numeric),
                           "unique_numbers":len(set(numeric)),
                           "contiguous_from_one":bool(numeric) and sorted(numeric)==list(range(1,len(numeric)+1)),
                           "direct_profile_link_rows":sum(bool(r.xpath("./td[contains(concat(' ',normalize-space(@class),' '),' horse ')]//a[@href]")) for r in horse_rows),
                           "nested_table_count":len(candidate.xpath(".//table"))})
        print(json.dumps({"status":"RI3_CARD_RUNNER_TABLE_SHAPE","race_id":key,
                          "table_count":len(tables),"shown_candidates":len(shapes),
                          "candidate_shapes":shapes},ensure_ascii=False),flush=True)
        # Live reviewed evidence (2026-12-20 CHUKYO-09, job 155744056743):
        # Corrected read-only job 155744839471 verified all 16 card runners;
        # owner approved one bounded acceptance before the next scheduled run.
        # a numbered current CARD and an explicitly headed HISTORY table of
        # five past entries. Owner-approved acceptance job 155745858978
        # also observed the same explicit roles in three four-row history tables.
        # 2026-12-27 repeated scheduled diagnostics (run 52101399099,
        # job 161103026812) also show explicitly headed one-row HISTORY
        # sections beside complete 16- and 12-runner cards. A history
        # section may have fewer than five observations. Its semantic
        # heading, columns, direct links and absence of current-card
        # numbering/frame cells are mandatory, never row count or order alone.
        # Continue through the unchanged complete-card validator below.
        def current_card_structure(v):
            return (v["heading_roles"]==["CARD"]
                    and "HORSE_NUMBER" in v["header_roles"]
                    and 1<=v["horse_rows"]<=18
                    and v["data_rows"]==v["horse_rows"]==v["number_cells"]==v["direct_profile_link_rows"]==v["jockey_cell_rows"]
                    and v["frame_cell_rows"]>0
                    and v["nested_table_count"]==0)
        def current_card_shape(v):
            return (current_card_structure(v)
                    and v["horse_rows"]==v["numeric_cells"]==v["unique_numbers"]
                    and v["contiguous_from_one"])
        def reviewed_history_shape(v):
            return (v["heading_roles"]==["HISTORY"]
                    and {"HORSE_NAME","TIME"}.issubset(v["header_roles"])
                    and "HORSE_NUMBER" not in v["header_roles"]
                    and v["data_rows"]==v["horse_rows"]==v["direct_profile_link_rows"]
                    and 1<=v["horse_rows"]<=5
                    and v["number_cells"]==v["frame_cell_rows"]==v["nested_table_count"]==0)
        current_indexes=[i for i,v in enumerate(shapes) if current_card_shape(v)]
        history_indexes=[i for i,v in enumerate(shapes) if reviewed_history_shape(v)]
        # A uniquely identified CARD with a missing/non-numeric number is
        # still incomplete, not an ambiguous table. Diagnose without accepting
        # it, assigning a number, or using the numbering-pending fallback.
        structural_indexes=[i for i,v in enumerate(shapes) if current_card_structure(v)]
        if (len(tables)==2 and len(structural_indexes)==1 and len(history_indexes)==1
            and structural_indexes[0]!=history_indexes[0]):
            v=shapes[structural_indexes[0]]
            if v["numeric_cells"]<v["number_cells"]:
                raise ValueError("RI3_CARD_NUMBERING_PARTIAL")
        if (len(tables)!=2 or len(current_indexes)!=1 or len(history_indexes)!=1
            or current_indexes[0]==history_indexes[0]):
            raise ValueError("RI3_CARD_RUNNER_TABLE_ABSENT" if not tables else "RI3_CARD_RUNNER_TABLE_MULTIPLE")
        table=tables[current_indexes[0]]
        print(json.dumps({"status":"RI3_CARD_EXPLICIT_HISTORY_TABLE_EXCLUDED","race_id":key,
                          "current_rows":shapes[current_indexes[0]]["horse_rows"],
                          "history_rows":shapes[history_indexes[0]]["horse_rows"]},
                         ensure_ascii=False),flush=True)
    else:
        table=tables[0]
    number_cells=[cell for row in table.xpath("./tbody/tr | ./tr") for cell in direct_cells(row,"num")]
    if not number_cells or all(clean(value(c)) in ("", "-", "―", "ー") for c in number_cells):
        raise CardNumberingPending("RI3_CARD_NUMBERING_NOT_PRESENT")
    if any(not re.fullmatch(r"\d+",clean(value(c))) for c in number_cells):
        raise ValueError("RI3_CARD_NUMBERING_PARTIAL")
    runners=[]
    frame=None
    frame_remaining=0
    for row in table.xpath("./tbody/tr | ./tr"):
        if not row.xpath("./td"):
            continue
        number_cells=direct_cells(row,"num")
        if not number_cells:
            raise ValueError("RI3_CARD_UNRECOGNIZED_ROW")
        horse_no=int(clean(value(one(number_cells))))
        frame_cells=nodes(row,"td","waku")
        if frame_cells:
            if frame_remaining:
                raise ValueError("RI3_CARD_FRAME_SPAN_OVERLAP")
            cell=one(frame_cells)
            try:
                frame=frame_label(cell)
            except ValueError:
                frame=None
            frame_remaining=int(cell.get("rowspan","1"))
        if frame_remaining<1:
            frame=None
        else:
            frame_remaining-=1
        horse=one(direct_cells(row,"horse"))
        links=[]
        for anchor in horse.xpath(".//a[@href]"):
            try:
                ident=profile_id(url,anchor)
            except ValueError:
                continue
            links.append((ident,clean(value(anchor))))
        horse_id,horse_name=one(links)
        jockey=" ".join(clean(value(cell)) for cell in nodes(row,"td","jockey"))
        if not horse_name:
            raise ValueError("RI3_CARD_RUNNER_INCOMPLETE")
        # Preserve source text without inventing parsed weights, odds or trainer.
        past={}
        for i in range(1,5):
            cells=nodes(row,"td",f"p{i}")
            if cells:
                past[str(i)]=" ".join(clean(value(cell)) for cell in cells)
        runners.append({"horse_number":horse_no,"frame":frame,"horse_id":horse_id,
                        "horse_name":horse_name,"horse_cell_text":clean(value(horse)),
                        "horse_cell_text_segments":[clean(t) for t in horse.xpath(".//text()") if clean(t)],
                        "jockey_cell_text":jockey,"past_runs_text":past})
    if (frame_remaining or not 1<=len(runners)<=18
        or sorted(r["horse_number"] for r in runners)!=list(range(1,len(runners)+1))
        or len({r["horse_id"] for r in runners})!=len(runners)):
        raise ValueError("RI3_CARD_INCOMPLETE_OR_DUPLICATE")
    return {"race_id":key,"track":track,"race_name":race_name,"course_text":course,
            "scheduled_post":post.isoformat(),"source_url":url,
            "document_sha256":hashlib.sha256(document.encode()).hexdigest(),
            "runners":sorted(runners,key=lambda r:r["horse_number"])}


def parser_probe():
    """Past card validation only; no storage or future timing claim."""
    from jra_source import retrieve_document
    raw=retrieve_document(SAMPLE)
    try:
        card=parse_card(raw,SAMPLE)
    except ValueError as exc:
        reason=str(exc)
        if not re.fullmatch(r"RI3_[A-Z_]+",reason):
            reason="RI3_CARD_STRUCTURE_UNVERIFIED"
        print(json.dumps({"status":"RI3_CARD_PARSER_HELD","reason":reason,
                          "writes":0,"production_capture_enabled":False}),flush=True)
        raise
    print(json.dumps({"status":"RI3_CARD_PARSER_VERIFIED","race_id":card["race_id"],
                      "runner_count":len(card["runners"]),"unique_horse_ids":len({r["horse_id"] for r in card["runners"]}),
                      "scheduled_post":card["scheduled_post"],"document_sha256":card["document_sha256"],
                      "usage":"SCHEMA_ONLY_NOT_PRERACE","writes":0,"production_capture_enabled":False},
                     ensure_ascii=False),flush=True)


def parser_self_test():
    header = """<div class="race_header"><div class="date">2026年12月12日（土曜） 5回中山3日</div>
    <div class="race_number"><img alt="12レース"></div><div class="time">発走時刻：16時00分</div>
    <div class="course">コース：1600メートル（芝）</div><div class="race_name">テスト</div></div>"""
    row1 = """<tr><td class="waku" rowspan="2"><img alt="枠1"></td><td class="num">1</td>
    <td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud102024100001/AA">試験馬1</a></td>
    <td class="jockey">試験騎手 55.0</td><td class="p1">過去走</td></tr>"""
    row2 = """<tr><td class="num">2</td><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud102024100002/AA">試験馬2</a></td>
    <td class="jockey">試験騎手 56.0</td><td class="p1">過去走</td></tr>"""
    sample=header+"<table><tbody>"+row1+row2+"</tbody></table>"
    card=parse_card(sample,SAMPLE)
    assert card["race_id"]=="2026-12-12-NAKAYAMA-12" and len(card["runners"])==2
    assert card["runners"][1]["frame"]==1
    segmented=sample.replace("試験馬1</a>", "試験馬1</a><div>試験馬主</div><div>試験牧場</div><div>試験調教師(美浦)</div>")
    runner=parse_card(segmented,SAMPLE)["runners"][0]
    assert runner["horse_cell_text_segments"]==["試験馬1","試験馬主","試験牧場","試験調教師(美浦)"]
    assert runner["horse_cell_text"]=="試験馬1試験馬主試験牧場試験調教師(美浦)"
    wrapped=header+"<table><tr><td>"+sample[len(header):]+"</td></tr></table>"
    assert parse_card(wrapped,SAMPLE)["runners"]==card["runners"]
    for bad in (sample.replace("2024100002","2024100001"),
                sample.replace(">2</td>",">3</td>"),
                sample.replace("5回中山3日","5回東京3日")):
        try:
            parse_card(bad,SAMPLE)
        except ValueError:
            continue
        raise AssertionError("bad card accepted")
    for unnumbered in (sample.replace('<td class="num">1</td>','').replace('<td class="num">2</td>',''),
                       sample.replace('<td class="num">1</td>','<td class="num"></td>').replace('<td class="num">2</td>','<td class="num"></td>')):
        try:
            parse_card(unnumbered,SAMPLE)
        except CardNumberingPending:
            pass
        else:
            raise AssertionError("unnumbered card accepted")
    try:
        parse_card(sample.replace('<td class="num">2</td>','<td class="num"></td>'),SAMPLE)
    except ValueError as exc:
        assert type(exc) is ValueError and str(exc)=="RI3_CARD_NUMBERING_PARTIAL"
    else:
        raise AssertionError("partially numbered card accepted")
    nested=sample.replace('<img alt="枠1">','<span><img alt="1枠"></span>')
    assert parse_card(nested,SAMPLE)["runners"][0]["frame"]==1
    for bad_frame in ('<span><img alt="枠1"><img alt="枠2"></span>','<span><img alt=""></span>'):
        assert parse_card(sample.replace('<img alt="枠1">',bad_frame),SAMPLE)["runners"][0]["frame"] is None
    assert parse_card(sample.replace('rowspan="2"','rowspan="1"'),SAMPLE)["runners"][1]["frame"] is None
    for n,color in enumerate("白黒赤青黄緑橙桃",1):
        from lxml import html
        cell=html.fromstring(f'<td class="waku"><img alt="枠{n}{color}" src="/example/{n}.png"></td>')
        assert frame_label(cell)==n
    assert parse_card(sample.replace('<img alt="枠1">','<img alt="枠1白" src="/example/1.png">'),SAMPLE)["runners"][0]["frame"]==1
    for wrong in ('枠1黒','枠8白'):
        try:
            frame_label(html.fromstring(f'<td class="waku"><img alt="{wrong}"></td>'))
        except ValueError:
            continue
        raise AssertionError("conflicting JRA frame number and color accepted")
    for invalid,reason in (("<div>"+header+"</div>","RI3_CARD_RUNNER_TABLE_ABSENT"),
                           (sample+"<table>"+row1+"</table>","RI3_CARD_RUNNER_TABLE_MULTIPLE")):
        try:
            parse_card(invalid,SAMPLE)
        except ValueError as exc:
            assert str(exc)==reason
        else:
            raise AssertionError("ambiguous table accepted")
    # Ambiguity diagnostics are structural only; both candidates remain held.
    import contextlib
    import io
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        try:
            parse_card(sample+"<table>"+row1+"</table>",SAMPLE)
        except ValueError as exc:
            assert str(exc)=="RI3_CARD_RUNNER_TABLE_MULTIPLE"
        else:
            raise AssertionError("ambiguous card accepted")
    report=json.loads(capture.getvalue())
    assert report["status"]=="RI3_CARD_RUNNER_TABLE_SHAPE"
    assert report["table_count"]==2 and report["shown_candidates"]==2
    assert [v["horse_rows"] for v in report["candidate_shapes"]]==[2,1]
    assert [v["numeric_cells"] for v in report["candidate_shapes"]]==[2,1]
    assert all(v["contiguous_from_one"] for v in report["candidate_shapes"])
    assert "試験馬" not in capture.getvalue() and "2024100001" not in capture.getvalue()
    assert "accessU" not in capture.getvalue() and "試験騎手" not in capture.getvalue()
    # Only a complete explicit CARD + bounded, explicit HISTORY shape may resolve.
    # Model the observed semantic headings and columns, not horse identities.
    historical_row=row1.replace('<td class="num">1</td>','').replace('<td class="waku" rowspan="2"><img alt="枠1"></td>','')
    historical='<h3>過去5年の成績</h3><table class="history unknown-secret"><thead><tr><th>年</th><th>着順</th><th>馬名</th><th>タイム</th></tr></thead><tbody>'+historical_row*5+'</tbody></table>'
    current=sample.replace('<table>','<h3>出馬表</h3><table class="race_table"><thead><tr><th>枠番</th><th>馬番</th><th>馬名</th></tr></thead>')
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        assert parse_card(current+historical,SAMPLE)["runners"]==card["runners"]
    records=[json.loads(line) for line in capture.getvalue().splitlines()]
    roles=records[0]["candidate_shapes"]
    assert roles[0]["header_roles"]==["FRAME","HORSE_NAME","HORSE_NUMBER"]
    assert roles[0]["heading_roles"]==["CARD"]
    assert roles[0]["table_class_roles"]==["race_table"]
    assert roles[1]["header_roles"]==["FINISH","HORSE_NAME","TIME","YEAR"]
    assert roles[1]["heading_roles"]==["HISTORY"]
    assert roles[1]["table_class_roles"]==["history"]
    assert roles[1]["number_cells"]==0 and "unknown-secret" not in capture.getvalue()
    assert "試験馬" not in capture.getvalue() and "2024100001" not in capture.getvalue()
    assert records[1]["status"]=="RI3_CARD_EXPLICIT_HISTORY_TABLE_EXCLUDED"
    for count in (1,2,3,4,5):
        with contextlib.redirect_stdout(io.StringIO()):
            assert parse_card(current+historical.replace(historical_row*5,historical_row*count),SAMPLE)["runners"]==card["runners"]
    # Reproduce the reviewed 12/27 structural counts with synthetic identities.
    for count in (12,16):
        rows=[]
        for n in range(1,count+1):
            rows.append(row2.replace('>2</td>',f'>{n}</td>')
                        .replace('2024100002',f'202410{n:04d}')
                        .replace('試験馬2',f'試験馬{n}')
                        .replace('<tr>','<tr><td class="waku"><img alt="枠1"></td>'))
        full=current.replace(row1+row2,''.join(rows)).replace("<th>枠番</th>","").replace("<th>馬名</th>","")
        one_history=historical.replace(historical_row*5,historical_row).replace("<th>年</th>","").replace("<th>着順</th>","")
        with contextlib.redirect_stdout(io.StringIO()):
            parsed=parse_card(full+one_history,SAMPLE)
            assert [r["horse_number"] for r in parsed["runners"]]==list(range(1,count+1))
            assert len({r["horse_id"] for r in parsed["runners"]})==count
    # 12/27 Nakayama 9 has one nonnumeric horse number. Never infer it
    # from adjacent rows or from the history table.
    rows=[]
    for n in range(1,15):
        rows.append(row2.replace('>2</td>',f'>{n}</td>')
                    .replace('2024100002',f'202410{n:04d}')
                    .replace('試験馬2',f'試験馬{n}')
                    .replace('<tr>','<tr><td class="waku"><img alt="枠1"></td>'))
    fourteen=current.replace(row1+row2,''.join(rows))
    for missing in ("", "-", "未定"):
        partial=fourteen.replace('class="num">7<',f'class="num">{missing}<')
        for candidate in (partial+historical,header+historical+partial[len(header):]):
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    parse_card(candidate,SAMPLE)
                except ValueError as exc:
                    assert type(exc) is ValueError and str(exc)=="RI3_CARD_NUMBERING_PARTIAL"
                else:
                    raise AssertionError("partially numbered multiple table accepted")
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                parse_card(partial+historical.replace("過去5年の成績","別表"),SAMPLE)
            except ValueError as exc:
                assert str(exc)=="RI3_CARD_RUNNER_TABLE_MULTIPLE"
            else:
                raise AssertionError("unknown history structure accepted")
    with contextlib.redirect_stdout(io.StringIO()):
        assert len(parse_card(fourteen+historical,SAMPLE)["runners"])==14
    reversed_tables=header+historical+current[len(header):]
    with contextlib.redirect_stdout(io.StringIO()):
        assert parse_card(reversed_tables,SAMPLE)["runners"]==card["runners"]
    # The explicit role, all structure gates, exactly two tables and original
    # runner validation are mandatory; these cases must all remain held.
    variants=[
        current+historical.replace("過去5年の成績","別表"),
        current.replace("出馬表","別表")+historical,
        current+historical.replace("<th>タイム</th>","<th>別項目</th>"),
        current+historical.replace("<th>年</th>","<th>馬番</th>"),
        current+historical.replace(historical_row*5,historical_row).replace("過去5年の成績","別表"),
        current+current[len(header):],
        current+historical.replace(historical_row*5,historical_row*6),
        current+historical.replace(historical_row,historical_row.replace('<td class="horse">','<td class="num">1</td><td class="horse">'),1),
        current+historical+historical,
        current.replace(">2</td>",">3</td>")+historical,
        current.replace("2024100002","2024100001")+historical,
    ]
    for invalid in variants:
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                parse_card(invalid,SAMPLE)
            except ValueError:
                pass
            else:
                raise AssertionError("unverified multiple tables accepted")
    try:
        shape_probe("2026-12-20-CHUKYO-01")
    except ValueError as exc:
        assert str(exc)=="RI3_REVIEWED_SHAPE_KEY_NOT_ALLOWED"
    else:
        raise AssertionError("unreviewed diagnostic target accepted")
    from unittest.mock import patch
    with patch("jra_card_discovery.discover",return_value={}), patch("jra_source.retrieve_document") as get:
        try:
            shape_probe("2026-12-20-CHUKYO-09")
        except ValueError as exc:
            assert str(exc)=="RI3_REVIEWED_SHAPE_KEY_NOT_PUBLISHED"
        else:
            raise AssertionError("unpublished reviewed card retrieved")
        get.assert_not_called()
    print("RI3_CARD_TABLE_DIAGNOSTICS_SELF_TEST_OK")
    optional=sample.replace('<td class="jockey">試験騎手 55.0</td>', "").replace('<td class="p1">過去走</td>', '<td class="p1">過去走</td><td class="p1">補足</td>')
    assert parse_card(optional,SAMPLE)["runners"][0]["jockey_cell_text"]==""
    assert parse_card(optional,SAMPLE)["runners"][0]["past_runs_text"]["1"]=="過去走 補足"
    print("RI3_CARD_PARSER_SELF_TEST_OK")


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
    for checked, observed, reason in (
            (p,finish,"RI3_TOO_CLOSE_TO_POST"),
            (p+timedelta(minutes=1),p,"RI3_TOO_CLOSE_TO_POST"),
            (p,p+timedelta(seconds=1),"RI3_PRERACE_TIME_UNPROVEN")):
        try:
            time_gate(SAMPLE,expected_key=key,started=start,completed=observed,
                      scheduled_post=p,checked_at=checked)
        except ValueError as exc:
            assert str(exc)==reason
        else:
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
    p.add_argument("mode",choices=["self-test","shape-probe","parser-probe"])
    p.add_argument("--reviewed-key")
    args=p.parse_args()
    if args.reviewed_key is not None and args.mode!="shape-probe":
        p.error("--reviewed-key requires shape-probe")
    if args.mode=="self-test":
        self_test()
        parser_self_test()
    elif args.mode=="parser-probe":
        parser_probe()
    else:
        shape_probe(args.reviewed_key)

