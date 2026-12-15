"""Read-only connectivity and schema check; never log credentials or cell values."""
import json
import os
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

SPEC_ITEMS = ("目的", "取得", "レース", "出走馬", "コース", "人物・血統", "品質", "優先順", "研究", "自動運用", "開発", "報告")

def validate_spec(rows):
    if len(rows) < 13 or len(rows[0]) < 2 or rows[0][0] != "項目" or not rows[0][1].startswith("現行仕様"):
        raise ValueError("Specification missing or unexpected")
    items = {r[0] for r in rows[1:] if len(r) >= 2 and str(r[1]).strip()}
    if not set(SPEC_ITEMS).issubset(items):
        raise ValueError("Specification incomplete")

def audit_ledgers(races, runners):
    from collections import Counter
    def index(rows, fields):
        if not rows or any(f not in rows[0] for f in fields):
            raise ValueError("Ledger schema missing")
        return [rows[0].index(f) for f in fields]
    def cell(row, i):
        return str(row[i]).strip() if i < len(row) else ""
    ri, ni = index(races, ("レースID", "頭数"))
    hi, bi, fi = index(runners, ("レースID", "馬番", "着順"))
    race_counts, horse_counts, keys = Counter(), Counter(), Counter()
    expected = {}
    nonstarters = Counter()
    invalid = 0
    for row in races[1:]:
        if not any(row):
            continue
        key, n = cell(row, ri), cell(row, ni)
        if not key or not n.isdecimal() or int(n) <= 0:
            invalid += 1
            continue
        race_counts[key] += 1
        expected[key] = int(n)
    for row in runners[1:]:
        if not any(row):
            continue
        key, number = cell(row, hi), cell(row, bi)
        if not key or not number.isdecimal() or int(number) <= 0:
            invalid += 1
            continue
        keys[key, int(number)] += 1
        horse_counts[key] += 1
        if cell(row, fi) in ("取消", "除外", "出走取消", "競走除外"):
            nonstarters[key] += 1
    return {
        "races": len(race_counts),
        "runner_rows": sum(horse_counts.values()),
        "duplicate_race_rows": sum(n-1 for n in race_counts.values()),
        "duplicate_runner_rows": sum(n-1 for n in keys.values()),
        "orphan_runner_rows": sum(n for k,n in horse_counts.items() if k not in expected),
        "headcount_mismatch_races": sum(horse_counts[k] - nonstarters[k] != n for k,n in expected.items()),
        "invalid_rows": invalid,
    }

def plan_intake(races, runners, candidate_race, candidate_runners):
    """Read-only plan for a complete normalized race; never writes."""
    if not races or not runners or len(candidate_race) != len(races[0]):
        raise ValueError("Candidate race schema mismatch")
    if not candidate_runners or any(len(r) != len(runners[0]) for r in candidate_runners):
        raise ValueError("Candidate runner schema mismatch")
    ri = races[0].index("レースID")
    hi = runners[0].index("レースID")
    key = str(candidate_race[ri]).strip()
    if not key or any(str(r[hi]).strip() != key for r in candidate_runners):
        raise ValueError("Mixed race keys")
    if any(len(r) > ri and str(r[ri]).strip() == key for r in races[1:]) or any(len(r) > hi and str(r[hi]).strip() == key for r in runners[1:]):
        raise ValueError("Existing race or partial race; manual reconciliation required")
    fi = runners[0].index("着順")
    for row in candidate_runners:
        finish = str(row[fi]).strip()
        if not ((finish.isdecimal() and int(finish) > 0) or finish in ("取消", "除外", "出走取消", "競走除外", "中止", "競走中止", "失格")):
            raise ValueError("Missing or unsupported candidate finish status")
    # Full production schemas require provenance and horse identity.
    for header, records in ((races[0], [candidate_race]), (runners[0], candidate_runners)):
        for field in ("出典URL", "取得日", "馬名"):
            if field not in header:
                continue
            i = header.index(field)
            for row in records:
                value = str(row[i]).strip()
                if not value or (field == "出典URL" and not value.startswith("https://")):
                    raise ValueError("Missing candidate provenance or identity")
    report = audit_ledgers([races[0], candidate_race], [runners[0], *candidate_runners])
    if any(v for k, v in report.items() if k not in ("races", "runner_rows")):
        raise ValueError("Candidate structural anomalies")
    return {"race_rows": 1, "runner_rows": report["runner_rows"], "writes": 0}

def self_test():
    rows = [["項目", "現行仕様 test"]] + [[x, "test"] for x in SPEC_ITEMS]
    validate_spec(rows)
    for bad in ([], rows[:-1], [["項目"]] + rows[1:]):
        try:
            validate_spec(bad)
        except ValueError:
            continue
        raise AssertionError("Incomplete specification accepted")
    races = [["レースID", "頭数"], ["a", "2"], ["b", "1"]]
    runners = [["レースID", "馬番", "着順"], ["a", "1", "1"], ["a", "2", "中止"], ["b", "1", "1"]]
    clean = audit_ledgers(races, runners)
    assert clean["races"] == 2 and clean["runner_rows"] == 3
    assert not any(v for k,v in clean.items() if k not in ("races", "runner_rows"))
    assert audit_ledgers(races, runners + [["a", "3", "取消"], ["b", "2", "除外"]])["headcount_mismatch_races"] == 0
    bad = audit_ledgers(races, runners + [["a", "01"], ["c", "1"], ["b", ""]])
    assert bad["duplicate_runner_rows"] == 1 and bad["orphan_runner_rows"] == 1
    assert bad["headcount_mismatch_races"] == 1 and bad["invalid_rows"] == 1
    assert plan_intake(races, runners, ["c", "1"], [["c", "1", "1"], ["c", "2", "取消"]]) == {"race_rows": 1, "runner_rows": 2, "writes": 0}
    for race, horses in ((["a", "1"], [["a", "1", "1"]]), (["c", "2"], [["c", "1", "1"]]), (["c", "1"], [["d", "1", "1"]]), (["c", "1"], [["c", "1", ""]])):
        try:
            plan_intake(races, runners, race, horses)
        except ValueError:
            continue
        raise AssertionError("Invalid candidate accepted")
    assert plan_intake(races + [[]], runners + [[]], ["c", "1"], [["c", "1", "1"]])["writes"] == 0
    full_races = [["レースID", "頭数", "出典URL", "取得日"]]
    full_runners = [["レースID", "馬番", "着順", "馬名", "出典URL", "取得日"]]
    good_race = ["c", "1", "https://example.org/race", "2026-01-01"]
    good_runner = ["c", "1", "1", "fixture", "https://example.org/race", "2026-01-01"]
    assert plan_intake(full_races, full_runners, good_race, [good_runner])["runner_rows"] == 1
    for i in (3, 4, 5):
        broken = good_runner.copy()
        broken[i] = ""
        try:
            plan_intake(full_races, full_runners, good_race, [broken])
        except ValueError:
            continue
        raise AssertionError("Missing provenance or identity accepted")
    from save_result import matches
    observed_header = ["馬番", "取得日", "検証状態"]
    old = [[1, "2026-01-01", "保存済み"]]
    assert matches(observed_header, old, [["1", "2026-01-01", "保存済み"]])
    assert not matches(observed_header, old, [[1, "2026-01-02", "保存済み"]])
    assert not matches(observed_header, old, [[1, "2026-01-01", "未確認"]])
    assert matches(observed_header, old, [[1, "2026-01-02", "再取得"]], replay=True)
    from jra_result import parse_horse_weight
    assert parse_horse_weight("454 (初出走)") == ("454", "", True)
    assert parse_horse_weight("454(0)") == ("454", "0", False)
    assert parse_horse_weight("454(+4)") == ("454", "+4", False)
    assert parse_horse_weight("計不") == ("計不", "", False)
    try:
        parse_horse_weight("454(不明)")
    except ValueError:
        pass
    else:
        raise AssertionError("Unsupported horse weight accepted")
    # Synthetic HTTP responses: no network or ledger writes.
    from unittest.mock import MagicMock, patch
    import requests
    from jra_result import retrieve_result

    test_url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1008202605070520261128/53"

    def response(status, body=b"", headers=None):
        obj = MagicMock()
        obj.status_code = status
        obj.headers = headers or {}
        obj.iter_content.return_value = iter([body])
        obj.__enter__.return_value = obj
        return obj

    def exercise(sequence, expected_calls, expected_delays, *, succeeds=False):
        with patch("requests.Session") as factory, patch("time.sleep") as delay:
            session = factory.return_value.__enter__.return_value
            session.get.side_effect = sequence
            if succeeds:
                assert retrieve_result(test_url) == "fixture"
            else:
                try:
                    retrieve_result(test_url)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Unsafe or exhausted retrieval accepted")
            assert session.get.call_count == expected_calls
            assert [c.args[0] for c in delay.call_args_list] == expected_delays

    def policy():
        return response(200, b"User-agent: *\nAllow: /\n")

    exercise([policy(), response(503), response(200, b"fixture")], 3, [2], succeeds=True)
    exercise([policy(), requests.exceptions.Timeout(), response(502), response(200, b"fixture")],
             4, [2, 4], succeeds=True)
    exercise([policy(), response(500), response(504), response(503)], 4, [2, 4])
    exercise([policy(), requests.exceptions.Timeout(), requests.exceptions.Timeout(),
              requests.exceptions.Timeout()], 4, [2, 4])
    exercise([policy(), requests.exceptions.ChunkedEncodingError(), response(200, b"fixture")],
             3, [2], succeeds=True)
    for status in (301, 403, 404, 429):
        exercise([policy(), response(status)], 2, [])
    exercise([policy(), response(503, headers={"Retry-After": "120"})], 2, [])
    for status in (403, 429, 503):
        exercise([response(status)], 1, [])
    exercise([requests.exceptions.Timeout()], 1, [])
    exercise([response(200, b"User-agent: *\nDisallow: /\n")], 1, [])
    exercise([policy(), response(200, b"x" * 2_000_001)], 2, [])
    # Listing-only policy cache: re-check permission for every URL; no
    # successful response, stale policy, or denial is carried across runs.
    from jra_result import retrieve_document, SourceRetrievalError
    endpoint = "https://www.jra.go.jp/JRADB/accessS.html"
    def listing(cache, target=endpoint):
        return retrieve_document(target, result_list_code="fixture", _robots_cache=cache)
    with patch("requests.Session") as factory, patch("time.monotonic", return_value=100):
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [policy(), policy()]
        session.post.side_effect = [response(200, b"one"), response(200, b"two"),
                                    response(200, b"three")]
        cache = {}
        assert listing(cache) == "one"
        assert listing(cache) == "two"
        assert session.get.call_count == 1
        assert listing({}) == "three"
        assert session.get.call_count == 2
    with patch("requests.Session") as factory, patch("time.monotonic") as clock:
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [policy(), response(403)]
        session.post.return_value = response(200, b"one")
        cache = {}
        clock.return_value = 100
        assert listing(cache) == "one"
        clock.return_value = 160
        try:
            listing(cache)
        except SourceRetrievalError:
            pass
        else:
            raise AssertionError("Expired robots policy reused after 403")
        assert session.get.call_count == 2 and session.post.call_count == 1
        assert not cache
    with patch("requests.Session") as factory, patch("time.monotonic", return_value=100):
        session = factory.return_value.__enter__.return_value
        session.get.return_value = response(200, b"User-agent: *\nDisallow: /blocked\n")
        session.post.return_value = response(200, b"one")
        cache = {}
        assert listing(cache) == "one"
        try:
            listing(cache, "https://www.jra.go.jp/blocked")
        except SourceRetrievalError:
            pass
        else:
            raise AssertionError("Cached policy ignored target restriction")
        assert session.get.call_count == session.post.call_count == 1
        assert not cache
    with patch("requests.Session") as factory, patch("time.monotonic", return_value=100):
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [policy(), response(403)]
        session.post.return_value = response(200, b"one")
        cache = {}
        assert listing(cache) == "one"
        try:
            listing(cache, "https://app.jra.jp/JRADB/accessS.html")
        except SourceRetrievalError:
            pass
        else:
            raise AssertionError("PC policy reused for mobile host")
        assert session.get.call_count == 2 and session.post.call_count == 1
    with patch("requests.Session") as factory, patch("time.monotonic", return_value=100):
        session = factory.return_value.__enter__.return_value
        session.get.return_value = policy()
        session.post.side_effect = [response(200, b"one"), response(429)]
        cache = {}
        assert listing(cache) == "one"
        try:
            listing(cache)
        except SourceRetrievalError:
            pass
        else:
            raise AssertionError("Rate limit accepted")
        assert session.get.call_count == 1 and session.post.call_count == 2
        assert not cache
    print("SELF_TEST_OK: bounded listing robots cache, expiration, host separation, denial")
    print("Bounded result retrieval tests passed")
    print("Offline schema tests passed")


def test_result_listing():
    from datetime import date
    from unittest.mock import patch

    from jra_result import published_result_urls

    index = '''<a onclick="return doAction('/JRADB/accessS.html', 'pw01srl00092026050220261206/57');">会場</a>'''
    source = "/JRADB/accessS.html?CNAME=pw01sde0109202605020520261206/CC"
    other_meeting = "/JRADB/accessS.html?CNAME=pw01sde0106202605020520261206/EE"
    listing = f'<a href="{source}">5R</a><a href="{source}">5R</a><a href="{other_meeting}">5R</a>'
    with patch("jra_result.retrieve_document", side_effect=[index, listing]) as retrieve:
        assert published_result_urls(date(2026, 12, 6)) == {"2026-12-06-HANSHIN-05": "https://www.jra.go.jp" + source}
        assert [call.kwargs["result_list_code"] for call in retrieve.call_args_list] == [
            "pw01sli00/AF", "pw01srl00092026050220261206/57",
        ]
        assert retrieve.call_args_list[0].kwargs["_robots_cache"] is retrieve.call_args_list[1].kwargs["_robots_cache"]
    with patch("jra_result.retrieve_document", return_value=index) as retrieve:
        assert published_result_urls(date(2026, 12, 4)) == {}
        retrieve.assert_called_once()
    expected = {"2026-12-06-HANSHIN-05": "https://www.jra.go.jp" + source}
    with patch("jra_result.retrieve_document", side_effect=[index, listing]) as retrieve:
        assert published_result_urls(date(2026, 12, 7), check_previous_day=True) == expected
        assert retrieve.call_count == 2
    previous_meeting = index.replace("20261206", "20261205")
    with patch("jra_result.retrieve_document", side_effect=[previous_meeting + index, listing]) as retrieve:
        assert published_result_urls(date(2026, 12, 6), check_previous_day=True) == expected
        assert retrieve.call_args.kwargs["result_list_code"] == "pw01srl00092026050220261206/57"
    with patch("jra_result.retrieve_document", return_value=index) as retrieve:
        assert published_result_urls(date(2026, 12, 8), check_previous_day=True) == {}
        retrieve.assert_called_once()
    # Only dates explicitly present in the official index may be selected.
    future_meeting = index.replace("20261206", "20261213")
    with patch("jra_result.retrieve_document", side_effect=[previous_meeting + future_meeting + index, listing]) as retrieve:
        assert published_result_urls(date(2026, 12, 12), check_previous_day=True, max_lookback_days=7) == expected
        assert retrieve.call_count == 2
        assert retrieve.call_args.kwargs["result_list_code"] == "pw01srl00092026050220261206/57"
    with patch("jra_result.retrieve_document", return_value=index) as retrieve:
        assert published_result_urls(date(2026, 12, 14), check_previous_day=True, max_lookback_days=7) == {}
        retrieve.assert_called_once()
    with patch("jra_result.retrieve_document", return_value=future_meeting) as retrieve:
        assert published_result_urls(date(2026, 12, 12), check_previous_day=True, max_lookback_days=7) == {}
        retrieve.assert_called_once()
    with patch("jra_result.retrieve_document", side_effect=[index + previous_meeting, listing]):
        assert published_result_urls(date(2026, 12, 6), check_previous_day=True, max_lookback_days=7) == expected
    for invalid in (0, 8, True):
        with patch("jra_result.retrieve_document") as retrieve:
            try:
                published_result_urls(date(2026, 12, 12), check_previous_day=True, max_lookback_days=invalid)
            except ValueError:
                retrieve.assert_not_called()
            else:
                raise AssertionError("Invalid lookback accepted")
    from jra_result import iter_published_result_days
    previous_listing = listing.replace("20261206", "20261205")
    # A partially fetched date must never be yielded as an official full listing.
    for decisions, calls in (([False], 0), ([True, False], 1), ([True, True, False], 2)):
        from unittest.mock import Mock
        with patch("jra_result.retrieve_document", side_effect=[index, listing]) as retrieve:
            assert list(iter_published_result_days(date(2026,12,6),
                         continue_listing=Mock(side_effect=decisions))) == []
            assert retrieve.call_count == calls
    print("P0_JRA_INDEX_MEETING_DEADLINE_OK")
    with patch("jra_result.retrieve_document", side_effect=[previous_meeting + index + future_meeting, listing, previous_listing]) as retrieve:
        days = list(iter_published_result_days(date(2026, 12, 12), check_previous_day=True,
                                               max_lookback_days=7, max_dates=2))
        assert [next(iter(result))[:10] for result in days] == ["2026-12-06", "2026-12-05"]
        assert retrieve.call_count == 3
    with patch("jra_result.retrieve_document", side_effect=[previous_meeting + index, listing]) as retrieve:
        days = iter_published_result_days(date(2026, 12, 12), check_previous_day=True,
                                          max_lookback_days=7, max_dates=2)
        assert next(days) == expected
        days.close()
        assert retrieve.call_count == 2
    with patch("jra_result.retrieve_document", side_effect=[index, "<p>Unexpected page</p>"]):
        try:
            published_result_urls(date(2026, 12, 6))
        except ValueError as exc:
            assert "no published result links" in str(exc)
        else:
            raise AssertionError("Meeting without result links was treated as no work")


def verify_saved_result(races, runners, fetch_candidate, verify_replay=False, expected_key=None, *, on_verified=None):
    """Compare an already saved result with a fresh read of its official source."""
    from jra_result import result_url

    race_header, runner_header = races[0], runners[0]
    race_key = race_header.index("レースID")
    race_url = race_header.index("出典URL")
    runner_key = runner_header.index("レースID")
    horse_id = runner_header.index("馬ID")

    def cell(row, column):
        return str(row[column] or "").strip() if column < len(row) else ""

    saved_by_race = {}
    for row in runners[1:]:
        if cell(row, runner_key):
            saved_by_race.setdefault(cell(row, runner_key), []).append(row)

    if expected_key is not None:
        from jra_result import validate_past_result_write
        validate_past_result_write(expected_key)
        if sum(cell(row, race_key) == expected_key for row in races[1:]) != 1:
            raise ValueError("Replay requires exactly one saved target race")

    for row in reversed(races[1:]):
        key = cell(row, race_key)
        if expected_key is not None and key != expected_key:
            continue
        url = cell(row, race_url)
        saved = saved_by_race.get(key, [])
        if not saved or not all(cell(runner, horse_id) for runner in saved):
            continue
        try:
            result_url(url)
        except ValueError:
            continue
        break
    else:
        raise ValueError("No complete saved JRA result with official horse IDs and a supported URL")

    status = cell(row, race_header.index("検証状態")) if "検証状態" in race_header else ""
    _, marker, mobile_url = status.rpartition("・JRA公式モバイル照合 ")
    source_options = {"mobile_result_url": mobile_url} if marker else {}
    candidate = fetch_candidate(url, key, race_header, runner_header, **source_options)
    plan = plan_intake([race_header], [runner_header], candidate["race"], candidate["runners"])
    race_fields = [race_header.index(field) for field in ("レースID", "頭数", "勝ち時計")]
    if any(cell(row, index) != cell(candidate["race"], index) for index in race_fields):
        raise ValueError("Official result disagrees with the saved race")
    runner_fields = [runner_header.index(field) for field in ("馬番", "馬ID", "馬名", "着順")]

    def runner_rows(records):
        return sorted(tuple("".join(cell(record, index).split()) for index in runner_fields)
                      for record in records)

    if runner_rows(saved) != runner_rows(candidate["runners"]):
        raise ValueError("Official result disagrees with the saved runner identities or finishing order")
    if verify_replay:
        from save_result import RACE_TAB, RUNNERS_TAB, save_result

        def reject_write(_requests):
            raise ValueError("Replay verification must not issue a write")

        replay = save_result(candidate, lambda: (races, runners),
                             {RACE_TAB: 1, RUNNERS_TAB: 2}, reject_write)
        if not replay["already_saved"] or replay["writes"]:
            raise ValueError("Replay did not recognize the complete stored race")
        if on_verified is not None:
            on_verified(races, runners, candidate)
        return {"verified_saved_races": 1, "race_id": key, **replay}
    return {"verified_saved_races": 1, "runner_rows": plan["runner_rows"], "writes": 0}


def test_targeted_replay():
    from unittest.mock import Mock, patch
    key = "2026-12-05-CHUKYO-09"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010920261205/8A"
    other = "2026-12-05-CHUKYO-10"
    rh = ["レースID", "頭数", "取得日", "出典URL", "検証状態", "勝ち時計"]
    hh = ["レースID", "馬ID", "馬番", "馬名", "着順", "取得日", "出典URL"]
    race = [key, 2, "2026-12-12", url, "掲載全頭確認・公式馬ID", "1:00.0"]
    horses = [[key, f"202410000{i}", i, f"馬{i}", i, race[2], url] for i in (1, 2)]
    candidate = {"race": race, "runners": horses}
    races = [rh, race, [other, *race[1:]]]
    runners = [hh, *horses, *[[other, *h[1:]] for h in horses]]
    fetch = Mock(return_value=candidate)
    with patch("jra_result.validate_past_result_write"), patch(__name__ + ".plan_intake", return_value={"runner_rows": 2}):
        observer = Mock()
        result = verify_saved_result(races, runners, fetch, True, key, on_verified=observer)
        observer.assert_called_once_with(races, runners, candidate)
        assert result["race_id"] == key and result["already_saved"] and result["writes"] == 0
        fetch.assert_called_once_with(url, key, rh, hh)
        for ledger, expected in ((races, "2026-12-05-CHUKYO-08"), ([rh, race, race], key)):
            fetch.reset_mock()
            try:
                verify_saved_result(ledger, runners, fetch, True, expected)
            except ValueError:
                fetch.assert_not_called()
            else:
                raise AssertionError("Missing or duplicated replay target accepted")


def probe_writer(read, session, base):
    """Exercise write authorization for both ledger headers without changing their values."""
    tabs = ("全レース台帳", "全出走馬成績")
    header = "レースID"
    metadata = session.get(base, params={"fields": "sheets.properties(sheetId,title)"}, timeout=30)
    if metadata.status_code != 200:
        raise SystemExit(f"Sheets metadata read failed: HTTP {metadata.status_code}")
    sheet_ids = {p["title"]: p["sheetId"] for item in metadata.json()["sheets"]
                 if (p := item["properties"])["title"] in tabs}
    if set(sheet_ids) != set(tabs) or len(set(sheet_ids.values())) != len(tabs):
        raise ValueError("Writer probe ledger mapping mismatch")

    def check_headers():
        if any(read(f"'{tab}'!A1:A1") != [[header]] for tab in tabs):
            raise ValueError("Writer probe ledger header mismatch")

    check_headers()
    requests = [{"findReplace": {
        "find": header, "replacement": header, "matchEntireCell": True, "matchCase": True,
        "includeFormulas": False,
        "range": {"sheetId": sheet_ids[tab], "startRowIndex": 0, "endRowIndex": 1,
                  "startColumnIndex": 0, "endColumnIndex": 1},
    }} for tab in tabs]
    response = session.post(base + ":batchUpdate", json={"requests": requests}, timeout=30)
    if response.status_code != 200:
        # API messages may include private resource identifiers. Emit only recognized
        # machine-readable classifications and never the response body.
        reasons = {
            "PERMISSION_DENIED", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "ORG_RESTRICTION_VIOLATION",
            "SERVICE_DISABLED", "RATE_LIMIT_EXCEEDED", "forbidden", "insufficientPermissions",
        }
        try:
            error = response.json().get("error", {})
        except ValueError:
            error = {}
        codes = [error.get("status"), *(x.get("reason") for key in ("errors", "details")
                                          for x in (error.get(key) or []) if isinstance(x, dict))]
        detail = ", ".join(sorted({code for code in codes if isinstance(code, str) and code in reasons}))
        raise SystemExit(f"Sheets writer probe failed: HTTP {response.status_code}"
                         + (f" ({detail})" if detail else ""))
    replies = response.json().get("replies", [])
    check_headers()
    if len(replies) != len(tabs) or any("findReplace" not in reply for reply in replies):
        raise ValueError("Unexpected Sheets writer probe reply")
    return {"writer_api_authorized": True, "headers_reread": len(tabs), "race_rows_written": 0}


def test_missing_result_probe():
    from unittest.mock import patch
    from datetime import date
    from jra_result import SourceRetrievalError

    keys = ["2026-11-28-TOKYO-01", "2026-11-28-TOKYO-05"]
    urls = dict(zip(keys, ["first", "second"]))
    ledger = [["レースID"]]
    for host, stage, status, should_continue in [
        ("www.jra.go.jp", "result page", 404, True),
        ("www.jra.go.jp", "result page", 410, True),
        ("www.jra.go.jp", "result page", 403, False),
        ("www.jra.go.jp", "result page", 429, False),
        ("www.jra.go.jp", "robots policy", 404, False),
        ("app.jra.jp", "result page", 404, False),
    ]:
        error = SourceRetrievalError(f"JRA {host} {stage} HTTP {status}; retrieval stopped")
        with patch("jra_result.iter_published_result_days", return_value=iter([urls])), patch(
            "jra_result.candidate_from_url", side_effect=[error, {"race": [], "runners": []}]
        ) as retrieve, patch(__name__ + ".plan_intake", return_value={}), patch(
            __name__ + ".preview_save_readiness", return_value={"writes": 0}
        ):
            try:
                probe_published_results(date(2026, 11, 28), ledger, ledger)
            except SourceRetrievalError:
                assert not should_continue
            else:
                assert should_continue
            assert retrieve.call_count == (2 if should_continue else 1)


def test_source_transport_and_encoding_guards():
    from unittest.mock import Mock, patch
    from requests.exceptions import ConnectionError, SSLError
    from jra_result import retrieve_document, SourceRetrievalError

    url = "https://www.jra.go.jp/JRADB/accessS.html"
    def response(content, status=200):
        item = Mock()
        item.__enter__ = Mock(return_value=item)
        item.__exit__ = Mock(return_value=False)
        item.status_code = status
        item.headers = {}
        item.iter_content.return_value = [content]
        return item

    policy = bytes.fromhex("557365722d6167656e743a202a0a416c6c6f773a202f0a")
    for effects, expected, count in (
        ([response(b"", 403)], "robots policy HTTP 403", 1),
        ([ConnectionError("private detail")], "robots policy ConnectionError", 1),
        ([SSLError("private detail")], "robots policy SSLError", 1),
        ([response(bytes([255]))], "robots rules could not be verified", 1),
        ([response(policy), ConnectionError("private detail")], "result page ConnectionError", 2),
        ([response(policy), response(bytes([129]))], "result page encoding unverified", 2),
    ):
        cache = {}
        with patch("requests.Session") as factory:
            session = factory.return_value.__enter__.return_value
            session.get.side_effect = effects
            try:
                retrieve_document(url, _robots_cache=cache)
            except SourceRetrievalError as exc:
                assert expected in str(exc) and "private detail" not in str(exc)
            else:
                raise AssertionError("Unverified source incorrectly accepted")
            assert session.get.call_count == count
            session.post.assert_not_called()
            assert not cache
    print("P0_JRA_SOURCE_TRANSPORT_ENCODING_GUARDS_OK")


def test_index_source_block():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch
    from jra_result import SourceRetrievalError
    from datetime import date

    ledger = [["レースID"]]
    for stage, status, reason in (
        ("robots policy", 403, "ROBOTS_POLICY_UNAVAILABLE"),
        ("result page", 429, "RESULT_PAGE_UNAVAILABLE"),
    ):
        blocked = SourceRetrievalError(f"JRA www.jra.go.jp {stage} HTTP {status}; retrieval stopped")
        for past_only in (False, True):
            log = StringIO()
            with patch("jra_result.iter_published_result_days", side_effect=blocked) as index, patch(
                "jra_result.candidate_from_url"
            ) as retrieve, redirect_stdout(log):
                try:
                    probe_published_results(date(2026, 12, 12), ledger, ledger, past_only=past_only)
                except SourceRetrievalError:
                    pass
                else:
                    raise AssertionError("Blocked index incorrectly treated as success")
                index.assert_called_once()
                retrieve.assert_not_called()
            event = json.loads(log.getvalue().splitlines()[-1])
            assert event["status"] == "source_blocked"
            assert event["stage"] == "official_index"
            assert event["reason_code"] == reason
            assert event["http_status"] == status
            assert event["writes"] == event["inspected_dates"] == 0
    print("SELF_TEST_OK: blocked official index remains failed, with zero writes")


def test_probe_partial_key_diagnostics():
    from datetime import date
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch
    keys = ["2026-12-13-CHUKYO-01", "2026-12-13-CHUKYO-02",
            "2026-12-13-CHUKYO-03", "2026-12-13-CHUKYO-04"]
    races = [["レースID"], [keys[0]], [keys[1]]]
    runners = [["レースID"], [keys[0]], [keys[2]], [keys[2]]]
    log = StringIO()
    with patch("jra_result.iter_published_result_days",
               return_value=iter([dict.fromkeys(keys, "synthetic")])), patch(
               "jra_result.candidate_from_url", return_value={"race": [], "runners": []}
               ) as retrieve, patch(__name__ + ".plan_intake", return_value={}), patch(
               __name__ + ".preview_save_readiness",
               return_value={"save_readiness": "preflight_pass", "writes": 0}), redirect_stdout(log):
        selected = probe_published_results(date(2026, 12, 15), races, runners, past_only=True)
    assert selected == (keys[3], "synthetic")
    retrieve.assert_called_once_with("synthetic", keys[3], races[0], runners[0])
    event = next(x for x in map(json.loads, log.getvalue().splitlines())
                 if x.get("stage") == "ledger_key_check")
    assert event["both_ledger_keys"] == event["race_only_keys"] == event["runner_only_keys"] == event["unregistered"] == 1
    assert event["existing_or_partial"] == 3
    print("P0_JRA_PARTIAL_KEY_RECOVERY_DIAGNOSTICS_OK")


def test_probe_next_date():
    from datetime import date
    from unittest.mock import patch
    newest = "2026-12-06-HANSHIN-01"
    older = "2026-12-05-HANSHIN-01"
    ledger = [["レースID"], [newest]]
    empty = [["レースID"]]
    with patch("jra_result.iter_published_result_days", return_value=iter([{newest: "new"}, {older: "old"}])) as days, patch(
        "jra_result.candidate_from_url", return_value={"race": [], "runners": []}
    ) as retrieve, patch(__name__ + ".plan_intake", return_value={}), patch(
        __name__ + ".preview_save_readiness", return_value={"writes": 0}
    ):
        probe_published_results(date(2026, 12, 12), ledger, empty)
        retrieve.assert_called_once_with("old", older, ledger[0], empty[0])
        assert days.call_args.kwargs["max_dates"] == 2
    with patch("jra_result.iter_published_result_days", return_value=iter([{newest: "new"}, {older: "old"}])), patch(
        "jra_result.candidate_from_url"
    ) as retrieve:
        probe_published_results(date(2026, 12, 12), ledger, [["レースID"], [older]])
        retrieve.assert_not_called()


def test_past_save_selection():
    from datetime import date
    from unittest.mock import patch
    day = date(2026, 12, 12)
    first, second = "2026-12-06-HANSHIN-01", "2026-12-06-HANSHIN-05"
    ledger = [["レースID"]]
    with patch("jra_result.iter_published_result_days", return_value=iter([{first:"first",second:"second"}])) as days, patch(
        "jra_result.candidate_from_url", return_value={"race":[],"runners":[]}
    ) as fetch, patch(__name__+".plan_intake", return_value={}), patch(
        __name__+".preview_save_readiness", side_effect=[{"save_readiness":"held_validation","writes":0},{"save_readiness":"preflight_pass","writes":0}]
    ):
        assert probe_published_results(day, ledger, ledger, past_only=True) == (second, "second")
        days.assert_called_once_with(date(2026,12,11),check_previous_day=True,max_lookback_days=6,max_dates=2)
        assert fetch.call_count == 2
    with patch("jra_result.iter_published_result_days", return_value=iter([{"2026-12-12-HANSHIN-01":"today"}])), patch(
        "jra_result.candidate_from_url"
    ) as fetch:
        try:
            probe_published_results(day,ledger,ledger,past_only=True)
        except ValueError:
            fetch.assert_not_called()
        else:
            raise AssertionError("Same-day result accepted in past-only selection")


def preview_save_readiness(day, races, runners, candidate):
    """Exercise the real save preflight with a deliberately non-writing sink."""
    from jra_result import validate_past_result_write
    from save_result import RACE_TAB, RUNNERS_TAB, save_result

    class PreviewWriteBoundary(Exception):
        pass

    key = str(candidate["race"][races[0].index("レースID")]).strip()
    try:
        validate_past_result_write(key, today=day)
    except ValueError as exc:
        return {"save_readiness": "held_date", "save_reason": str(exc),
                "writes": 0}

    def stop_before_write(_requests):
        raise PreviewWriteBoundary()

    try:
        receipt = save_result(candidate, lambda: (races, runners),
                              {RACE_TAB: 1, RUNNERS_TAB: 2}, stop_before_write)
    except PreviewWriteBoundary:
        return {"save_readiness": "preflight_pass", "writes": 0}
    except ValueError as exc:
        return {"save_readiness": "held_validation", "save_reason": str(exc),
                "writes": 0}
    if receipt.get("already_saved") and receipt.get("writes") == 0:
        return {"save_readiness": "already_saved", "writes": 0}
    raise AssertionError("Unexpected read-only preflight outcome")


def test_preview_save_readiness():
    from datetime import date

    day = date(2026, 12, 12)
    key = "2026-12-05-NAKAYAMA-06"
    rh = ["レースID", "頭数", "取得日", "出典URL", "検証状態"]
    hh = ["レースID", "馬ID", "馬番", "馬名", "着順", "取得日", "出典URL"]
    url = "https://example.test/result"
    race = [key, 2, "2026-12-12", url, "候補"]
    horses = [[key, f"202410000{i}", i, f"馬{i}", i, race[2], url] for i in (1, 2)]
    candidate = {"race": race, "runners": horses}
    assert preview_save_readiness(day, [rh], [hh], candidate) == {
        "save_readiness": "preflight_pass", "writes": 0}
    assert preview_save_readiness(day, [rh, race], [hh, *horses], candidate)["save_readiness"] == "already_saved"
    assert preview_save_readiness(day, [rh, race], [hh, horses[0]], candidate)["save_readiness"] == "held_validation"
    duplicate = [horses[0], [horses[1][0], horses[0][1], *horses[1][2:]]]
    assert preview_save_readiness(day, [rh], [hh], {"race": race, "runners": duplicate})["save_readiness"] == "held_validation"
    assert preview_save_readiness(date(2026, 12, 5), [rh], [hh], candidate)["save_readiness"] == "held_date"
    assert preview_save_readiness(date(2026, 12, 4), [rh], [hh], candidate)["save_readiness"] == "held_date"
    return 6


def probe_published_results(day, races, runners, *, past_only=False, continue_probe=None):
    """Prove one unsaved result can be retrieved and checked against both ledgers.

    A past-only preflight is read-only and does not authorize the scheduled writer.
    Recheck its selected key before any separate, guarded intake.
    Presence in both ledgers is a key-level observation, not row completeness;
    a key present on either side is excluded from the new-result selection.
    """
    from jra_result import SourceRetrievalError, candidate_from_url, iter_published_result_days

    probe_closed = False
    def may_continue(stage):
        nonlocal probe_closed
        if continue_probe is None or continue_probe():
            return True
        probe_closed = True
        print(json.dumps({"status": "scheduled_probe_window_closed",
                          "stage": stage, "writes": 0,
                          "further_source_acquisition": "NOT_RUN"}), flush=True)
        return False

    if not may_continue("before_index"):
        return
    print(json.dumps({"stage": "official_index", "status": "started", "date": day.isoformat()}), flush=True)
    race_keys, runner_keys = (
        {str(row[table[0].index("レースID")]).strip()
         for row in table[1:] if len(row) > table[0].index("レースID")}
        for table in (races, runners))
    present = race_keys | runner_keys

    def probe_order(key):
        race = int(key[-2:])
        return (race - 1) % 4, race, key

    pending = []
    results = {}
    inspected = 0
    # Read at most two explicitly indexed dates, stopping as soon as one has
    # an unregistered key. Partial keys remain held, never overwritten.
    from datetime import timedelta
    index_day = day - timedelta(days=1) if past_only else day
    def checked_index():
        try:
            options = {"continue_listing": may_continue} if continue_probe is not None else {}
            yield from iter_published_result_days(index_day, check_previous_day=True,
                                                  max_lookback_days=6 if past_only else 7, max_dates=2,
                                                  **options)
        except SourceRetrievalError as exc:
            # The official index/meeting retrieval can fail before any
            # candidate is selected. Record a bounded, explicit failure
            # without retrying, bypassing policy or claiming no races.
            match = re.fullmatch(
                r"JRA (www\.jra\.go\.jp|app\.jra\.jp) (robots policy|result page) HTTP (\d{3}); retrieval stopped",
                str(exc))
            reason = "SOURCE_RETRIEVAL_BLOCKED"
            details = {}
            if match:
                host, stage, status = match.groups()
                reason = "ROBOTS_POLICY_UNAVAILABLE" if stage == "robots policy" else "RESULT_PAGE_UNAVAILABLE"
                details = {"host": host, "http_status": int(status)}
            print(json.dumps({"stage": "official_index", "status": "source_blocked",
                              "requested_date": day.isoformat(),
                              "inspected_dates": inspected,
                              "reason_code": reason, **details, "writes": 0}), flush=True)
            raise
    index = iter(checked_index())
    while True:
        if not may_continue("before_next_index_date"):
            return
        try:
            results = next(index)
        except StopIteration:
            if probe_closed:
                return
            break
        inspected += 1
        result_day = next(iter(results))[:10]
        print(json.dumps({"stage": "official_index", "date": result_day, "requested_date": day.isoformat(),
                          "published_results": len(results)}), flush=True)
        pending = [key for key in sorted(results, key=probe_order) if key not in present]
        listed = set(results)
        print(json.dumps({"stage": "ledger_key_check", "date": result_day,
                          "existing_or_partial": len(results) - len(pending),
                          "both_ledger_keys": len(listed & race_keys & runner_keys),
                          "race_only_keys": len(listed & (race_keys - runner_keys)),
                          "runner_only_keys": len(listed & (runner_keys - race_keys)),
                          "unregistered": len(pending)}), flush=True)
        if pending:
            break
    if not pending:
        print(json.dumps({"status": "no_unregistered_key" if inspected else "no_indexed_date",
                          "inspected_dates": inspected, "writes": 0}), flush=True)
        return

    for key in pending[:12]:
        if not may_continue("before_result_candidate"):
            return
        url = results[key]
        if past_only:
            from jra_result import validate_past_result_write
            validate_past_result_write(key, today=day)
        print(json.dumps({"stage": "official_result", "status": "started", "race_id": key,
                          "source_url": url}), flush=True)
        try:
            candidate = candidate_from_url(url, key, races[0], runners[0])
            plan = plan_intake(races, runners, candidate["race"], candidate["runners"])
        except SourceRetrievalError as exc:
            print(json.dumps({"stage": "official_result", "status": "source_blocked",
                              "race_id": key, "source_url": url,
                              "reason": str(exc), "writes": 0}), flush=True)
            # Only a confirmed missing result page is race-specific. All access
            # policy failures and other retrieval errors remain terminal.
            if re.fullmatch(r"JRA www\.jra\.go\.jp result page HTTP (404|410); retrieval stopped", str(exc)):
                continue
            raise
        except ValueError as exc:
            print(json.dumps({"status": "held", "race_id": key, "reason": str(exc)}), flush=True)
            continue
        readiness = preview_save_readiness(day, races, runners, candidate)
        print(json.dumps({"status": "candidate_verified", "race_id": key, "source_url": url,
                          "checked_at": datetime.now(ZoneInfo("Asia/Tokyo")).isoformat(),
                          **plan, **readiness}), flush=True)
        if past_only:
            if readiness.get("save_readiness") == "preflight_pass" and readiness.get("writes") == 0:
                return (key, url)
            continue
        return
    raise SystemExit("No complete candidate in the attempted JRA results; writes: 0")


SCHEDULED_WRITE_MARKER = "【定時過去1R書込許可】有効"
# Dormant until the live specification separately confirms writer exclusion.
SCHEDULED_LATE_WRITE_MARKER = "【定時遅延時過去1R書込許可】有効"

def scheduled_stage_timing(stage, now, elapsed):
    """Observation only; never authorize source acquisition or a write."""
    if stage not in ("python_started", "specification_started", "specification_verified",
                     "ledgers_started", "ledgers_verified", "gate_observed"):
        raise ValueError("Unknown scheduled timing stage")
    local = now.astimezone(ZoneInfo("Asia/Tokyo"))
    nominal = local.replace(hour=19, minute=17, second=0, microsecond=0)
    return {"status": "scheduled_stage_timing", "stage": stage,
            "observed_at": local.isoformat(),
            "same_day_offset_seconds": int((local - nominal).total_seconds()),
            "python_elapsed_ms": max(0, round(elapsed * 1000)),
            "in_write_window": local.hour == 19 and 17 <= local.minute < 30}


def test_scheduled_stage_timing():
    at = datetime(2026, 12, 13, 19, 17, tzinfo=ZoneInfo("Asia/Tokyo"))
    from datetime import timedelta
    first = scheduled_stage_timing("python_started", at, 0)
    last = scheduled_stage_timing("gate_observed", at + timedelta(minutes=13), 780)
    assert first["in_write_window"] and first["python_elapsed_ms"] == 0
    assert not last["in_write_window"] and last["same_day_offset_seconds"] == 780
    assert last["python_elapsed_ms"] == 780000
    assert scheduled_stage_timing("ledgers_verified", at, 1.234)["python_elapsed_ms"] == 1234
    assert scheduled_stage_timing("specification_started", at - timedelta(minutes=1), 0)["same_day_offset_seconds"] == -60
    try:
        scheduled_stage_timing("unknown", at, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("Unexpected diagnostic stage accepted")
    print("P0_JRA_SCHEDULE_STAGE_TIMING_OK")


def scheduled_write_gate(spec, now):
    validate_spec(spec)
    local = now.astimezone(ZoneInfo("Asia/Tokyo"))
    operation = [str(row[1]) for row in spec[1:] if len(row) >= 2 and row[0] == "自動運用"]
    permission_enabled = len(operation) == 1 and operation[0].splitlines().count(SCHEDULED_WRITE_MARKER) == 1
    nominal_window = local.hour == 19 and 17 <= local.minute < 30
    # A separate exact marker is required in addition to the normal writer
    # marker. Merely mentioning it in prose, duplicating it, or omitting either
    # marker cannot enable the recovery writer. Never extend across midnight.
    late_enabled = permission_enabled and operation[0].splitlines().count(SCHEDULED_LATE_WRITE_MARKER) == 1
    late_window = (local.hour, local.minute) >= (19, 30) and local.hour < 23
    return permission_enabled, nominal_window or (late_enabled and late_window)


def scheduled_write_allowed(spec, now):
    """Fail closed without an exact live specification flag and time window."""
    return all(scheduled_write_gate(spec, now))


def run_scheduled_past_intake(spec, now, select, persist, readonly):
    """One past result at most; never switch to a write after a held candidate."""
    from jra_result import validate_past_result_write, validate_result_pair
    permission_enabled, in_write_window = scheduled_write_gate(spec, now)
    # P0 migration: a late scheduled run cannot prove a timely write.
    # Record the gate without acquiring unnecessary new official results.
    if not in_write_window:
        print(json.dumps({
            "status": "scheduled_migration_outside_window_no_source",
            "permission_enabled": permission_enabled,
            "in_write_window": False,
            "checked_at": now.astimezone(ZoneInfo("Asia/Tokyo")).isoformat(),
            "source_acquisition": "NOT_RUN", "writes": 0,
        }), flush=True)
        return
    if not permission_enabled:
        print(json.dumps({
            "status": "scheduled_write_disabled_or_outside_window",
            "permission_enabled": permission_enabled,
            "in_write_window": in_write_window,
            "checked_at": now.astimezone(ZoneInfo("Asia/Tokyo")).isoformat(),
            "writes": 0,
        }), flush=True)
        return readonly()
    selected = select()
    if selected is None:
        print(json.dumps({"status": "scheduled_no_eligible_candidate", "writes": 0}), flush=True)
        return
    key, url = selected
    validate_past_result_write(key, today=now.astimezone(ZoneInfo("Asia/Tokyo")).date())
    validate_result_pair(url)
    return persist(source_url=url, expected_key=key, write=True, scheduled_write=True)


def late_recovery_allowed(now, day):
    local = now.astimezone(ZoneInfo("Asia/Tokyo"))
    return local.date() == day and (local.hour, local.minute) >= (19, 30) and local.hour < 23


def run_late_past_readonly_recovery(now, clock, read_races, read_runners, probe):
    """Recover one past-only preflight from a delayed schedule, never write.

    This is a distinct read-only route; the scheduled writer's permission and
    time window are unchanged. Check the deadline before each ledger and probe.
    """
    day = now.astimezone(ZoneInfo("Asia/Tokyo")).date()
    def allowed():
        return late_recovery_allowed(clock(), day)
    def held(stage):
        print(json.dumps({"status": "late_past_readonly_recovery_held",
                          "stage": stage, "writes": 0}), flush=True)
        return None
    if not late_recovery_allowed(now, day) or not allowed():
        return held("before_race_ledger")
    races = read_races()
    if not allowed():
        return held("before_runner_ledger")
    runners = read_runners()
    if not allowed():
        return held("before_probe")
    print(json.dumps({"status": "late_past_readonly_recovery_started",
                      "date": day.isoformat(), "writes": 0,
                      "scheduled_writer": "NOT_RUN"}, sort_keys=True), flush=True)
    selected = probe(day, races, runners, past_only=True, continue_probe=allowed)
    if selected:
        key, url = selected
        from jra_result import validate_past_result_write, validate_result_pair
        validate_past_result_write(key, today=day)
        validate_result_pair(url)
        print(json.dumps({"status": "past_save_candidate", "race_id": key,
                          "source_url": url, "writes": 0,
                          "scheduled_writer": "NOT_RUN"}), flush=True)
    return selected


def test_late_past_readonly_recovery():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import Mock
    start = datetime(2026, 12, 15, 20, 55, tzinfo=ZoneInfo("Asia/Tokyo"))
    end = start.replace(hour=23, minute=0)
    key = "2026-12-05-CHUKYO-09"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010920261205/8A"
    for times, expected_reads, expected_stage in (
            ([end], 0, "before_race_ledger"),
            ([start,end], 1, "before_runner_ledger"),
            ([start,start,end], 2, "before_probe")):
        races, runners, probe = Mock(), Mock(), Mock()
        log = StringIO()
        with redirect_stdout(log):
            assert run_late_past_readonly_recovery(start, Mock(side_effect=times),
                                                  races,runners,probe) is None
        assert races.call_count + runners.call_count == expected_reads
        probe.assert_not_called()
        assert json.loads(log.getvalue())["stage"] == expected_stage
    races, runners = Mock(return_value=[["race"]]), Mock(return_value=[["runner"]])
    def probe(day, a, b, *, past_only, continue_probe):
        assert day == start.date() and past_only is True
        assert a == [["race"]] and b == [["runner"]]
        assert continue_probe()
        return key,url
    log = StringIO()
    with redirect_stdout(log):
        assert run_late_past_readonly_recovery(start, Mock(return_value=start),
                                              races,runners,probe) == (key,url)
    assert json.loads(log.getvalue().splitlines()[-1]) == {
        "status":"past_save_candidate","race_id":key,"source_url":url,
        "writes":0,"scheduled_writer":"NOT_RUN"}
    for outside in (start.replace(hour=19,minute=29), end,
                    start.replace(hour=0,minute=0)):
        assert not late_recovery_allowed(outside, start.date())
    assert not late_recovery_allowed(start, start.date().replace(day=14))
    print("P0_JRA_LATE_PAST_READONLY_RECOVERY_OK")


def read_scheduled_ledgers(spec, now, read_races, read_runners, timing, clock):
    """After validating headers, recheck the P0 window before each full table."""
    def stop(observed, first_read=False):
        timing("gate_observed", observed)
        if first_read:
            print(json.dumps({"status": "scheduled_second_ledger_read_skipped",
                              "ledger_headers": "VERIFIED", "full_ledgers": "INCOMPLETE",
                              "race_ledger_read": "COMPLETED", "runner_ledger_read": "NOT_RUN",
                              "writes": 0}), flush=True)
        else:
            print(json.dumps({"status": "scheduled_full_ledger_read_skipped",
                              "ledger_headers": "VERIFIED", "full_ledgers": "NOT_RUN",
                              "writes": 0}), flush=True)
        def forbidden(*args, **kwargs):
            raise AssertionError("Outside-window callback must not be called")
        run_scheduled_past_intake(spec, observed, forbidden, forbidden, forbidden)
        return None

    if not scheduled_write_gate(spec, now)[1]:
        return stop(now)
    races = read_races()
    observed = clock()
    if not scheduled_write_gate(spec, observed)[1]:
        return stop(observed, first_read=True)
    return races, read_runners()


def read_scheduled_writer_ledgers(spec, read_races, read_runners, clock, *, append_attempted=False):
    """Bound fresh writer reads, but always permit mandatory post-append verification."""
    if append_attempted:
        return read_races(), read_runners()
    tables = []
    for stage, reader in (("before_race_ledger", read_races),
                          ("before_runner_ledger", read_runners)):
        now = clock()
        enabled, inside = scheduled_write_gate(spec, now)
        if not (enabled and inside):
            print(json.dumps({"status": "scheduled_writer_ledger_read_stopped",
                              "stage": stage, "checked_at": now.isoformat(),
                              "permission_enabled": enabled, "in_write_window": inside,
                              "race_ledger_read": "COMPLETED" if tables else "NOT_RUN",
                              "runner_ledger_read": "NOT_RUN", "writes": 0}),
                  flush=True)
            raise ValueError("Scheduled writer ledger read stopped before append")
        tables.append(reader())
    return tuple(tables)


def test_scheduled_writer_read_boundary():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import Mock
    inside = datetime(2026, 12, 12, 19, 29, 59, tzinfo=ZoneInfo("Asia/Tokyo"))
    late = inside.replace(minute=30, second=0)
    spec = [["項目", "現行仕様 V1.8"]] + [[item, "test"] for item in SPEC_ITEMS]
    op = next(row for row in spec if row[0] == "自動運用")
    for marker, times, first_called in (
            ("test", [inside], False),
            (SCHEDULED_WRITE_MARKER, [late], False),
            (SCHEDULED_WRITE_MARKER, [inside, late], True)):
        op[1] = marker
        races, runners = Mock(return_value=[["race"]]), Mock(return_value=[["runner"]])
        log = StringIO()
        with redirect_stdout(log):
            try:
                read_scheduled_writer_ledgers(spec, races, runners, Mock(side_effect=times))
            except ValueError:
                pass
            else:
                raise AssertionError("Unsafe pre-append ledger read accepted")
        assert races.call_count == int(first_called)
        runners.assert_not_called()
        event = json.loads(log.getvalue())
        assert event["writes"] == 0 and event["runner_ledger_read"] == "NOT_RUN"
        assert event["race_ledger_read"] == ("COMPLETED" if first_called else "NOT_RUN")
    op[1] = SCHEDULED_WRITE_MARKER
    races, runners = Mock(return_value=[["race"]]), Mock(return_value=[["runner"]])
    assert read_scheduled_writer_ledgers(spec, races, runners, Mock(return_value=inside)) == ([["race"]], [["runner"]])
    races.assert_called_once_with()
    runners.assert_called_once_with()
    # A closed window or revoked permission must never prevent verification
    # after an append attempt, including an unknown HTTP outcome.
    op[1] = "test"
    races.reset_mock()
    runners.reset_mock()
    clock = Mock(side_effect=AssertionError("Post-append read must not check the gate"))
    assert read_scheduled_writer_ledgers(spec, races, runners, clock, append_attempted=True) == ([["race"]], [["runner"]])
    clock.assert_not_called()
    races.assert_called_once_with()
    runners.assert_called_once_with()
    print("P0_JRA_SCHEDULED_WRITER_READ_BOUNDARY_OK")


def test_scheduled_ledger_read_gate():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import Mock
    day = datetime(2026, 12, 12, 19, 17, tzinfo=ZoneInfo("Asia/Tokyo"))
    spec = [["項目", "現行仕様 V1.8"]] + [[item, "test"] for item in SPEC_ITEMS]
    op = next(row for row in spec if row[0] == "自動運用")
    for marker in ("test", SCHEDULED_WRITE_MARKER):
        op[1] = marker
        for late in (day.replace(minute=16), day.replace(minute=30), day.replace(hour=20)):
            read_races, read_runners, timing, clock = Mock(), Mock(), Mock(), Mock()
            log = StringIO()
            with redirect_stdout(log):
                assert read_scheduled_ledgers(spec, late, read_races, read_runners, timing, clock) is None
            read_races.assert_not_called()
            read_runners.assert_not_called()
            clock.assert_not_called()
            timing.assert_called_once_with("gate_observed", late)
            events = [json.loads(line) for line in log.getvalue().splitlines()]
            assert events[0]["full_ledgers"] == "NOT_RUN"
            assert events[1]["source_acquisition"] == "NOT_RUN"
            assert events[0]["writes"] == events[1]["writes"] == 0
        for inside in (day, day.replace(minute=29, second=59)):
            read_races, read_runners = Mock(return_value=[["race"]]), Mock(return_value=[["runner"]])
            timing, clock = Mock(), Mock(return_value=inside)
            assert read_scheduled_ledgers(spec, inside, read_races, read_runners, timing, clock) == ([["race"]], [["runner"]])
            read_races.assert_called_once_with()
            read_runners.assert_called_once_with()
            clock.assert_called_once_with()
            timing.assert_not_called()
        # A full race-table response can cross the closing boundary. Do not
        # fetch the second table or treat the partial read as a complete pair.
        late = day.replace(minute=30)
        read_races, read_runners, timing = Mock(return_value=[["race"]]), Mock(), Mock()
        log = StringIO()
        with redirect_stdout(log):
            assert read_scheduled_ledgers(spec, day.replace(minute=29, second=59),
                                          read_races, read_runners, timing, Mock(return_value=late)) is None
        read_races.assert_called_once_with()
        read_runners.assert_not_called()
        timing.assert_called_once_with("gate_observed", late)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        assert events[0]["full_ledgers"] == "INCOMPLETE"
        assert events[0]["runner_ledger_read"] == "NOT_RUN"
        assert events[1]["source_acquisition"] == "NOT_RUN"
        assert events[0]["writes"] == events[1]["writes"] == 0
    print("P0_JRA_LATE_FULL_LEDGER_READ_SKIP_OK")
    print("P0_JRA_SECOND_LEDGER_BOUNDARY_OK")


def test_scheduled_probe_window_recheck():
    from contextlib import redirect_stdout
    from datetime import date
    from io import StringIO
    from unittest.mock import Mock, patch
    day = date(2026, 12, 12)
    key = "2026-12-11-HANSHIN-01"
    ledger = [["レースID"]]
    for past_only in (True, False):
        for decisions, expected_stage, index_calls in (
                ([False], "before_index", 0),
                ([True, False], "before_next_index_date", 0),
                ([True, True, False], "before_result_candidate", 1)):
            with patch("jra_result.iter_published_result_days",
                       return_value=iter([{key: "unused"}])) as index, patch(
                       "jra_result.candidate_from_url") as candidate:
                log = StringIO()
                with redirect_stdout(log):
                    assert probe_published_results(
                        day, ledger, ledger, past_only=past_only,
                        continue_probe=Mock(side_effect=decisions)) is None
                event = json.loads(log.getvalue().splitlines()[-1])
                assert event == {"status": "scheduled_probe_window_closed",
                                 "stage": expected_stage, "writes": 0,
                                 "further_source_acquisition": "NOT_RUN"}
                assert index.call_count == index_calls
                candidate.assert_not_called()
        # A candidate failure must not cause a second fetch once the window closes.
        with patch("jra_result.iter_published_result_days",
                   return_value=iter([{key: "first", "2026-12-11-HANSHIN-02": "second"}])), patch(
                   "jra_result.candidate_from_url", side_effect=ValueError("synthetic hold")) as candidate:
            with redirect_stdout(StringIO()):
                assert probe_published_results(
                    day, ledger, ledger, past_only=past_only,
                    continue_probe=Mock(side_effect=[True, True, True, False])) is None
            candidate.assert_called_once()
    # Internal generator deadline must not be reported as no indexed date.
    def closes_inside(*args, **kwargs):
        assert not kwargs["continue_listing"]("before_meeting_request")
        return iter(())
    with patch("jra_result.iter_published_result_days", side_effect=closes_inside), patch(
            "jra_result.candidate_from_url") as candidate:
        log = StringIO()
        with redirect_stdout(log):
            assert probe_published_results(day,ledger,ledger,past_only=True,
                        continue_probe=Mock(side_effect=[True,True,False])) is None
        assert "no_indexed_date" not in log.getvalue()
        assert "before_meeting_request" in log.getvalue()
        candidate.assert_not_called()
    print("P0_JRA_SCHEDULED_PROBE_WINDOW_RECHECK_OK")


def test_scheduled_past_guard():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import Mock
    day = datetime(2026, 12, 12, 19, 17, tzinfo=ZoneInfo("Asia/Tokyo"))
    spec = [["項目", "現行仕様 V1.8"]] + [[item, "test"] for item in SPEC_ITEMS]
    op = next(row for row in spec if row[0] == "自動運用")
    key = "2026-12-05-CHUKYO-09"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010920261205/8A"
    select, persist, readonly = Mock(return_value=(key,url)), Mock(), Mock()
    log = StringIO()
    with redirect_stdout(log):
        run_scheduled_past_intake(spec, day, select, persist, readonly)
    assert json.loads(log.getvalue()) == {
        "status": "scheduled_write_disabled_or_outside_window",
        "permission_enabled": False, "in_write_window": True,
        "checked_at": day.isoformat(), "writes": 0,
    }
    readonly.assert_called_once_with()
    select.assert_not_called()
    persist.assert_not_called()
    readonly.reset_mock()
    for marker in ("test", SCHEDULED_WRITE_MARKER):
        op[1] = marker
        for late in (day.replace(minute=16), day.replace(minute=30), day.replace(hour=20)):
            log = StringIO()
            with redirect_stdout(log):
                run_scheduled_past_intake(spec, late, select, persist, readonly)
            assert json.loads(log.getvalue()) == {
                "status": "scheduled_migration_outside_window_no_source",
                "permission_enabled": marker == SCHEDULED_WRITE_MARKER, "in_write_window": False,
                "checked_at": late.isoformat(), "source_acquisition": "NOT_RUN", "writes": 0,
            }
    readonly.assert_not_called()
    select.assert_not_called()
    persist.assert_not_called()
    op[1] = SCHEDULED_WRITE_MARKER
    print("P0_JRA_LATE_SCHEDULE_NO_SOURCE_OK")
    for invalid in (day.replace(minute=16), day.replace(minute=30), day.replace(hour=20)):
        assert not scheduled_write_allowed(spec, invalid)
    assert scheduled_write_allowed(spec, day)
    run_scheduled_past_intake(spec, day, select, persist, readonly)
    persist.assert_called_once_with(source_url=url, expected_key=key, write=True, scheduled_write=True)
    persist.reset_mock()
    for candidate in (None, ("2026-12-12-CHUKYO-09",url), ("2026-12-13-CHUKYO-09",url), (key,"https://example.test/result")):
        try:
            run_scheduled_past_intake(spec, day, Mock(return_value=candidate), persist, readonly)
        except ValueError:
            pass
        persist.assert_not_called()
    op[1] = SCHEDULED_WRITE_MARKER + "\n" + SCHEDULED_WRITE_MARKER
    assert not scheduled_write_allowed(spec, day)


def test_opt_in_late_scheduled_writer():
    from unittest.mock import Mock
    spec = [["項目", "現行仕様 V1.8"]] + [[item, "test"] for item in SPEC_ITEMS]
    op = next(row for row in spec if row[0] == "自動運用")
    nominal = datetime(2026, 12, 15, 19, 17, tzinfo=ZoneInfo("Asia/Tokyo"))
    first = nominal.replace(minute=30)
    last = nominal.replace(hour=22, minute=59, second=59)
    cutoff = nominal.replace(hour=23, minute=0)
    late = nominal.replace(hour=20, minute=55)
    both = SCHEDULED_WRITE_MARKER + "\n" + SCHEDULED_LATE_WRITE_MARKER
    for invalid in ("test", SCHEDULED_WRITE_MARKER, SCHEDULED_LATE_WRITE_MARKER,
                    both + "\n" + SCHEDULED_LATE_WRITE_MARKER,
                    both + "\n" + SCHEDULED_WRITE_MARKER,
                    SCHEDULED_WRITE_MARKER + "\n説明: " + SCHEDULED_LATE_WRITE_MARKER):
        op[1] = invalid
        for observed in (first, late, last, cutoff):
            assert not scheduled_write_allowed(spec, observed)
    op[1] = both
    for observed in (nominal, first, late, last):
        assert scheduled_write_allowed(spec, observed)
    for observed in (nominal.replace(minute=16), cutoff, nominal.replace(hour=0)):
        assert not scheduled_write_allowed(spec, observed)
    key = "2026-12-05-CHUKYO-09"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010920261205/8A"
    select, persist, readonly = Mock(return_value=(key, url)), Mock(), Mock()
    run_scheduled_past_intake(spec, late, select, persist, readonly)
    persist.assert_called_once_with(source_url=url, expected_key=key, write=True, scheduled_write=True)
    readonly.assert_not_called()
    # The existing fresh specification checks at source/append use the same
    # predicate; removal of either marker immediately disables the late path.
    op[1] = SCHEDULED_WRITE_MARKER
    assert not scheduled_write_allowed(spec, late)
    assert scheduled_write_allowed(spec, nominal)
    print("P0_JRA_OPT_IN_LATE_WRITER_GATE_OK")


def main(candidate_path=None, source_url=None, expected_key=None, verify_saved=False, write=False, verify_replay=False, mobile_result_url=None, verify_writer=False, scheduled_probe=False, past_probe=False, scheduled_intake=False, scheduled_write=False):
    timing_start = time.monotonic()
    def timing(stage, observed=None):
        if scheduled_intake:
            print(json.dumps(scheduled_stage_timing(
                stage, observed or datetime.now(ZoneInfo("Asia/Tokyo")),
                time.monotonic() - timing_start), sort_keys=True), flush=True)
    timing("python_started")
    if write:
        from jra_result import validate_past_result_write

        if not (source_url and expected_key):
            raise ValueError("Writing requires an official result URL and the expected race ID")
        validate_past_result_write(expected_key)

    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from requests import RequestException
    if not all(os.environ.get(x) for x in ("GOOGLE_SERVICE_ACCOUNT_JSON", "JRA_SHEET_ID")):
        raise SystemExit("Required repository secrets missing")

    def report(stage, status, **details):
        if source_url or scheduled_probe or past_probe or scheduled_intake:
            print(json.dumps({"stage": stage, "status": status,
                              "race_id": expected_key, **details}, ensure_ascii=False),
                  file=sys.stderr, flush=True)
    scope = "https://www.googleapis.com/auth/spreadsheets"
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=[scope if write or verify_writer else scope + ".readonly"])
    session = AuthorizedSession(credentials)
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + os.environ["JRA_SHEET_ID"]
    def read(a1):
        try:
            response = session.get(base + "/values/" + quote(a1, safe=""),
                                   params={"valueRenderOption": "UNFORMATTED_VALUE"} if write or verify_replay else None,
                                   timeout=30)
        except RequestException:
            raise SystemExit("Sheets read response unavailable") from None
        if response.status_code != 200:
            raise SystemExit(f"Sheets read failed: HTTP {response.status_code}")
        return response.json().get("values", [])
    timing("specification_started")
    report("specification", "started")
    specification = read("'現行仕様'!A1:B13")
    validate_spec(specification)
    report("specification", "verified")
    timing("specification_verified")
    if scheduled_write and (not write or not scheduled_write_allowed(specification, datetime.now(ZoneInfo("Asia/Tokyo")))):
        raise ValueError("Scheduled write authorization absent or outside window")
    if verify_writer:
        # Fingerprint only the principal, never the credential JSON or token.
        # The owner can compare against a locally hashed sharing-list address.
        import hashlib
        principal = credentials.service_account_email.strip().lower()
        print("Writer principal SHA256: " + hashlib.sha256(principal.encode("utf-8")).hexdigest(), flush=True)
        print(json.dumps(probe_writer(read, session, base), sort_keys=True))
        return
    timing("ledgers_started")
    report("ledgers", "started")
    for tab in ("全レース台帳", "全出走馬成績"):
        if read(f"'{tab}'!A1:A1") != [["レースID"]]:
            raise SystemExit("Ledger header check failed")
    append_attempted = False
    def read_ledgers():
        read_races = lambda: read("'全レース台帳'!A:Z")
        read_runners = lambda: read("'全出走馬成績'!A:AA")
        if scheduled_write:
            return read_scheduled_writer_ledgers(
                specification, read_races, read_runners,
                lambda: datetime.now(ZoneInfo("Asia/Tokyo")),
                append_attempted=append_attempted)
        return read_races(), read_runners()

    report("ledger_headers", "verified")
    if scheduled_intake:
        now = datetime.now(ZoneInfo("Asia/Tokyo"))
        if late_recovery_allowed(now, now.date()) and not scheduled_write_allowed(specification, now):
            return run_late_past_readonly_recovery(
                now, lambda: datetime.now(ZoneInfo("Asia/Tokyo")),
                lambda: read("'全レース台帳'!A:Z"),
                lambda: read("'全出走馬成績'!A:AA"),
                probe_published_results)
        tables = read_scheduled_ledgers(
            specification, now,
            lambda: read("'全レース台帳'!A:Z"), lambda: read("'全出走馬成績'!A:AA"),
            timing, lambda: datetime.now(ZoneInfo("Asia/Tokyo")))
        if tables is None:
            return
        races, runners = tables
    else:
        races, runners = read_ledgers()
    report("ledgers", "verified")
    timing("ledgers_verified")

    if scheduled_intake:
        now = datetime.now(ZoneInfo("Asia/Tokyo"))
        timing("gate_observed", now)
        def continue_probe():
            current = datetime.now(ZoneInfo("Asia/Tokyo"))
            return current.date() == now.date() and scheduled_write_gate(specification, current)[1]
        return run_scheduled_past_intake(specification, now,
            lambda: probe_published_results(now.date(), races, runners, past_only=True,
                                            continue_probe=continue_probe),
            main, lambda: probe_published_results(now.date(), races, runners,
                                                  continue_probe=continue_probe))

    if scheduled_probe or past_probe:
        selected = probe_published_results(datetime.now(ZoneInfo("Asia/Tokyo")).date(), races, runners, past_only=past_probe)
        if past_probe and selected:
            print(json.dumps({"status": "past_save_candidate", "race_id": selected[0], "source_url": selected[1], "writes": 0}), flush=True)
        return selected

    def read_official_candidate():
        from jra_result import candidate_from_url

        report("official_source", "started", source_url=source_url)
        candidate = candidate_from_url(
            source_url, expected_key, races[0], runners[0], mobile_result_url=mobile_result_url,
        )
        report("official_source", "verified", source_url=source_url,
               verified_runner_rows=len(candidate["runners"]),
               observation_completed_at=datetime.now(ZoneInfo("Asia/Tokyo")).isoformat())
        return candidate

    if write:
        from save_result import (RACE_TAB, RUNNERS_TAB, WriteOutcomeUnknown,
                                 PostWriteVerificationUnconfirmed)

        if scheduled_write and not scheduled_write_allowed(
                read("'現行仕様'!A1:B13"), datetime.now(ZoneInfo("Asia/Tokyo"))):
            raise ValueError("Scheduled write authorization revoked or window closed; no source reacquisition")
        candidate = read_official_candidate()
        race = dict(zip(races[0], candidate["race"]))
        if race["開催日"] >= race["取得日"]:
            raise ValueError("Writes are limited to dates before the current JRA day")
        race["検証状態"] = race["検証状態"].replace("掲載全頭候補", "掲載全頭確認・公式馬ID")
        candidate["race"] = [race[field] for field in races[0]]
        response = session.get(base, params={"fields": "sheets.properties(sheetId,title)"}, timeout=30)
        if response.status_code != 200:
            raise SystemExit(f"Sheets metadata read failed: HTTP {response.status_code}")
        sheet_ids = {p["title"]: p["sheetId"] for item in response.json()["sheets"]
                     if (p := item["properties"])["title"] in {RACE_TAB, RUNNERS_TAB}}

        def append(requests):
            nonlocal append_attempted
            if scheduled_write and not scheduled_write_allowed(read("'現行仕様'!A1:B13"), datetime.now(ZoneInfo("Asia/Tokyo"))):
                raise ValueError("Scheduled write authorization revoked or window closed; no append")
            append_attempted = True
            try:
                response = session.post(base + ":batchUpdate", json={"requests": requests}, timeout=30)
            except RequestException:
                raise WriteOutcomeUnknown from None
            if response.status_code in (408, 429) or response.status_code >= 500:
                raise WriteOutcomeUnknown
            if response.status_code != 200:
                raise SystemExit(f"Sheets write rejected: HTTP {response.status_code}")

        report("save_and_reread", "started", tabs=[RACE_TAB, RUNNERS_TAB])
        try:
            # Both authorized one-race modes share the same V2 comparison.
            # The scheduled permission/time gate still runs before append.
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
            from sport_adapter import save_with_v2
            receipt = save_with_v2(candidate, read_ledgers, sheet_ids, append)
        except PostWriteVerificationUnconfirmed as exc:
            report("save_and_reread", "write_outcome_unconfirmed",
                   tabs=[RACE_TAB, RUNNERS_TAB], append_attempted=True,
                   verified_writes=0, actual_writes_unknown=True,
                   response_unknown=exc.response_unknown,
                   verification_error_type=exc.error_type,
                   retry_requires_ledger_inspection=True)
            raise
        report("save_and_reread", "verified", tabs=[RACE_TAB, RUNNERS_TAB], **receipt)
        print(json.dumps(receipt, sort_keys=True))
        return
    if verify_saved:
        from jra_result import candidate_from_url
        observer = None
        if verify_replay and expected_key:
            # Existing exact-race replay only. The old verification succeeds first;
            # V2 sees the same candidate and cannot fetch or write again.
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
            from sport_adapter import report_verified_replay
            observer = report_verified_replay
        print(json.dumps(verify_saved_result(races, runners, candidate_from_url,
                                           verify_replay, expected_key,
                                           on_verified=observer), sort_keys=True))
        return
    if source_url:
        candidate = read_official_candidate()
        report("save_and_reread", "not_attempted")
    elif candidate_path:
        with open(candidate_path, encoding="utf-8") as handle:
            candidate = json.load(handle)
    if source_url or candidate_path:
        if not isinstance(candidate, dict) or set(candidate) != {"race", "runners"}:
            raise ValueError("Unexpected candidate file schema")
        print(json.dumps(plan_intake(races, runners, candidate["race"], candidate["runners"]), sort_keys=True))
        return
    report = audit_ledgers(races, runners)
    print(json.dumps(report, sort_keys=True))
    if any(v for k,v in report.items() if k not in ("races", "runner_rows")):
        raise SystemExit("Ledger quality anomalies detected; no writes performed")
    print("Specification and ledger structural checks: OK; no writes performed")


def accept_past_save(expected_key, select, persist, *, today=None):
    """One explicitly authorized race only, with a fresh read-only selection.

    The caller names the candidate selected by the preceding preflight; a fresh
    selection must still match before the existing guarded writer is invoked.
    A late scheduled read-only recovery candidate follows the same explicit
    one-race acceptance; neither the candidate log nor a late run grants write permission.
    A preflight does not reserve the race key: if another writer changes the
    next candidate before acceptance, hold rather than write a different key.
    """
    from jra_result import validate_past_result_write, validate_result_pair
    validate_past_result_write(expected_key, today=today)
    selected = select()
    if selected is None or selected[0] != expected_key:
        raise ValueError("Fresh selection did not match the explicitly authorized race; no writes")
    key, url = selected
    validate_result_pair(url)
    return persist(source_url=url, expected_key=key, write=True)


def test_connected_past_save():
    from datetime import date
    from unittest.mock import Mock
    day = date(2026, 12, 12)
    key = "2026-12-05-CHUKYO-09"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010920261205/8A"
    select = Mock(return_value=(key, url))
    persist = Mock()
    accept_past_save(key, select, persist, today=day)
    select.assert_called_once_with()
    persist.assert_called_once_with(source_url=url, expected_key=key, write=True)
    for expected, candidate in [
        ("2026-12-12-CHUKYO-09", (key,url)),
        ("2026-12-13-CHUKYO-09", (key,url)),
        (key, None), (key, ("2026-12-05-CHUKYO-10",url)),
        (key, (key,"https://example.test/result")),
    ]:
        select = Mock(return_value=candidate)
        persist = Mock()
        try:
            accept_past_save(expected, select, persist, today=day)
        except ValueError:
            persist.assert_not_called()
        else:
            raise AssertionError("Unsafe connected intake was not rejected")


def prediction_time_check(observed_at, predicted_at, start_at):
    """Check temporal eligibility only; never grant publication or training approval."""
    from datetime import datetime, timedelta
    try:
        times = [datetime.fromisoformat(v) for v in (observed_at, predicted_at, start_at)]
        if any(t.utcoffset() != timedelta(hours=9) for t in times):
            return "HOLD_UNKNOWN_TIME"
    except (ValueError, TypeError):
        return "HOLD_UNKNOWN_TIME"
    observed, predicted, start = times
    if predicted >= start or observed >= start:
        return "HOLD_POST_START"
    if observed > predicted:
        return "HOLD_AFTER_PREDICTION"
    return "TIME_PASS"



def test_prediction_time_check():
    """Regression cases for temporal eligibility."""
    p = "2026-11-28T12:00:00+09:00"
    s = "2026-11-28T12:30:00+09:00"
    cases = [
        (p, p, s, "TIME_PASS"),
        ("2026-11-28T11:59:59+09:00", p, s, "TIME_PASS"),
        ("2026-11-28T12:00:01+09:00", p, s, "HOLD_AFTER_PREDICTION"),
        (s, p, s, "HOLD_POST_START"),
        (p, s, s, "HOLD_POST_START"),
        ("2026-11-28T12:30:01+09:00", p, s, "HOLD_POST_START"),
        (None, p, s, "HOLD_UNKNOWN_TIME"),
        ("2026-11-28T11:00:00", p, s, "HOLD_UNKNOWN_TIME"),
        ("invalid", p, s, "HOLD_UNKNOWN_TIME"),
        (p, p, None, "HOLD_UNKNOWN_TIME"),
    ]
    for observed, predicted, start, expected in cases:
        actual = prediction_time_check(observed, predicted, start)
        if actual != expected:
            raise AssertionError((observed, predicted, start, expected, actual))
    return len(cases)



def prediction_identity_check(expected, observed):
    """Compare canonical race, entrant number and verified identity keys."""
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return "HOLD_UNKNOWN_IDENTITY"
    for key in ("race_id", "entrant_number", "entrant_id"):
        left, right = expected.get(key), observed.get(key)
        if key == "entrant_number":
            valid = all(type(v) is int and 1 <= v <= 18 for v in (left, right))
        else:
            valid = all(isinstance(v, str) and v.strip() and v == v.strip() for v in (left, right))
        if not valid:
            return "HOLD_UNKNOWN_IDENTITY"
        if left != right:
            return "HOLD_IDENTITY_MISMATCH"
    return "IDENTITY_MATCH"


def test_prediction_identity_check():
    base = {"race_id": "race-a", "entrant_number": 1, "entrant_id": "000001"}
    cases = [(base, "IDENTITY_MATCH"),
             (dict(base, race_id="race-b"), "HOLD_IDENTITY_MISMATCH"),
             (dict(base, entrant_number=2), "HOLD_IDENTITY_MISMATCH"),
             (dict(base, entrant_id="000002"), "HOLD_IDENTITY_MISMATCH"),
             (dict(base, entrant_id=None), "HOLD_UNKNOWN_IDENTITY"),
             (dict(base, entrant_number=True), "HOLD_UNKNOWN_IDENTITY"),
             (dict(base, entrant_number=19), "HOLD_UNKNOWN_IDENTITY"),
             (dict(base, entrant_number=0), "HOLD_UNKNOWN_IDENTITY")]
    for observed, expected in cases:
        actual = prediction_identity_check(base, observed)
        if actual != expected:
            raise AssertionError((observed, expected, actual))
    return len(cases)



def prediction_input_check(expected, observed, observed_at, predicted_at, start_at, phase, *, acquired_at=None):
    """Candidate eligibility only; provenance and official approval remain separate."""
    if phase != "pre_race":
        return "HOLD_NON_PRE_RACE"
    identity = prediction_identity_check(expected, observed)
    if identity != "IDENTITY_MATCH":
        return identity
    timing = prediction_acquisition_check(observed_at, acquired_at, predicted_at, start_at)
    if timing != "TIME_PASS":
        return timing
    return "CANDIDATE_ONLY"


def test_prediction_input_check():
    base = {"race_id": "race-a", "entrant_number": 1, "entrant_id": "000001"}
    p = "2026-11-28T12:00:00+09:00"
    s = "2026-11-28T12:30:00+09:00"
    cases = [
        (base, p, "pre_race", "CANDIDATE_ONLY"),
        (base, p, "result", "HOLD_NON_PRE_RACE"),
        (base, p, None, "HOLD_NON_PRE_RACE"),
        (dict(base, race_id="race-b"), p, "pre_race", "HOLD_IDENTITY_MISMATCH"),
        (base, s, "pre_race", "HOLD_POST_START"),
        (base, None, "pre_race", "HOLD_UNKNOWN_TIME"),
        (base, "2026-11-28T12:01:00+09:00", "pre_race", "HOLD_AFTER_PREDICTION"),
    ]
    for observed, stamp, phase, expected in cases:
        actual = prediction_input_check(base, observed, stamp, p, s, phase, acquired_at=stamp)
        if actual != expected:
            raise AssertionError((expected, actual))
    extra = [(None, "HOLD_UNKNOWN_TIME"), ("2026-11-28T12:00:01+09:00", "HOLD_AFTER_PREDICTION")]
    for acquired, expected in extra:
        actual = prediction_input_check(base, base, p, p, s, "pre_race", acquired_at=acquired)
        if actual != expected:
            raise AssertionError((expected, actual))
    return len(cases) + len(extra)



def prediction_acquisition_check(observed_at, acquired_at, predicted_at, start_at):
    """Require both observation and actual acquisition before prediction."""
    observation = prediction_time_check(observed_at, predicted_at, start_at)
    if observation != "TIME_PASS":
        return observation
    acquisition = prediction_time_check(acquired_at, predicted_at, start_at)
    if acquisition != "TIME_PASS":
        return acquisition
    from datetime import datetime
    if datetime.fromisoformat(acquired_at) < datetime.fromisoformat(observed_at):
        return "HOLD_ACQUISITION_ORDER"
    return "TIME_PASS"


def test_prediction_acquisition_check():
    o = "2026-11-28T11:00:00+09:00"
    p = "2026-11-28T12:00:00+09:00"
    s = "2026-11-28T12:30:00+09:00"
    cases = [(o, "TIME_PASS"), (p, "TIME_PASS"),
             (None, "HOLD_UNKNOWN_TIME"),
             ("2026-11-28T10:59:59+09:00", "HOLD_ACQUISITION_ORDER"),
             ("2026-11-28T12:00:01+09:00", "HOLD_AFTER_PREDICTION"),
             (s, "HOLD_POST_START")]
    for acquired, expected in cases:
        actual = prediction_acquisition_check(o, acquired, p, s)
        if actual != expected:
            raise AssertionError((acquired, expected, actual))
    return len(cases)


def prediction_feature_coverage(expected, observations, required, predicted_at, start_at):
    """Read-only candidate coverage; never grants training or publication approval."""
    states = {}
    for name in dict.fromkeys(required):
        item = observations.get(name)
        if not isinstance(item, dict) or item.get("value") is None or item.get("value") == "":
            states[name] = "HOLD_MISSING"
            continue
        states[name] = prediction_input_check(
            expected, item.get("identity"), item.get("observed_at"),
            predicted_at, start_at, item.get("phase"),
            acquired_at=item.get("acquired_at"))
    eligible = sum(v == "CANDIDATE_ONLY" for v in states.values())
    return {"required": len(states), "eligible": eligible, "states": states,
            "complete": bool(states) and eligible == len(states),
            "trainingAllowed": False, "publicationAllowed": False}


def test_prediction_feature_coverage():
    identity = {"race_id": "fixture", "entrant_number": 1, "entrant_id": "000001"}
    p = "2026-11-28T12:00:00+09:00"
    s = "2026-11-28T12:30:00+09:00"
    item = {"identity": identity, "value": 0, "observed_at": p,
            "acquired_at": p, "phase": "pre_race"}
    result = prediction_feature_coverage(identity, {"a": item, "b": dict(item, phase="result")},
                                         ["a", "b", "c"], p, s)
    assert result["eligible"] == 1 and result["required"] == 3
    assert result["states"] == {"a": "CANDIDATE_ONLY", "b": "HOLD_NON_PRE_RACE", "c": "HOLD_MISSING"}
    assert not result["complete"] and not result["trainingAllowed"] and not result["publicationAllowed"]
    assert prediction_feature_coverage(identity, {"a": item}, ["a"], p, s)["complete"]
    assert not prediction_feature_coverage(identity, {}, [], p, s)["complete"]
    return 3


def prediction_race_coverage(race_id, roster, observations, required, predicted_at, start_at):
    """Audit required features for every entrant in the trusted pre-race roster.

    Observations are grouped by integer entrant number. The caller supplies
    the complete roster and the required features for this race's conditions.
    """
    required = tuple(dict.fromkeys(required))
    entrants = {}
    entrant_ids = set()
    race_state = prediction_time_check(predicted_at, predicted_at, start_at)
    if race_state == "TIME_PASS":
        race_state = "CANDIDATE_ONLY" if roster and required else "HOLD_MISSING"
    for identity in roster:
        if prediction_identity_check(identity, identity) != "IDENTITY_MATCH":
            race_state = "HOLD_UNKNOWN_IDENTITY"
            break
        number = identity["entrant_number"]
        entrant_id = identity["entrant_id"]
        if identity["race_id"] != race_id or number in entrants or entrant_id in entrant_ids:
            race_state = "HOLD_IDENTITY_MISMATCH"
            break
        entrant_ids.add(entrant_id)
        entrants[number] = prediction_feature_coverage(
            identity, observations.get(number, {}), required, predicted_at, start_at)
    else:
        if race_state == "CANDIDATE_ONLY" and not all(row["complete"] for row in entrants.values()):
            race_state = "HOLD_INCOMPLETE_FEATURES"
    return {
        "state": race_state,
        "entrants": entrants,
        "trainingAllowed": False,
        "publicationAllowed": False,
    }


def test_prediction_race_coverage():
    predicted = "2026-11-28T12:00:00+09:00"
    start = "2026-11-28T12:30:00+09:00"
    first = {"race_id": "fixture", "entrant_number": 1, "entrant_id": "000001"}
    second = dict(first, entrant_number=2, entrant_id="000002")
    roster = [first, second]
    feature = {"identity": first, "value": 0, "phase": "pre_race",
               "observed_at": predicted, "acquired_at": predicted}
    second_feature = dict(feature, identity=second)
    observations = {1: {"form": feature}, 2: {"form": second_feature}}

    def audit(entries=roster, data=observations, cutoff=start):
        return prediction_race_coverage("fixture", entries, data, ["form"], predicted, cutoff)

    complete = audit()
    assert complete["state"] == "CANDIDATE_ONLY"
    assert not complete["trainingAllowed"] and not complete["publicationAllowed"]
    for replacement, reason in (
        ({}, "HOLD_MISSING"),
        ({"form": feature}, "HOLD_IDENTITY_MISMATCH"),
        ({"form": dict(second_feature, acquired_at=start)}, "HOLD_POST_START"),
    ):
        report = audit(data={1: observations[1], 2: replacement})
        assert report["state"] == "HOLD_INCOMPLETE_FEATURES"
        assert report["entrants"][2]["states"]["form"] == reason
    assert audit(entries=[first, dict(second, entrant_id=first["entrant_id"])])["state"] == "HOLD_IDENTITY_MISMATCH"
    assert audit(entries=[first, first])["state"] == "HOLD_IDENTITY_MISMATCH"
    assert audit(entries=[])["state"] == "HOLD_MISSING"
    assert audit(cutoff=predicted)["state"] == "HOLD_POST_START"
    return 8


def sheet_capture_time(value):
    """Parse an explicit JST timestamp, preserving its recorded precision."""
    from datetime import datetime, timedelta
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(?::[0-9]{2})? JST", value):
        value = value.removesuffix(" JST") + "+09:00"
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.utcoffset() != timedelta(hours=9):
        return None
    return stamp.isoformat()



def jra_past_form_audit(race_id, race_day, roster, expected_count, form_rows, predicted_at, start_at):
    """Join the official pre-race card to saved historical snapshots by horse ID.

    The roster must come from the official card, with identity already verified.
    Form rows use the existing 出走馬データ header and contain no horse numbers.
    """
    from collections import Counter, defaultdict
    from datetime import date

    if type(expected_count) is not int or not 1 <= expected_count <= 18 or len(roster) != expected_count:
        return {"state": "HOLD_INCOMPLETE_ROSTER", "entrants": {},
                "trainingAllowed": False, "publicationAllowed": False}
    numbers = [row.get("entrant_number") for row in roster]
    if (any(type(number) is not int or not 1 <= number <= 18 for number in numbers)
            or len(set(numbers)) != expected_count
            or any(row.get("race_id") != race_id for row in roster)):
        return {"state": "HOLD_IDENTITY_MISMATCH", "entrants": {},
                "trainingAllowed": False, "publicationAllowed": False}
    unknown_ids = [row["entrant_number"] for row in roster
                   if not isinstance(row.get("entrant_id"), str)
                   or not re.fullmatch(r"[0-9]{10}", row["entrant_id"])]
    known_ids = [row["entrant_id"] for row in roster
                 if row["entrant_number"] not in unknown_ids]
    # Reject duplicate known horse IDs before deriving any coverage metrics.
    # An unknown ID elsewhere must not mask a known identity collision.
    if len(known_ids) != len(set(known_ids)):
        return {"state": "HOLD_IDENTITY_MISMATCH", "entrants": {},
                "trainingAllowed": False, "publicationAllowed": False}
    fields = ("馬ID", "対象レースID", "近走日", "着順", "出典URL", "取得日時")
    if not form_rows or any(form_rows[0].count(field) != 1 for field in fields):
        raise ValueError("Past-form ledger schema missing or ambiguous")
    from urllib.parse import urlsplit

    by_id = defaultdict(list)
    matched_rows = Counter()
    rejected_rows = defaultdict(Counter)
    target_day = date.fromisoformat(race_day)
    prediction, start = map(sheet_capture_time, (predicted_at, start_at))
    for values in form_rows[1:]:
        row = dict(zip(form_rows[0], values))
        if row.get("対象レースID") != race_id:
            continue
        horse_id = row.get("馬ID")
        matched_rows[horse_id] += 1
        if not str(row.get("着順") or "").strip():
            rejected_rows[horse_id]["HOLD_MISSING_FINISH"] += 1
            continue
        try:
            prior_day = date.fromisoformat(row.get("近走日", ""))
            sources = [urlsplit(url) for url in (row.get("出典URL") or "").split()]
        except (TypeError, ValueError):
            rejected_rows[horse_id]["HOLD_INVALID_DATE_OR_SOURCE"] += 1
            continue
        if prior_day >= target_day:
            rejected_rows[horse_id]["HOLD_NON_PRIOR_RACE"] += 1
            continue
        if not sources or any(
            url.scheme != "https" or url.netloc not in ("www.jra.go.jp", "jra.go.jp") for url in sources
        ):
            rejected_rows[horse_id]["HOLD_UNVERIFIED_SOURCE"] += 1
            continue
        captured = sheet_capture_time(row.get("取得日時"))
        if not captured or captured[:10] < prior_day.isoformat():
            rejected_rows[horse_id]["HOLD_UNKNOWN_OR_INVALID_CAPTURE"] += 1
            continue
        by_id[horse_id].append((prior_day, captured, str(row["着順"]).strip()))

    observations = {}
    form_counts = {}
    numeric_finish_counts = {}
    conflicting_days = {}
    form_evidence = {}
    for identity in roster:
        if identity["entrant_number"] in unknown_ids:
            continue
        horse_id = identity["entrant_id"]
        snapshots = by_id[horse_id]
        number = identity["entrant_number"]
        finishes_by_day = defaultdict(set)
        holds = rejected_rows[horse_id].copy()
        for day, stamp, finish in snapshots:
            timing = prediction_acquisition_check(stamp, stamp, prediction, start)
            if timing == "TIME_PASS":
                finishes_by_day[day].add(finish)
            else:
                holds[timing] += 1
        conflicting_days[number] = sorted(day.isoformat() for day, finishes in finishes_by_day.items()
                                          if len(finishes) > 1)
        eligible_days = {day for day, finishes in finishes_by_day.items() if len(finishes) == 1}
        form_counts[number] = len(eligible_days)
        # A numeric finish on a distinct eligible day is a conservative lower bound
        # on completed starts; withdrawals and ambiguous outcomes do not fill five-run coverage.
        numeric_finish_counts[number] = sum(
            bool(re.fullmatch(r"[1-9][0-9]*", next(iter(finishes_by_day[day]))))
            for day in eligible_days
        )
        form_evidence[number] = {"ledgerRows": matched_rows[horse_id],
                                 "eligibleDays": len(eligible_days), "heldRows": dict(holds)}
        eligible = [(day, stamp) for day, stamp, _ in snapshots if day in eligible_days
                    and prediction_acquisition_check(stamp, stamp, prediction, start) == "TIME_PASS"]
        held = [(day, stamp) for day, stamp, _ in snapshots if day not in finishes_by_day]
        selected = max(eligible or held, default=None)
        if selected is None:
            continue
        prior_day, captured = selected
        number = identity["entrant_number"]
        observations[number] = {"past_form": {
            "identity": identity, "value": prior_day.isoformat(), "phase": "pre_race",
            "observed_at": captured, "acquired_at": captured}}
    known = [row for row in roster if row["entrant_number"] not in unknown_ids]
    report = prediction_race_coverage(race_id, known, observations, ["past_form"], prediction, start)
    if unknown_ids:
        report["state"] = "HOLD_UNKNOWN_IDENTITY"
    review = {
        "verifyHorseId": sorted(unknown_ids),
        "missingLedgerRows": sorted(number for number, evidence in form_evidence.items()
                                    if not evidence["ledgerRows"]),
        "reviewHeldForm": sorted(number for number, evidence in form_evidence.items()
                                 if evidence["ledgerRows"] and not evidence["eligibleDays"]),
        "supplementFiveNumericFinishDays": sorted(number for number, count in numeric_finish_counts.items()
                                                  if count < 5),
    }
    # Diagnostic only: do not change the existing prediction state or public schema.
    # Five distinct eligible numeric-finish days do not prove the latest five consecutive starts.
    return dict(report, rosterCount=expected_count, missingIds=unknown_ids,
                formCounts=form_counts, numericFinishDays=numeric_finish_counts,
                fiveNumericFinishCoverage={"numerator": sum(count >= 5 for count in numeric_finish_counts.values()),
                                           "denominator": expected_count},
                conflictingFormDays=conflicting_days,
                formEvidence=form_evidence, review=review)


def test_jra_past_form_audit():
    roster = [{"race_id": "2026-11-29-TOKYO-12", "entrant_number": 1, "entrant_id": "2022105102"}]
    race_id = roster[0]["race_id"]
    row = ["2022105102", race_id, "2026-11-01", "5", "https://www.jra.go.jp/JRADB/example", "2026-11-27 20:29 JST"]
    headers = ["馬ID", "対象レースID", "近走日", "着順", "出典URL", "取得日時"]

    def audit(rows, cutoff="2026-11-29 15:00 JST", count=1):
        return jra_past_form_audit(race_id, "2026-11-29", roster, count, [headers, *rows],
                                   cutoff, "2026-11-29 15:40 JST")

    assert audit([row])["state"] == "CANDIDATE_ONLY"
    assert audit([row], count=2)["state"] == "HOLD_INCOMPLETE_ROSTER"
    assert audit([row], cutoff="2026-11-27 20:00 JST")["entrants"][1]["states"]["past_form"] == "HOLD_AFTER_PREDICTION"
    assert audit([row[:2] + ["2026-11-29"] + row[3:]])["entrants"][1]["states"]["past_form"] == "HOLD_MISSING"
    partial = jra_past_form_audit(race_id, "2026-11-29",
                                  [{"race_id": race_id, "entrant_number": 2, "entrant_id": None}, *roster],
                                  2, [headers, row], "2026-11-29 15:00 JST", "2026-11-29 15:40 JST")
    assert partial["state"] == "HOLD_UNKNOWN_IDENTITY" and partial["missingIds"] == [2]
    assert partial["entrants"][1]["states"]["past_form"] == "CANDIDATE_ONLY"
    assert audit([row, row])["formCounts"] == {1: 1}
    conflict = row[:3] + ["2"] + row[4:]
    assert audit([row, conflict])["conflictingFormDays"] == {1: ["2026-11-01"]}
    assert audit([row, conflict])["state"] == "HOLD_INCOMPLETE_FEATURES"
    assert audit([row, conflict[:5] + ["2026-11-29 15:01 JST"]])["formCounts"] == {1: 1}
    assert audit([])["formEvidence"][1] == {"ledgerRows": 0, "eligibleDays": 0, "heldRows": {}}
    unknown_time = row[:5] + ["2026-11-27"]
    assert audit([unknown_time])["formEvidence"][1]["heldRows"] == {"HOLD_UNKNOWN_OR_INVALID_CAPTURE": 1}
    assert audit([row], cutoff="2026-11-27 20:00 JST")["formEvidence"][1]["heldRows"] == {"HOLD_AFTER_PREDICTION": 1}
    assert audit([])["review"]["missingLedgerRows"] == [1]
    assert audit([unknown_time])["review"]["reviewHeldForm"] == [1]
    assert partial["review"]["verifyHorseId"] == [2]
    assert partial["fiveNumericFinishCoverage"] == {"numerator": 0, "denominator": 2}
    assert audit([row, row])["numericFinishDays"] == {1: 1}
    assert audit([row])["review"]["supplementFiveNumericFinishDays"] == [1]
    five = [row[:2] + [f"2026-11-{day:02d}"] + row[3:] for day in range(1, 6)]
    assert audit(five)["fiveNumericFinishCoverage"] == {"numerator": 1, "denominator": 1}
    assert audit(five)["review"]["supplementFiveNumericFinishDays"] == []
    withdrawn = five[-1][:3] + ["取消"] + five[-1][4:]
    assert audit(five[:-1] + [withdrawn])["numericFinishDays"] == {1: 4}
    late = five[-1][:5] + ["2026-11-29 15:01 JST"]
    assert audit(five[:-1] + [late])["numericFinishDays"] == {1: 4}
    assert audit(five + [conflict])["numericFinishDays"] == {1: 4}
    duplicate = [roster[0], dict(roster[0], entrant_id=None)]
    assert jra_past_form_audit(race_id, "2026-11-29", duplicate, 2, [headers, row],
                               "2026-11-29 15:00 JST", "2026-11-29 15:40 JST")["state"] == "HOLD_IDENTITY_MISMATCH"
    duplicate_id = [roster[0], dict(roster[0], entrant_number=2)]
    for entries in (duplicate_id, [*duplicate_id, dict(roster[0], entrant_number=3, entrant_id=None)]):
        report = jra_past_form_audit(race_id, "2026-11-29", entries, len(entries), [headers, *five],
                                     "2026-11-29 15:00 JST", "2026-11-29 15:40 JST")
        assert report["state"] == "HOLD_IDENTITY_MISMATCH"
        assert not report["trainingAllowed"] and not report["publicationAllowed"]
        assert "fiveNumericFinishCoverage" not in report and not report["entrants"]
    return 26


def jra_profile_id(profile_url, card_name, profile_name):
    """Bind an independently read JRA profile heading to the racecard name."""
    from unicodedata import normalize
    from urllib.parse import parse_qs, urlsplit

    if not all(isinstance(value, str) and value.strip()
               for value in (profile_url, card_name, profile_name)):
        return None
    if normalize("NFKC", card_name).strip() != normalize("NFKC", profile_name).strip():
        return None
    try:
        source = urlsplit(profile_url)
        query = parse_qs(source.query, keep_blank_values=True)
    except ValueError:
        return None
    if (source.scheme != "https" or source.netloc not in ("www.jra.go.jp", "jra.go.jp")
            or source.path != "/JRADB/accessU.html" or source.fragment
            or set(query) != {"CNAME"} or len(query["CNAME"]) != 1):
        return None
    match = re.fullmatch(r"pw01dud[01]0([0-9]{10})/[A-F0-9]{2}", query["CNAME"][0])
    return match[1] if match else None


def test_jra_profile_id():
    name = "クロワデュノール"
    url = "https://www.jra.go.jp/JRADB/accessU.html?CNAME=pw01dud002022105102%2F98"
    assert jra_profile_id(url, name, name) == "2022105102"
    assert jra_profile_id(url.replace("dud00", "dud10"), name, name) == "2022105102"
    assert jra_profile_id(url, name, "別の馬") is None
    assert jra_profile_id(url.replace("www.jra.go.jp", "example.test"), name, name) is None
    assert jra_profile_id(url + "&CNAME=another", name, name) is None
    assert jra_profile_id(url.replace("accessU", "accessD"), name, name) is None
    return 6


def audit_past_form_file(path, *, public_summary=False):
    """Read a local export of one or more verified rosters and saved form ledgers."""
    with open(path, encoding="utf-8") as stream:
        data = json.load(stream)

    def audit(snapshot):
        return jra_past_form_audit(
            snapshot["race_id"], snapshot["race_day"], snapshot["roster"],
            snapshot["expected_count"], snapshot["form_rows"],
            snapshot["predicted_at"], snapshot["start_at"],
        )

    if public_summary and "snapshots" not in data:
        raise ValueError("Public summaries require a snapshots list with explicit race IDs")
    if "snapshots" in data:
        snapshots = data["snapshots"]
        if not isinstance(snapshots, list) or not snapshots:
            raise ValueError("Expected a nonempty snapshots list")
        reports = {}
        for snapshot in snapshots:
            key = snapshot["race_id"]
            if (not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[A-Z]+-(?:0[1-9]|1[0-2])", key)
                    or key[:10] != snapshot["race_day"] or key in reports):
                raise ValueError("Invalid or duplicate audit race ID")
            report = audit(snapshot)
            if public_summary:
                review = report.get("review")
                if review is None:
                    raise ValueError("Cannot export aggregate counts from an incomplete roster audit")
                as_of = sheet_capture_time(snapshot["predicted_at"])
                if as_of is None:
                    raise ValueError("Public aggregate requires a JST prediction cutoff")
                reports[key] = {
                    "state": report["state"],
                    "asOf": as_of,
                    "expectedCount": snapshot["expected_count"],
                    "missingIdCount": len(review.get("verifyHorseId", [])),
                    "missingFormCount": len(review.get("missingLedgerRows", [])),
                    "heldFormCount": len(review.get("reviewHeldForm", [])),
                }
            else:
                reports[key] = report
        schema = "jra-public-prediction-coverage-v1" if public_summary else "jra-prediction-audit-list-v1"
        output = {"schema": schema, "reports": reports}
    else:
        output = audit(data)
    print(json.dumps(output, ensure_ascii=False, indent=2))


def corner_position_study(races, runners, *, track, surface, distance, going, first3_cutoff=None, race_class=None):
    """Describe final-corner positions in complete races with matching conditions."""
    from collections import Counter, defaultdict

    from decimal import Decimal, InvalidOperation

    def seconds(raw):
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            return None
        return value if value.is_finite() and value > 0 else None

    cutoff = seconds(first3_cutoff)
    if first3_cutoff is not None and cutoff is None:
        raise ValueError("Expected a positive front 3F cutoff")
    race_fields = {"レースID", "競馬場", "芝ダート障害", "距離m", "馬場状態", "頭数"}
    if cutoff is not None:
        race_fields.add("前半3F")
    if race_class is not None:
        race_fields.add("クラス")
    runner_fields = {"レースID", "馬番", "着順", "4角"}
    if not races or not runners or not race_fields.issubset(races[0]) or not runner_fields.issubset(runners[0]):
        raise ValueError("Corner study ledger schema missing")
    by_key = defaultdict(list)
    for values in runners[1:]:
        row = dict(zip(runners[0], values))
        by_key[row.get("レースID")].append(row)

    def empty_counts():
        return {key: Counter(runners=0, wins=0, top_three=0)
                for key in ("1_to_4", "5_to_8", "9_plus")}

    counts = empty_counts()
    pace = {band: {"race_ids": [], "positions": empty_counts()} for band in ("at_most", "above")}
    pace_held = []
    included, held, seen = [], {}, set()
    nonstarters = {"取消", "除外", "出走取消", "競走除外"}
    for values in races[1:]:
        card = dict(zip(races[0], values))
        if (card.get("競馬場"), card.get("芝ダート障害"), str(card.get("距離m")), card.get("馬場状態")) != (
            track, surface, str(distance), going
        ):
            continue
        if race_class is not None and card.get("クラス") != race_class:
            continue
        key = card["レースID"]
        if not key or key in seen:
            raise ValueError("Duplicate or missing race key")
        seen.add(key)
        rows = by_key[key]
        starters = [row for row in rows if str(row.get("着順", "")).strip() not in nonstarters]
        numbers = [str(row.get("馬番", "")).strip() for row in rows]
        if (str(len(starters)) != str(card.get("頭数")) or not starters
                or any(not n.isdecimal() or int(n) <= 0 for n in numbers)
                or len({int(n) for n in numbers}) != len(numbers)):
            held[key] = "incomplete_roster"
            continue
        finishes = [str(row.get("着順", "")).strip() for row in starters]
        corners = [str(row.get("4角", "")).strip() for row in starters]
        if (any(not n.isdecimal() or int(n) <= 0 for n in finishes + corners)
                or sorted(int(n) for n in finishes if int(n) <= 3) != [1, 2, 3]):
            held[key] = "finish_or_corner_unusable"
            continue
        included.append(key)
        targets = [counts]
        if cutoff is not None:
            front = seconds(card.get("前半3F"))
            if front is None:
                pace_held.append(key)
            else:
                bucket = pace["at_most" if front <= cutoff else "above"]
                bucket["race_ids"].append(key)
                targets.append(bucket["positions"])
        for finish, corner in zip(map(int, finishes), map(int, corners)):
            band = "1_to_4" if corner <= 4 else "5_to_8" if corner <= 8 else "9_plus"
            for target in targets:
                target[band]["runners"] += 1
                target[band]["wins"] += finish == 1
                target[band]["top_three"] += finish <= 3
    report = {"race_ids": included, "held": held, "positions": counts}
    if cutoff is not None:
        report["pace"] = {"first3_cutoff": str(cutoff), "groups": pace, "held_race_ids": pace_held}
    return report


def test_corner_position_study():
    races = [["レースID", "競馬場", "芝ダート障害", "距離m", "馬場状態", "頭数"],
             ["race", "京都", "芝", "1200", "良", "3"]]
    runners = [["レースID", "馬番", "着順", "4角"],
               ["race", "1", "1", "2"], ["race", "2", "2", "5"],
               ["race", "3", "3", "9"], ["race", "4", "除外", ""]]
    def study(rows):
        return corner_position_study(races, rows, track="京都", surface="芝", distance=1200, going="良")
    report = study(runners)
    assert report["race_ids"] == ["race"]
    assert report["positions"]["1_to_4"]["wins"] == 1
    assert study(runners[:-2])["held"] == {"race": "incomplete_roster"}
    assert study([*runners, runners[-1]])["held"] == {"race": "incomplete_roster"}
    assert study([*runners[:3], ["race", "3", "3", ""], runners[-1]])["held"] == {"race": "finish_or_corner_unusable"}
    races[0].extend(["前半3F", "クラス"])
    races[1].extend(["34.0", "1勝クラス"])
    options = {"track": "京都", "surface": "芝", "distance": 1200, "going": "良",
               "first3_cutoff": 34, "race_class": "1勝クラス"}
    assert corner_position_study(races, runners, **options)["pace"]["groups"]["at_most"]["race_ids"] == ["race"]
    races[1][-2] = ""
    assert corner_position_study(races, runners, **options)["pace"]["held_race_ids"] == ["race"]
    assert not corner_position_study(races, runners, **dict(options, race_class="未勝利"))["race_ids"]
    return 8


def study_corner_file(path):
    with open(path, encoding="utf-8") as stream:
        snapshot = json.load(stream)
    result = corner_position_study(snapshot["races"], snapshot["runners"],
                                   **snapshot["conditions"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


def audit_prediction_result(race_id, start_at, expected_count, prediction_rows, result_rows):
    """Compare the latest saved pre-start marks with a complete official result export."""
    start = sheet_capture_time(start_at)
    if start is None or start[:10] != race_id[:10]:
        return {"state": "HOLD_UNKNOWN_START"}
    marks_by_time = {}
    for row in prediction_rows:
        if row.get("レースID") != race_id:
            continue
        stamp = sheet_capture_time(row.get("分析日時"))
        if prediction_time_check(stamp, stamp, start) == "TIME_PASS":
            marks_by_time.setdefault(stamp, []).append(row)
    if not marks_by_time:
        return {"state": "HOLD_NO_PRE_START_PREDICTION"}
    from datetime import datetime
    latest = max(marks_by_time, key=datetime.fromisoformat)
    selected = marks_by_time[latest]

    from unicodedata import normalize

    result = {}
    runners = {}
    starters = 0
    inactive = {"取消", "除外", "出走取消", "競走除外"}
    exceptions = inactive | {"中止", "競走中止", "失格"}
    for row in result_rows:
        if row.get("レースID") != race_id:
            continue
        number, finish = (str(row.get(key, "")).strip() for key in ("馬番", "着順"))
        if (not re.fullmatch(r"(?:[1-9]|1[0-8])", number) or number in result
                or not (finish in exceptions or re.fullmatch(r"(?:[1-9]|1[0-8])", finish))):
            return {"state": "HOLD_RESULT_SCHEMA"}
        starters += finish not in inactive
        result[number] = finish
        runners[number] = normalize("NFKC", str(row.get("馬名") or "")).strip()
    if not result:
        return {"state": "HOLD_RESULT_MISSING", "predicted_at": latest}
    if type(expected_count) is not int or not 1 <= expected_count <= 18 or starters != expected_count:
        return {"state": "HOLD_INCOMPLETE_ROSTER"}
    if sorted(int(place) for place in result.values() if place.isdecimal() and int(place) <= 3) != [1, 2, 3]:
        return {"state": "HOLD_AMBIGUOUS_TOP_THREE"}
    numbers = [str(row.get("馬番", "")).strip() for row in selected]
    if len(set(numbers)) != len(numbers) or any(
        not runners.get(n) or runners[n] != normalize("NFKC", str(row.get("馬名") or "")).strip()
        for n, row in zip(numbers, selected)
    ):
        return {"state": "HOLD_SELECTION_IDENTITY"}
    marks = [{"number": int(n), "mark": row.get("印"), "finish": result[n]}
             for n, row in zip(numbers, selected)]
    return {"state": "CHECKED", "predicted_at": latest, "marks": marks,
            "marked_top_three": sum(row["finish"] in ("1", "2", "3") for row in marks)}


def test_audit_prediction_result():
    key = "2026-11-28-KYOTO-11"
    older = {"レースID": key, "分析日時": "2026-11-28 12:00 JST", "馬番": "1", "馬名": "馬1", "印": "◎"}
    later = dict(older, 分析日時="2026-11-28 15:00 JST", 馬番="2", 馬名="馬2")
    after = dict(older, 分析日時="2026-11-28 15:40 JST", 馬番="3", 馬名="馬3")
    rows = [{"レースID": key, "馬番": str(n), "馬名": f"馬{n}", "着順": str(n)} for n in range(1, 4)]
    rows.append({"レースID": key, "馬番": "4", "着順": "除外"})
    start = "2026-11-28 15:40 JST"
    report = audit_prediction_result(key, start, 3, [older, later, after], rows)
    assert report["marks"] == [{"number": 2, "mark": "◎", "finish": "2"}]
    assert audit_prediction_result(key, start, 3, [older], [])["state"] == "HOLD_RESULT_MISSING"
    assert audit_prediction_result(key, start, 3, [after], rows)["state"] == "HOLD_NO_PRE_START_PREDICTION"
    assert audit_prediction_result(key, start, 3, [later, later], rows)["state"] == "HOLD_SELECTION_IDENTITY"
    assert audit_prediction_result(key, start, 3, [later], rows[1:])["state"] == "HOLD_INCOMPLETE_ROSTER"
    assert audit_prediction_result(key, start, 3, [dict(later, 馬名="別馬")], rows)["state"] == "HOLD_SELECTION_IDENTITY"
    return 6


def audit_prediction_result_batch(snapshots, existing):
    """Report review coverage per horse in the existing result-analysis ledger."""
    from collections import Counter, defaultdict

    recorded = defaultdict(set)
    for row in existing:
        if row.get("レースID") and row.get("馬番"):
            recorded[row["レースID"]].add(str(row["馬番"]).strip())
    counts, reports = Counter(), {}
    for data in snapshots:
        key = data["race_id"]
        if not key or key in reports:
            raise ValueError("Missing or duplicate review race ID")
        report = audit_prediction_result(key, data["start_at"], data["expected_count"],
                                         data["prediction_rows"], data["result_rows"])
        if report["state"] == "CHECKED":
            marks = [str(mark["number"]) for mark in report["marks"]]
            report["existing_review_count"] = sum(number in recorded[key] for number in marks)
            report["missing_review_numbers"] = [int(number) for number in marks if number not in recorded[key]]
        counts[report["state"]] += 1
        reports[key] = report
    return {"counts": dict(counts), "reports": reports}


def test_audit_prediction_result_batch():
    key = "2026-11-28-KYOTO-11"
    item = {"race_id": key, "start_at": "2026-11-28 15:40 JST", "expected_count": 3,
            "prediction_rows": [{"レースID": key, "分析日時": "2026-11-28 14:00 JST",
                                 "馬番": "1", "馬名": "馬1", "印": "◎"},
                                {"レースID": key, "分析日時": "2026-11-28 14:00 JST",
                                 "馬番": "2", "馬名": "馬2", "印": "○"}],
            "result_rows": [{"レースID": key, "馬番": str(n), "馬名": f"馬{n}", "着順": str(n)}
                            for n in range(1, 4)]}
    report = audit_prediction_result_batch([item], [{"レースID": key, "馬番": "1"}])
    assert report["counts"] == {"CHECKED": 1}
    assert report["reports"][key]["existing_review_count"] == 1
    assert report["reports"][key]["missing_review_numbers"] == [2]
    waiting = audit_prediction_result_batch([dict(item, result_rows=[])], [])
    assert waiting["counts"] == {"HOLD_RESULT_MISSING": 1}
    return 4


def audit_prediction_ledger_export(data):
    """Plan reviews from the current prediction, result and review table exports."""
    from collections import defaultdict

    def table(rows, required):
        if not rows or any(rows[0].count(name) != 1 for name in required):
            raise ValueError("Unexpected ledger headers")
        return [dict(zip(rows[0], row)) for row in rows[1:] if any(row)]

    cards = {}
    for row in table(data["race_values"], ("レースID", "頭数", "検証状態")):
        key = row.get("レースID")
        if not key or key in cards:
            raise ValueError("Duplicate or missing result race ID")
        cards[key] = row
    predictions, runners = defaultdict(list), defaultdict(list)
    for row in table(data["prediction_values"], ("レースID", "分析日時", "馬番", "馬名", "印")):
        predictions[row["レースID"]].append(row)
    for row in table(data["result_values"], ("レースID", "馬番", "馬名", "着順")):
        runners[row["レースID"]].append(row)
    existing = table(data["review_values"], ("レースID", "馬番"))

    snapshots = []
    for key, marks in predictions.items():
        card = cards.get(key, {})
        status = str(card.get("検証状態") or "")
        official = bool(re.match(r"JRA公式(?:結果・掲載全頭確認|(?:結果)?(?:全頭)?確認)", status))
        official = official and "全" in status and "確認待ち" not in status
        count = str(card.get("頭数") or "").strip()
        snapshots.append({
            "race_id": key, "start_at": data["starts"].get(key),
            "expected_count": int(count) if official and count.isdecimal() else None,
            "prediction_rows": marks, "result_rows": runners[key] if official else [],
        })
    return audit_prediction_result_batch(snapshots, existing)


def test_audit_prediction_ledger_export():
    key = "2026-11-28-KYOTO-11"
    data = {
        "prediction_values": [["レースID", "分析日時", "馬番", "馬名", "印"],
                              [key, "2026-11-28 14:00 JST", "1", "馬1", "◎"]],
        "race_values": [["レースID", "頭数", "検証状態"], [key, "3", "JRA公式確認・全3頭収録"]],
        "result_values": [["レースID", "馬番", "馬名", "着順"],
                          *[[key, str(n), f"馬{n}", str(n)] for n in range(1, 4)]],
        "review_values": [["レースID", "馬番"]],
        "starts": {key: "2026-11-28 15:40 JST"},
    }
    assert audit_prediction_ledger_export(data)["reports"][key]["missing_review_numbers"] == [1]
    data["race_values"][1][-1] = "未照合"
    assert audit_prediction_ledger_export(data)["counts"] == {"HOLD_RESULT_MISSING": 1}
    return 2


def audit_prediction_result_file(path):
    with open(path, encoding="utf-8") as stream:
        data = json.load(stream)
    if "prediction_values" in data:
        report = audit_prediction_ledger_export(data)
    elif "snapshots" in data:
        report = audit_prediction_result_batch(data["snapshots"], data.get("existing", []))
    else:
        report = audit_prediction_result(data["race_id"], data["start_at"], data["expected_count"],
                                         data["prediction_rows"], data["result_rows"])
    print(json.dumps(report, ensure_ascii=False, indent=2))


def test_mobile_result_fallback():
    from unittest.mock import patch
    from jra_result import parse_result

    race_key = "2026-11-23-TOKYO-12"
    token = "05202605061220261123"
    pc_url = f"https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde00{token}/A5"
    mobile_url = f"https://app.jra.jp/JRADB/accessS.html?CNAME=sw01sde01{token}/32"
    cells = {
        "num": "1", "horse": "照合テスト", "age": "牡3", "waku": '<img alt="枠1">',
        "weight": "57.0", "jockey": "騎手", "trainer": "調教師",
        "place": "1", "time": "1:35.6", "margin": "", "corner": "",
        "h_weight": "510(0)", "f_time": "32.9", "pop": "1",
    }
    row = "".join(f'<td class="{cls}">{value}</td>' for cls, value in cells.items())
    pc = f"""
      <html><body><div class="race_result_unit"><div class="race_header">
      <div class="date">2026年11月23日（月曜） 5回東京6日</div>
      <div class="race_number"><img alt="12レース"></div>
      <div class="course">コース：1600メートル（芝・左）</div>
      <div class="baba"><ul><li class="weather"><span class="txt">晴</span></li>
      <li><span class="cap">芝</span><span class="txt">良</span></li></ul></div>
      <div class="rule">指定</div><div class="race_name">テスト競走</div>
      <div class="category">3歳以上</div><div class="class">1勝クラス</div>
      </div><table><tbody><tr>{row}</tr></tbody></table></div></body></html>
    """
    mobile = """
      <h2 class="subTitle">2026年11月23日(月曜) 5回東京6日</h2>
      <table><caption>レース結果 12レース</caption><tbody>
      <tr><td class="ubanTd">1<img alt="ブリンカー"></td><td class="tyakuTd">1</td>
      <td class="umaTd"><a href="/JRADB/accessU.html?CNAME=sj01ude102023106836/C2">
      <span class="bamei">照合テスト</span></a><span>1:35.6 / 32.9</span></td></tr></tbody></table>
    """

    def parse(document=pc, source=mobile_url):
        return parse_result(document, pc_url, race_key, "2026-11-29", mobile_result_url=source)

    with patch("jra_result.retrieve_result", return_value=mobile) as fetch:
        race, runners = parse()
        assert race["1着馬ID"] == runners[0]["馬ID"] == "2023106836"
        assert mobile_url in runners[0]["検証状態"] and mobile_url in race["検証状態"]
        fetch.assert_called_once_with(mobile_url, mobile=True)
        good_pc = pc.replace("照合テスト", '<a href="/JRADB/accessU.html?CNAME=pw01dud102023106836/C2">照合テスト</a>')
        assert parse(good_pc)[1][0]["馬ID"] == "2023106836"
        assert fetch.call_count == 1
        nested_pc = good_pc.replace('<td class="horse"><a', '<td class="horse"><div class="horse"><a').replace(
            '照合テスト</a></td>', '照合テスト</a><div class="icon blinker"><img alt="ブリンカー着用"></div></div></td>')
        assert parse(nested_pc, source=None)[1][0]["馬ID"] == "2023106836"
        assert fetch.call_count == 1
        for invalid_pc in (
            nested_pc.replace('照合テスト</a>', '照合テスト</a><a href="/JRADB/accessU.html?CNAME=pw01dud102023106837/C2">別馬</a>'),
            nested_pc.replace('pw01dud102023106836/C2', 'invalid'),
        ):
            try:
                parse(invalid_pc, source=None)
            except ValueError:
                pass
            else:
                raise AssertionError("An ambiguous or invalid nested horse profile was accepted")

    for document, source in ((mobile, None), (mobile, mobile_url.replace("20261123", "20261122")),
                             (mobile.replace("照合テスト", "同名外"), mobile_url),
                             (mobile.replace('tyakuTd">1', 'tyakuTd">2'), mobile_url),
                             (mobile.replace("1:35.6", "1:35.5"), mobile_url),
                             (mobile.replace("1:35.6", ""), mobile_url),
                             (mobile.replace("5回東京6日", "5回東京5日"), mobile_url),
                             (mobile.replace("102023106836/C2", "invalid"), mobile_url)):
        with patch("jra_result.retrieve_result", return_value=document):
            try:
                parse(source=source)
            except ValueError:
                continue
            raise AssertionError("An unverified mobile runner was accepted")
    return 13


def test_save_result_recovery():
    from unittest.mock import Mock
    from save_result import (RACE_TAB, RUNNERS_TAB, WriteOutcomeUnknown,
                             PostWriteVerificationUnconfirmed, save_result)

    race_header = ["レースID", "頭数", "取得日", "出典URL", "検証状態"]
    runner_header = ["レースID", "馬ID", "馬番", "馬名", "着順", "取得日", "出典URL"]
    source = "https://example.test/result"
    race = ["race", 2, "2026-11-29", source, "掲載全頭確認・公式馬ID"]
    horses = [["race", f"202310000{i}", i, f"馬{i}", i, race[2], source] for i in (1, 2)]
    candidate = {"race": race, "runners": horses}
    sheet_ids = {RACE_TAB: 1, RUNNERS_TAB: 2}
    empty = ([race_header], [runner_header])
    saved = ([race_header, race], [runner_header, *horses])

    for response in (None, WriteOutcomeUnknown()):
        read = Mock(side_effect=[empty, saved])
        append = Mock(side_effect=response)
        result = save_result(candidate, read, sheet_ids, append)
        assert result["writes"] == 3 and result["verified_runner_rows"] == 2
        assert result["confirmed_after_unknown_response"] == (response is not None)
        assert read.call_count == 2
        append.assert_called_once()

    different = [*horses[0]]
    different[5] = "2026-11-28"
    for response in (None, WriteOutcomeUnknown()):
        for reread in (empty, ([race_header, race], [runner_header, horses[0]]),
                       ([race_header, race], [runner_header, different, horses[1]]),
                       SystemExit("Sheets read response unavailable"),
                       TypeError("Unexpected verification response")):
            read = Mock(side_effect=[empty, reread])
            append = Mock(side_effect=response)
            try:
                save_result(candidate, read, sheet_ids, append)
            except PostWriteVerificationUnconfirmed as error:
                assert "outcome remains unknown" in str(error)
                assert error.response_unknown == (response is not None)
                assert error.error_type == (type(reread).__name__ if isinstance(reread, BaseException) else "ValueError")
            else:
                raise AssertionError("An unverified write was accepted")
            assert read.call_count == 2
            append.assert_called_once()

    read = Mock(return_value=empty)
    append = Mock(side_effect=SystemExit("Sheets write rejected: HTTP 403"))
    try:
        save_result(candidate, read, sheet_ids, append)
    except SystemExit as error:
        assert "403" in str(error)
    else:
        raise AssertionError("A permission failure was accepted")
    read.assert_called_once()
    append.assert_called_once()

    older_race = ["older", 1, race[2], source, race[4]]
    older_horse = ["older", "2023100010", 1, "既存馬", 1, race[2], source]
    existing = ([race_header, older_race], [runner_header, older_horse])
    appended = ([race_header, older_race, race], [runner_header, older_horse, *horses])
    read = Mock(side_effect=[existing, appended])
    assert save_result(candidate, read, sheet_ids, Mock())["writes"] == 3
    changed_horse = [*older_horse]
    changed_horse[3] = "変更された馬"
    for unsafe in (
        ([race_header, older_race, race], [runner_header, changed_horse, *horses]),
        ([race_header, older_race, race], [runner_header, older_horse, *horses, older_horse]),
        ([race_header, older_race, race, ["other", 1, race[2], source, race[4]]],
         [runner_header, older_horse, *horses, ["other", "2023100011", 1, "別馬", 1, race[2], source]]),
    ):
        read = Mock(side_effect=[existing, unsafe])
        append = Mock()
        try:
            save_result(candidate, read, sheet_ids, append)
        except PostWriteVerificationUnconfirmed as error:
            assert not error.response_unknown and error.error_type == "ValueError"
            append.assert_called_once()
        else:
            raise AssertionError("An unexpected whole-ledger change was accepted")

    read = Mock(return_value=saved)
    append = Mock()
    replay = save_result(candidate, read, sheet_ids, append)
    assert replay["already_saved"] and replay["writes"] == 0
    append.assert_not_called()
    return 18


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        self_test()
        test_result_listing()
        test_missing_result_probe()
        test_index_source_block()
        test_source_transport_and_encoding_guards()
        test_probe_next_date()
        test_probe_partial_key_diagnostics()
        test_past_save_selection()
        test_connected_past_save()
        test_scheduled_past_guard()
        test_opt_in_late_scheduled_writer()
        test_scheduled_ledger_read_gate()
        test_scheduled_writer_read_boundary()
        test_scheduled_probe_window_recheck()
        test_late_past_readonly_recovery()
        test_scheduled_stage_timing()
        test_targeted_replay()
        print("scheduled save preflight cases:", test_preview_save_readiness())
        print("Sheets write recovery cases:", test_save_result_recovery())
        print("official mobile result fallback cases:", test_mobile_result_fallback())
        print("prediction result cases:", test_audit_prediction_result())
        print("prediction batch cases:", test_audit_prediction_result_batch())
        print("prediction ledger cases:", test_audit_prediction_ledger_export())
        print("corner study cases:", test_corner_position_study())
        print("prediction timestamp cases:", test_prediction_time_check())
        print("prediction identity cases:", test_prediction_identity_check())
        print("prediction input cases:", test_prediction_input_check())
        print("prediction acquisition cases:", test_prediction_acquisition_check())
        print("prediction coverage cases:", test_prediction_feature_coverage())
        print("prediction race coverage cases:", test_prediction_race_coverage())
        print("source adapter cases:", test_jra_past_form_audit())
        print("official profile identity cases:", test_jra_profile_id())
    elif len(sys.argv) == 3 and sys.argv[1] == "--audit-past-form-public":
        audit_past_form_file(sys.argv[2], public_summary=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "--audit-past-form":
        audit_past_form_file(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--study-corners":
        study_corner_file(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--audit-prediction-result":
        audit_prediction_result_file(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--candidate":
        main(sys.argv[2])
    elif len(sys.argv) in (4, 5) and sys.argv[1] in ("--official-result", "--save-official-result"):
        main(source_url=sys.argv[2], expected_key=sys.argv[3],
             write=sys.argv[1] == "--save-official-result",
             mobile_result_url=sys.argv[4] if len(sys.argv) == 5 else None)
    elif sys.argv[1:] == ["--verify-saved-result"]:
        main(verify_saved=True)
    elif sys.argv[1:] == ["--probe-published-results"]:
        main(scheduled_probe=True)
    elif sys.argv[1:] == ["--scheduled-past-intake"]:
        main(scheduled_intake=True)
    elif sys.argv[1:] == ["--probe-past-save-ready"]:
        main(past_probe=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "--accept-past-save":
        accept_past_save(sys.argv[2], lambda: main(past_probe=True), main)
    elif sys.argv[1:] == ["--verify-intake-replay"]:
        main(verify_saved=True, verify_replay=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "--verify-intake-replay":
        main(verify_saved=True, verify_replay=True, expected_key=sys.argv[2])
    elif sys.argv[1:] == ["--verify-sheets-writer"]:
        main(verify_writer=True)
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("Usage: check_sheets.py [--self-test | --audit-prediction-result FILE | --study-corners FILE | --audit-past-form FILE | --audit-past-form-public FILE | --candidate FILE | --official-result URL RACE_ID [MOBILE_URL] | --save-official-result URL RACE_ID [MOBILE_URL] | --probe-published-results | --scheduled-past-intake | --probe-past-save-ready | --accept-past-save RACE_ID | --verify-saved-result | --verify-intake-replay [RACE_ID] | --verify-sheets-writer]")

# 2026-12-15 P0 recovery: Nakayama 01 independently reread (1 race, 16 runners).
# Request the existing read-only next-candidate probe; no writer or schedule change.
# P0: 2026-12-13 CHUKYO-05 preflight passed in run 49544892287 (8 runners).
