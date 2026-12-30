"""Retrieve and normalize one official JRA result for private intake."""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from unicodedata import normalize
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo


HOST = "www.jra.go.jp"
MOBILE_HOST = "app.jra.jp"
AGENT = "JRA-INSIGHT-Research/1.0"
TRACKS = dict(zip(
    ("札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"),
    ("SAPPORO", "HAKODATE", "FUKUSHIMA", "NIIGATA", "TOKYO", "NAKAYAMA",
     "CHUKYO", "KYOTO", "HANSHIN", "KOKURA"),
))
NONSTARTERS = ("取消", "除外", "出走取消", "競走除外")


class SourceRetrievalError(ValueError):
    """The official source could not be read under its access policy."""

    PHASES = frozenset(("ROBOTS", "RESULT", "UNKNOWN"))
    REASONS = frozenset(("HTTP", "TRANSPORT", "RETRY_EXHAUSTED", "LIMIT",
                         "INVALID_POLICY", "DISALLOWED", "ENCODING", "UNKNOWN"))

    def __init__(self, message, *, phase="UNKNOWN", reason="UNKNOWN", http_status=None):
        super().__init__(message)
        self.phase = phase if phase in self.PHASES else "UNKNOWN"
        self.reason = reason if reason in self.REASONS else "UNKNOWN"
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None

    def diagnostic(self):
        """Only fixed codes and a validated HTTP status; never raw exception data."""
        event = {"status": "RI3_SOURCE_STOP", "source_phase": self.phase,
                 "reason": self.reason, "no_bypass": True}
        if self.http_status is not None:
            event["http_status"] = self.http_status
        return event


def validate_past_result_write(race_id, *, today=None):
    """Require one complete race ID from a past JST date before writing."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[A-Z]+-(0[1-9]|1[0-2])", race_id):
        raise ValueError("Invalid JRA race ID")
    if today is None:
        today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    if date.fromisoformat(race_id[:10]) >= today:
        raise ValueError("Only a past JST race date can be saved")


def result_url(url, *, mobile=False):
    host = MOBILE_HOST if mobile else HOST
    prefix = "sw01sde" if mobile else "pw01sde"
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if (parts.scheme != "https" or parts.netloc != host or parts.fragment
            or parts.path != "/JRADB/accessS.html" or set(query) != {"CNAME"}
            or len(query["CNAME"]) != 1
            or not re.fullmatch(rf"{prefix}[0-9]{{22}}/[A-Fa-f0-9]{{2}}", query["CNAME"][0])):
        raise ValueError("Expected a single official JRA result URL")
    return query["CNAME"][0]


def result_race_token(url, *, mobile=False):
    """Return the validated race identifier, excluding the route and checksum."""
    return result_url(url, mobile=mobile)[9:-3]


def validate_result_pair(url, mobile_url=None):
    token = result_race_token(url)
    if mobile_url and result_race_token(mobile_url, mobile=True) != token:
        raise ValueError("JRA mobile result URL refers to a different race")
    return token


def retrieve_result(url, *, mobile=False):
    result_url(url, mobile=mobile)
    return retrieve_document(url)


def retrieve_document(url, *, result_list_code=None, _robots_cache=None):
    import requests

    host = urlsplit(url).netloc

    def read(session, target, limit):
        from time import sleep

        stage = "robots policy" if urlsplit(target).path == "/robots.txt" else "result page"
        phase = "ROBOTS" if stage == "robots policy" else "RESULT"
        fetch = session.get
        fields = {}
        if stage != "robots policy" and result_list_code is not None:
            fetch = session.post
            fields = {"data": {"CNAME": result_list_code}}
        # Retry only transient result-page failures. A failed robots check is
        # always terminal; do not retry access restrictions or redirects.
        attempts = 1 if stage == "robots policy" else 3
        for attempt in range(attempts):
            try:
                with fetch(target, allow_redirects=False, timeout=(10, 20), stream=True, **fields) as response:
                    if response.status_code != 200:
                        if (response.status_code not in (500, 502, 503, 504)
                                or attempt + 1 == attempts
                                or response.headers.get("Retry-After")):
                            raise SourceRetrievalError(
                                f"JRA {host} {stage} HTTP {response.status_code}; retrieval stopped",
                                phase=phase, reason="HTTP", http_status=response.status_code
                            )
                    else:
                        data = bytearray()
                        for chunk in response.iter_content(8192):
                            data.extend(chunk)
                            if len(data) > limit:
                                raise SourceRetrievalError("JRA response exceeds byte limit", phase=phase, reason="LIMIT")
                        return bytes(data)
            except (requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                if attempt + 1 == attempts:
                    raise SourceRetrievalError(
                        f"JRA {host} {stage} {type(exc).__name__}; retrieval stopped", phase=phase, reason="RETRY_EXHAUSTED" if attempts > 1 else "TRANSPORT"
                    ) from exc
            except requests.exceptions.RequestException as exc:
                # No additional retries or alternate host for a transport failure.
                raise SourceRetrievalError(
                    f"JRA {host} {stage} {type(exc).__name__}; retrieval stopped", phase=phase, reason="TRANSPORT"
                ) from None
            sleep(2 ** (attempt + 1))

    with requests.Session() as session:
        session.headers["User-Agent"] = AGENT
        from time import monotonic
        # Cache only a successfully verified policy for this exact host and
        # this bounded listing traversal; never persist across runs or writes.
        cached = _robots_cache.get(host) if _robots_cache is not None else None
        if cached is not None and 0 <= monotonic() - cached[0] < 60:
            robots = cached[1]
        else:
            if _robots_cache is not None:
                _robots_cache.pop(host, None)
            robots = RobotFileParser()
            policy_bytes = read(session, f"https://{host}/robots.txt", 128_000)
            try:
                policy = policy_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise SourceRetrievalError("JRA robots rules could not be verified", phase="ROBOTS", reason="INVALID_POLICY") from None
            if not re.search(r"(?im)^user-agent\s*:", policy):
                raise SourceRetrievalError("JRA robots rules could not be verified", phase="ROBOTS", reason="INVALID_POLICY")
            robots.parse(policy.splitlines())
            if _robots_cache is not None:
                _robots_cache[host] = (monotonic(), robots)
        if not robots.can_fetch(AGENT, url):
            if _robots_cache is not None:
                _robots_cache.pop(host, None)
            raise SourceRetrievalError("JRA robots rules disallow result retrieval", phase="ROBOTS", reason="DISALLOWED")
        try:
            raw = read(session, url, 2_000_000)
        except Exception:
            if _robots_cache is not None:
                _robots_cache.pop(host, None)
            raise
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp932")
        except UnicodeDecodeError:
            if _robots_cache is not None:
                _robots_cache.pop(host, None)
            raise SourceRetrievalError(f"JRA {host} result page encoding unverified; retrieval stopped",
                                       phase="RESULT", reason="ENCODING") from None


def source_stop_self_test():
    """Offline policy/transport fixtures; no external requests."""
    from unittest.mock import patch
    import requests

    url = "https://www.jra.go.jp/JRADB/accessS.html"
    allow = b"User-agent: *\nDisallow:\n"
    deny = b"User-agent: *\nDisallow: /JRADB/\n"

    class Response:
        def __init__(self, status, data=b"", headers=None):
            self.status_code, self.data, self.headers = status, data, headers or {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def iter_content(self, chunk_size):
            yield self.data

    class Session:
        def __init__(self, replies):
            self.replies, self.calls, self.headers = list(replies), [], {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, target, **kwargs):
            assert kwargs["allow_redirects"] is False
            self.calls.append(target)
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    def stopped(replies, phase, reason, status, expected_calls):
        session = Session(replies)
        with patch("requests.Session", return_value=session), patch("time.sleep"):
            try:
                retrieve_document(url)
            except SourceRetrievalError as exc:
                expected = {"status":"RI3_SOURCE_STOP","source_phase":phase,
                            "reason":reason,"no_bypass":True}
                if status is not None:
                    expected["http_status"] = status
                assert exc.diagnostic() == expected, exc.diagnostic()
            else:
                raise AssertionError("source stop expected")
        assert len(session.calls) == expected_calls
        assert session.calls[0].endswith("/robots.txt")
        if expected_calls == 1:
            assert session.calls == ["https://www.jra.go.jp/robots.txt"]

    stopped([Response(403)], "ROBOTS", "HTTP", 403, 1)
    stopped([Response(200, deny)], "ROBOTS", "DISALLOWED", None, 1)
    stopped([Response(200, b"<html>invalid</html>")], "ROBOTS", "INVALID_POLICY", None, 1)
    stopped([requests.exceptions.ConnectionError("private detail")], "ROBOTS", "TRANSPORT", None, 1)
    stopped([requests.exceptions.Timeout()], "ROBOTS", "TRANSPORT", None, 1)
    stopped([Response(200, allow), Response(429)], "RESULT", "HTTP", 429, 2)
    stopped([Response(200, allow), Response(302)], "RESULT", "HTTP", 302, 2)
    stopped([Response(200, allow), Response(503, headers={"Retry-After":"30"})], "RESULT", "HTTP", 503, 2)
    stopped([Response(200, allow), Response(503), Response(503), Response(503)], "RESULT", "HTTP", 503, 4)
    stopped([Response(200, allow), requests.exceptions.Timeout(), requests.exceptions.Timeout(),
             requests.exceptions.Timeout()], "RESULT", "RETRY_EXHAUSTED", None, 4)
    stopped([Response(200, allow), Response(200, b"\x81")], "RESULT", "ENCODING", None, 2)
    stopped([Response(200, b"x"*128001)], "ROBOTS", "LIMIT", None, 1)
    session = Session([Response(200, allow), Response(200, b"ok")])
    with patch("requests.Session", return_value=session):
        assert retrieve_document(url) == "ok"
    assert len(session.calls) == 2
    assert SourceRetrievalError("secret", phase="secret", reason="secret", http_status=999).diagnostic() == {
        "status":"RI3_SOURCE_STOP","source_phase":"UNKNOWN","reason":"UNKNOWN","no_bypass":True}
    print("RI3_SOURCE_STOP_SELF_TEST_OK")


def historical_index_dates(meetings, day, earliest, rotation, *, known_result_keys=None):
    """Rotate only over officially listed dates inside an explicitly approved interval."""
    if type(rotation) is not int or rotation < 0 or earliest > day:
        raise ValueError("invalid historical index interval")
    dates = sorted({race_day for race_day, _ in meetings
                    if earliest.strftime("%Y%m%d") <= race_day <= day.strftime("%Y%m%d")}, reverse=True)
    if known_result_keys is not None:
        known = set(known_result_keys)
        # A published meeting has at most race numbers 01..12. Skip a date
        # only if every listed meeting has all 12 verified keys. A shortened
        # or unknown meeting remains eligible for official index inspection.
        def entirely_present(race_day):
            day_iso = datetime.strptime(race_day, "%Y%m%d").date().isoformat()
            for d, meeting in meetings:
                if d != race_day:
                    continue
                if not re.fullmatch(r"[0-9]{10}", meeting):
                    return False
                track = int(meeting[:2])
                if not 1 <= track <= len(TRACKS):
                    return False
                prefix = f"{day_iso}-{tuple(TRACKS.values())[track-1]}-"
                if any(f"{prefix}{n:02d}" not in known for n in range(1,13)):
                    return False
            return True
        dates = [d for d in dates if not entirely_present(d)]
    if not dates:
        return []
    offset = rotation % len(dates)
    return dates[offset:] + dates[:offset]


def reviewed_month_bounds(code):
    """A reviewed official month-navigation token, never a generated checksum."""
    from calendar import monthrange
    match = re.fullmatch(r"pw01skl10([0-9]{4})(0[1-9]|1[0-2])/[A-Fa-f0-9]{2}", code)
    if not match:
        raise ValueError("invalid official reviewed month token")
    year, month = map(int, match.groups())
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def reviewed_previous_month_code(index, month_start):
    """Follow only a server-published previous month link. No synthetic token."""
    previous_day = month_start - timedelta(days=1)
    previous_month = previous_day.strftime("%Y%m")
    links = set()
    for action in index.xpath("//a[contains(@onclick, 'pw01skl10')]/@onclick"):
        match = re.fullmatch(r"return doAction\('/JRADB/accessS\.html',\s*'(pw01skl10[0-9]{6}/[A-Fa-f0-9]{2})'\);",action.strip())
        if match and match[1][9:15] == previous_month:
            links.add(match[1])
    if len(links) > 1:
        raise ValueError("conflicting previous-month links")
    return next(iter(links), None)


def iter_published_result_days(day, *, check_previous_day=False, max_lookback_days=1, max_dates=1,
                               continue_listing=None, historical_since=None, rotation=0, known_result_keys=None,
                               reviewed_month_code=None, on_month_complete=None):
    """Yield official-index dates newest first, with a single index read and bounded meetings."""
    from lxml import html
    if type(max_dates) is not int or not 1 <= max_dates <= 2:
        raise ValueError("JRA result date limit must be 1 or 2")
    if type(max_lookback_days) is not int or not 1 <= max_lookback_days <= 7:
        raise ValueError("JRA result lookback must be between 1 and 7 days")
    if known_result_keys is not None and historical_since is None:
        raise ValueError("known result keys are only for approved historical discovery")
    if historical_since is not None and (check_previous_day or max_dates != 1 or historical_since > day):
        raise ValueError("historical discovery requires an explicit bounded interval and one date")
    if on_month_complete is not None and (reviewed_month_code is None or known_result_keys is None):
        raise ValueError("month completion requires the reviewed month and verified ledger keys")
    if reviewed_month_code is not None and reviewed_month_bounds(reviewed_month_code) != (historical_since, day):
        raise ValueError("reviewed official month interval mismatch")
    endpoint = f"https://{HOST}/JRADB/accessS.html"
    robots_cache = {}
    if continue_listing is not None and not continue_listing("before_index_request"):
        return
    index = html.fromstring(retrieve_document(endpoint, result_list_code=reviewed_month_code or "pw01sli00/AF",
                                            _robots_cache=robots_cache))
    meetings = {}
    for action in index.xpath("//a[contains(@onclick, 'pw01srl')]/@onclick"):
        match = re.fullmatch(
            r"return doAction\('/JRADB/accessS\.html',\s*'(pw01srl\d{2}(\d{10})(\d{8})/[A-Fa-f0-9]{2})'\);",
            action.strip(),
        )
        if match:
            code, meeting, race_day = match.groups()
            meetings.setdefault((race_day, meeting), code)
    if not meetings:
        raise ValueError("JRA result index contains no recognized meeting links")
    if reviewed_month_code is not None and any(not historical_since.strftime("%Y%m%d") <= race_day <= day.strftime("%Y%m%d") for race_day, _ in meetings):
        raise ValueError("official monthly index returned another month")

    requested_day = day.strftime("%Y%m%d")
    earliest = (day - timedelta(days=max_lookback_days if check_previous_day else 0)).strftime("%Y%m%d")
    selected_dates = (historical_index_dates(meetings, day, historical_since, rotation, known_result_keys=known_result_keys)
                      if historical_since is not None else
                      sorted({race_day for race_day, _ in meetings
                              if earliest <= race_day <= requested_day}, reverse=True))
    if on_month_complete is not None and not selected_dates:
        # The entire month passed the existing all-12-keys per official meeting check.
        if continue_listing is None or continue_listing("before_month_completion"):
            on_month_complete(reviewed_previous_month_code(index, historical_since))
    for selected_day in selected_dates[:max_dates]:
        day = datetime.strptime(selected_day, "%Y%m%d").date()
        results = {}
        for (race_day, meeting), code in meetings.items():
            if race_day != selected_day:
                continue
            if continue_listing is not None and not continue_listing("before_meeting_request"):
                return
            page = html.fromstring(retrieve_document(endpoint, result_list_code=code,
                                                    _robots_cache=robots_cache))
            meeting_results = {}
            for link in page.xpath("//a[starts-with(@href, '/JRADB/accessS.html?CNAME=pw01sde')]/@href"):
                url = urljoin(endpoint, link)
                token = result_race_token(url)
                if token[:10] != meeting or token[-8:] != race_day:
                    continue
                track = int(token[:2])
                race = token[10:12]
                if not 1 <= track <= len(TRACKS) or not 1 <= int(race) <= 12:
                    raise ValueError("JRA result link has an invalid track code or race number")
                key = f"{day.isoformat()}-{tuple(TRACKS.values())[track - 1]}-{race}"
                meeting_results.setdefault(key, url)
            if not meeting_results:
                raise ValueError(f"JRA meeting {meeting} has no published result links for {day}")
            results.update(meeting_results)
        if continue_listing is not None and not continue_listing("before_index_date_yield"):
            return
        yield results


def published_result_urls(day, *, check_previous_day=False, max_lookback_days=1):
    """Compatibility: return only the latest explicitly bounded date."""
    return next(iter_published_result_days(day, check_previous_day=check_previous_day,
                                          max_lookback_days=max_lookback_days), {})


def nodes(element, tag, cls):
    return element.xpath(
        f'.//{tag}[contains(concat(" ", normalize-space(@class), " "), $name)]',
        name=f" {cls} ",
    )


def one(matches):
    if len(matches) != 1:
        raise ValueError("Unexpected JRA result structure")
    return matches[0]


def value(element):
    return " ".join(element.text_content().split())


def parse_horse_weight(weight_text):
    """Keep a published weight and distinguish a missing previous weight from zero change."""
    weight_text = re.sub(r"\s+", "", weight_text)
    if weight_text in ("", "計不"):
        return weight_text, "", False
    match = re.fullmatch(r"(\d+)(?:\(([+-]?\d+|初出走)\))?", weight_text)
    if not match:
        raise ValueError("JRA horse weight format is unsupported")
    first_start = match[2] == "初出走"
    return match[1], "" if first_start else match[2] or "", first_start


def profile_id(url, anchor, *, mobile=False):
    host = MOBILE_HOST if mobile else HOST
    prefix = "sj01ude" if mobile else "pw01dud"
    profile = urlsplit(urljoin(url, anchor.get("href", "")))
    query = parse_qs(profile.query, keep_blank_values=True)
    if (profile.scheme != "https" or profile.netloc != host or profile.fragment
            or profile.path != "/JRADB/accessU.html" or set(query) != {"CNAME"}
            or len(query["CNAME"]) != 1):
        raise ValueError("JRA horse profile link is unsupported")
    match = re.fullmatch(rf"{prefix}[01]0(\d{{10}})/[A-Fa-f0-9]{{2}}", query["CNAME"][0])
    if not match:
        raise ValueError("JRA horse profile link is unsupported")
    return match[1]


def mobile_result_runners(document, url, token, day, race_number):
    from lxml import html
    if result_race_token(url, mobile=True) != token:
        raise ValueError("JRA mobile result URL refers to a different race")
    root = html.fromstring(document)
    header = value(one(nodes(root, "h2", "subTitle")))
    if "".join(normalize("NFKC", header).split()) != "".join(normalize("NFKC", day).split()):
        raise ValueError("JRA PC and mobile result dates or meetings differ")
    table = one(root.xpath("//table[caption[normalize-space(.)=$caption]]",
                           caption=f"レース結果 {race_number}レース"))
    runners = {}
    for row in table.xpath("./tbody/tr | ./tr"):
        name_cells = nodes(row, "td", "umaTd")
        if not name_cells and not row.xpath("./td"):
            continue
        name_cell = one(name_cells)
        number_cell = one(nodes(row, "td", "ubanTd"))
        number = int(value(number_cell))
        name = value(one(nodes(name_cell, "span", "bamei")))
        finish = value(one(nodes(row, "td", "tyakuTd")))
        clocks = [match[1] for span in name_cell.xpath("./span")
                  if (match := re.match(r"(\d+:\d{2}\.\d)(?:\s|$)", value(span)))]
        clock = one(clocks) if clocks else ""
        anchors = name_cell.xpath("./a[span[contains(concat(' ',normalize-space(@class),' '),' bamei ')]]")
        if number in runners:
            raise ValueError("JRA mobile result has duplicate runner numbers")
        horse_id = profile_id(url, one(anchors), mobile=True) if anchors else ""
        runners[number] = (name, finish, horse_id, clock)
    return runners


def parse_result(document, url, expected_key, retrieved_date, *, mobile_result_url=None, allow_incomplete=False):
    from lxml import html
    token = validate_result_pair(url, mobile_result_url)
    root = html.fromstring(document)
    def result_one(matches, section):
        if len(matches) != 1:
            raise ValueError("Unexpected JRA result structure: " + section)
        return matches[0]

    result = result_one(nodes(root, "div", "race_result_unit"), "RESULT_UNIT")
    header = result_one(nodes(result, "div", "race_header"), "HEADER")

    def header_value(cls):
        return value(result_one(nodes(header, "*", cls), "HEADER_FIELD"))

    day = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日（[^）]+） (\d+)回(\D+)(\d+)日",
                       header_value("date"))
    number = re.fullmatch(r"(\d+)レース", result_one(nodes(header, "div", "race_number"), "RACE_NUMBER").xpath("string(./img/@alt)"))
    if not day or not number or day[5] not in TRACKS:
        raise ValueError("JRA page is missing the expected race identity")
    event = date(int(day[1]), int(day[2]), int(day[3]))
    race_number = int(number[1])
    track_code = tuple(TRACKS).index(day[5]) + 1
    key = f"{event.isoformat()}-{TRACKS[day[5]]}-{race_number:02d}"
    official_key = f"{track_code:02d}{event.year:04d}{int(day[4]):02d}{int(day[6]):02d}{race_number:02d}{event:%Y%m%d}"
    if key != expected_key or token != official_key or not 1 <= race_number <= 12:
        raise ValueError("JRA URL, page and requested race do not match")

    course = re.fullmatch(r"コース：([\d,]+)メートル（(.+)）", header_value("course"))
    if not course:
        raise ValueError("JRA course format is unsupported")
    surface_labels = result_one(nodes(header, "div", "baba"), "BABA").xpath(".//li[not(contains(@class, 'weather'))]")
    surface_conditions = None
    if len(surface_labels) != 1:
        labels = []
        for row in surface_labels:
            caps = nodes(row, "span", "cap")
            label = value(caps[0]).strip("：: ") if len(caps) == 1 else ""
            labels.append({"芝": "TURF", "ダート": "DIRT", "障害": "JUMP"}.get(label, "OTHER"))
        shape = "EMPTY" if not labels else "TURF_DIRT" if sorted(labels) == ["DIRT", "TURF"] else "OTHER"
        # Only the observed exact pair, with explicit obstacle course/category evidence.
        obstacle = "障害" in header_value("category") or "障害" in course[2]
        if shape != "TURF_DIRT" or not obstacle:
            raise ValueError("Unexpected JRA result structure: SURFACE_ROWS_" + shape)
        surface_conditions = {}
        for row, label in zip(surface_labels, labels):
            condition_text = value(result_one(nodes(row, "span", "txt"), "SURFACE_CONDITION"))
            if condition_text not in ("良", "稍重", "重", "不良"):
                raise ValueError("Unexpected JRA result structure: SURFACE_CONDITION")
            surface_conditions[{"TURF": "芝", "DIRT": "ダート"}[label]] = condition_text
        surface = "障害"
        condition = "芝:" + surface_conditions["芝"] + "／ダート:" + surface_conditions["ダート"]
    else:
        surface_row = result_one(surface_labels, "SURFACE_ROWS")
        surface = value(result_one(nodes(surface_row, "span", "cap"), "SURFACE_LABEL"))
        condition = value(result_one(nodes(surface_row, "span", "txt"), "SURFACE_CONDITION"))
    weather = value(result_one(nodes(result_one(nodes(header, "li", "weather"), "WEATHER"), "span", "txt"), "WEATHER"))
    distance = int(course[1].replace(",", ""))

    runners = []
    seen_numbers = set()
    for row in result.xpath("./table/tbody/tr"):
        def cell(cls):
            matches = nodes(row, "td", cls)
            if not matches and allow_incomplete and cls not in {"num", "horse", "place"}:
                return html.Element("td")
            return result_one(matches, "RUNNER_CELL")

        horse_number = int(value(cell("num")))
        horse = cell("horse")
        # Blinkers and similar official display icons wrap the horse link in div.horse.
        # Accept exactly one link in either documented layout; profile_id still validates it.
        links = horse.xpath('./a | ./div[contains(concat(" ", normalize-space(@class), " "), " horse ")]/a')
        name = value(result_one(links, "HORSE_LINK")) if links else value(horse)
        try:
            horse_id = profile_id(url, one(links)) if links else ""
        except ValueError:
            if not allow_incomplete:
                raise
            horse_id = ""
        age = re.fullmatch(r"(牡|牝|せん|セ)(\d+)", value(cell("age")))
        frame = re.match(r"枠([1-8])", cell("waku").xpath("string(./img/@alt)"))
        if (not allow_incomplete and (not age or not frame)) or not name or horse_number in seen_numbers:
            raise ValueError("JRA result has a missing or duplicate runner identity")
        seen_numbers.add(horse_number)
        finish = value(cell("place"))
        if not finish:
            raise ValueError("Missing result placing or status")
        if finish == "同着" and not allow_incomplete:
            raise ValueError("JRA dead heat needs an explicit numeric placing")
        corner = {}
        corner_unparsed = False
        for position in cell("corner").xpath(".//li"):
            label = re.fullmatch(r"([1-4])コーナー通過順位", position.get("title", ""))
            if not label or label[1] in corner:
                if not allow_incomplete:
                    raise ValueError("JRA corner position could not be read")
                corner_unparsed = True
                continue
            corner[label[1]] = value(position)
        raw_weight = value(cell("h_weight"))
        try:
            body_weight, weight_change, first_start = parse_horse_weight(raw_weight)
        except ValueError:
            if not allow_incomplete:
                raise
            body_weight, weight_change, first_start = "", "", False
        runners.append({
            "レースID": key, "馬ID": horse_id, "馬番": str(horse_number), "枠番": frame[1] if frame else "",
            "馬名": name, "年齢": age[2] if age else "", "性別": ("せん" if age[1] == "セ" else age[1]) if age else "",
            "斤量": value(cell("weight")), "騎手": value(cell("jockey")), "調教師": value(cell("trainer")),
            "着順": finish, "走破時計": value(cell("time")), "着差": value(cell("margin")),
            **{f"{i}角": corner.get(str(i), "") for i in range(1, 5)},
            "上がり3F": value(cell("f_time")), "人気": value(cell("pop")),
            "馬体重": body_weight, "増減": weight_change,
            "取得日": retrieved_date, "出典URL": url,
            "検証状態": ("JRA公式結果・掲載馬ID" if horse_id else "JRA公式結果・馬ID未取得") + ("・馬体重増減は初出走" if first_start else ""),
            **({"RI3_raw_age":value(cell("age")), "RI3_raw_frame":cell("waku").xpath("string(./img/@alt)"),
                "RI3_raw_weight":raw_weight, "RI3_raw_corner":value(cell("corner")),
                "RI3_corner_unparsed":corner_unparsed} if allow_incomplete else {}),
        })

    if not 1 <= len(runners) <= 18 or seen_numbers != set(range(1, len(runners) + 1)):
        raise ValueError("JRA result runner numbers are incomplete")
    mobile_source_note = ""
    if any(not runner["馬ID"] for runner in runners) and (not allow_incomplete or mobile_result_url):
        if not mobile_result_url:
            raise ValueError("JRA result has a missing runner profile link")
        mobile_runners = mobile_result_runners(
            retrieve_result(mobile_result_url, mobile=True), mobile_result_url, token,
            header_value("date"), race_number,
        )
        if mobile_runners.keys() != seen_numbers:
            raise ValueError("JRA PC and mobile runner numbers differ")
        mobile_source_note = f"・JRA公式モバイル照合 {mobile_result_url}"
        for runner in runners:
            name, finish, mobile_id, clock = mobile_runners[int(runner["馬番"])]
            if (re.sub(r"\s+", "", name) != re.sub(r"\s+", "", runner["馬名"])
                    or finish != runner["着順"]
                    or (mobile_id and runner["馬ID"] and mobile_id != runner["馬ID"])):
                raise ValueError("JRA PC and mobile runner identities differ")
            pc_clock = runner["走破時計"]
            if re.fullmatch(r"\d+:\d{2}\.\d", pc_clock) and clock != pc_clock:
                raise ValueError(f"JRA PC and mobile finishing times differ for horse {runner['馬番']}")
            if not runner["馬ID"]:
                runner["馬ID"] = mobile_id
                runner["検証状態"] += mobile_source_note

    ids = {runner["馬ID"] for runner in runners if runner["馬ID"]}
    present_ids = [r["馬ID"] for r in runners if r["馬ID"]]
    if len(ids) != len(present_ids) or (not allow_incomplete and len(ids) != len(runners)):
        raise ValueError("JRA result has a missing or duplicate runner identity")

    placed = {}
    for runner in runners:
        rank = runner["着順"]
        if rank.isascii() and rank.isdecimal():
            placed.setdefault(rank, []).append(runner)
    winners = placed.get("1", [])
    if not winners or (not allow_incomplete and not all(re.fullmatch(r"\d+:\d{2}\.\d", row["走破時計"]) for row in winners)):
        raise ValueError("JRA result has no completed winning time")

    laps = root.xpath('.//th[normalize-space(.)="ハロンタイム"]/following-sibling::td[1]')
    lap_text = value(result_one(laps, "LAPS")) if laps else ""
    lap_times = [Decimal(part) for part in re.findall(r"\d+\.\d", lap_text)]
    rule = header_value("rule")
    race = {
        "レースID": key, "開催日": event.isoformat(), "競馬場": day[5], "開催回": day[4],
        "日次": day[6], "R": str(race_number), "レース名": header_value("race_name"),
        "競走区分": "牝" if rule in ("牝［指定］", "牝[指定]") else rule, "年齢条件": header_value("category"),
        "クラス": header_value("class"), "芝ダート障害": surface, "距離m": str(distance),
        "コース": course[2].split("・", 1)[-1], "馬場状態": condition, "天候": weather,
        "頭数": str(sum(row["着順"] not in NONSTARTERS for row in runners)),
        "前半3F": str(sum(lap_times[:3])) if len(lap_times) >= 3 and distance % 200 == 0 else "",
        "後半3F": str(sum(lap_times[-3:])) if len(lap_times) >= 3 else "",
        "勝ち時計": winners[0]["走破時計"], "取得日": retrieved_date, "出典URL": url,
        "検証状態": "JRA公式結果・掲載全頭候補" + (f"・ラップ {lap_text}" if lap_text else "") + mobile_source_note,
    }
    if surface_conditions is not None:
        race["RI3_surface_conditions"] = surface_conditions
    if allow_incomplete:
        race.update(RI3_quality_schema="result_capture_v1", RI3_origin="official_result",
                    RI3_missing_horse_ids=sum(not r["馬ID"] for r in runners))
    for rank in ("1", "2", "3"):
        placed_at_rank = placed.get(rank, [])
        if len(placed_at_rank) == 1:
            race[f"{rank}着馬ID"] = placed_at_rank[0]["馬ID"]
    return race, runners


def candidate_from_url(url, key, race_header, runner_header, *, mobile_result_url=None):
    validate_result_pair(url, mobile_result_url)
    acquired = datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    race, runners = parse_result(
        retrieve_result(url), url, key, acquired, mobile_result_url=mobile_result_url,
    )
    return {
        "race": [race.get(field, "") for field in race_header],
        "runners": [[row.get(field, "") for field in runner_header] for row in runners],
    }
