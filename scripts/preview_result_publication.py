"""Offline, one-race publication projection. NOT a public feed or authorization.

The caller must supply an already acquired official candidate and a fresh private
ledger snapshot. This module never fetches, writes, prints rows or publishes.
Source provenance and reuse terms must be accepted independently before any
connected integration; a structurally valid projection is not that acceptance.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo
import json
import re
import sys

from jra_result import TRACKS, NONSTARTERS, result_race_token, validate_past_result_write
from save_result import RACE_TAB, RUNNERS_TAB, cell, save_result

RACE_FIELDS = ("レースID", "開催日", "競馬場", "R", "頭数", "勝ち時計", "取得日", "出典URL", "検証状態", "開催回", "日次")
RUNNER_FIELDS = ("レースID", "馬ID", "馬番", "馬名", "着順", "取得日", "出典URL")


def fields(header, row, required):
    if len(header) != len(set(header)) or not set(required).issubset(header):
        raise ValueError("Missing or duplicate projection fields")
    if len(row) > len(header):
        raise ValueError("Row exceeds ledger schema")
    return {name: cell(row, header.index(name)) for name in required}


def preview(races, runners, candidate, key, *, today=None):
    """Project only whitelisted fields after the existing full replay comparison."""
    today = today if today is not None else datetime.now(ZoneInfo('Asia/Tokyo')).date()
    validate_past_result_write(key, today=today)
    rh, hh = races[0], runners[0]
    race = fields(rh, candidate["race"], RACE_FIELDS)
    if (race["レースID"] != key or race["開催日"] != key[:10]
            or TRACKS.get(race["競馬場"]) != key.split("-")[3]
            or not race["R"].isdecimal() or int(race["R"]) != int(key[-2:])
            or not race["頭数"].isdecimal() or not 1 <= int(race["頭数"]) <= 18):
        raise ValueError("Race identity or count differs")
    # Match the existing official parser's token, not merely the allowed host.
    event = date.fromisoformat(key[:10])
    for field in ("開催回", "日次"):
        if not re.fullmatch(r"[0-9]{1,2}", race[field]) or not 1 <= int(race[field]) <= 99:
            raise ValueError("Invalid meeting number or day")
    track_code = tuple(TRACKS).index(race["競馬場"]) + 1
    expected_token = (f"{track_code:02d}{event.year:04d}{int(race['開催回']):02d}"
                      f"{int(race['日次']):02d}{int(key[-2:]):02d}{event:%Y%m%d}")
    if result_race_token(race["出典URL"]) != expected_token:
        raise ValueError("Official result URL differs from race identity")
    if not event <= date.fromisoformat(race["取得日"]) <= today:
        raise ValueError("Acquisition date outside race-to-observation interval")
    if not race["勝ち時計"]:
        raise ValueError("Winning time missing")
    projected = []
    for row in candidate["runners"]:
        horse = fields(hh, row, RUNNER_FIELDS)
        if (horse["レースID"] != key or horse["出典URL"] != race["出典URL"]
                or horse["取得日"] != race["取得日"]
                or not re.fullmatch(r"[0-9]{10}", horse["馬ID"])
                or not re.fullmatch(r"[0-9]{1,2}", horse["馬番"])
                or not 1 <= int(horse["馬番"]) <= 18
                or not horse["馬名"] or len(horse["馬名"]) > 40
                or any(ord(c) < 32 for c in horse["馬名"])):
            raise ValueError("Runner identity or provenance differs")
        finish = horse["着順"]
        if not (re.fullmatch(r"[0-9]{1,2}", finish) and 1 <= int(finish) <= 18
                or finish in (*NONSTARTERS, "中止", "競走中止", "失格")):
            raise ValueError("Unsupported finish")
        projected.append({"number": int(horse["馬番"]), "horseId": horse["馬ID"],
                          "name": horse["馬名"], "finishRaw": finish})
    if (not projected or len(projected) > 18
            or {r["number"] for r in projected} != set(range(1, len(projected) + 1))
            or len({r["horseId"] for r in projected}) != len(projected)
            or sum(r["finishRaw"] not in NONSTARTERS for r in projected) != int(race["頭数"])):
        raise ValueError("Incomplete or duplicate runners")
    def reject_write(_requests):
        raise ValueError("Preview cannot append")
    receipt = save_result(candidate, lambda: (races, runners),
                          {RACE_TAB: 1, RUNNERS_TAB: 2}, reject_write)
    if (not receipt.get("already_saved") or receipt.get("writes") != 0
            or receipt.get("verified_runner_rows") != len(projected)):
        raise ValueError("Replay did not confirm saved rows")
    return {"schema": "jra-result-publication-preview-v1",
            "state": "HOLD_PUBLICATION_REVIEW", "formalPass": False,
            "publicationAuthorized": False, "writes": 0,
            "race": {"raceId": key, "expectedStarters": int(race["頭数"]),
                     "runnerRows": len(projected), "sourceUrl": race["出典URL"],
                     "sourceDate": race["取得日"],
                     "runners": sorted(projected, key=lambda x: x["number"])}}


def self_test():
    from copy import deepcopy
    key = "2026-12-05-CHUKYO-03"
    url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010320261205/4C"
    rh = list(RACE_FIELDS) + ["非公開備考"]
    hh = list(RUNNER_FIELDS) + ["非公開備考"]
    race = [key, key[:10], "中京", "3", "2", "1:00.0", "2026-12-06", url, "候補", "4", "1", "PRIVATE_SENTINEL"]
    horses = [[key, f"202410000{i}", str(i), f"合成馬{i}", finish, "2026-12-06", url, "PRIVATE_SENTINEL"]
              for i, finish in enumerate(("1", "2", "取消"), 1)]
    candidate = {"race": race, "runners": horses}
    today = date(2026, 12, 14)
    def check(c=candidate, rs=None, hs=None, k=key):
        return preview(rs if rs is not None else [rh, race], hs if hs is not None else [hh, *horses], c, k, today=today)
    result = check()
    assert result["state"] == "HOLD_PUBLICATION_REVIEW" and not result["publicationAuthorized"]
    assert not result["formalPass"] and result["writes"] == 0
    assert result["race"]["expectedStarters"] == 2 and result["race"]["runnerRows"] == 3
    assert result["race"]["runners"][-1]["finishRaw"] == "取消"
    assert "PRIVATE_SENTINEL" not in json.dumps(result)
    def rejected(fn):
        try:
            fn()
        except (ValueError, KeyError):
            return
        raise AssertionError("Unsafe preview accepted")
    rejected(lambda: check(rs=[rh]))
    rejected(lambda: check(hs=[hh, horses[0]]))
    rejected(lambda: check(rs=[rh, race, race]))
    rejected(lambda: check(k="2026-12-14-CHUKYO-03"))
    for index, value in [(1, "2024100002"), (2, "19"), (3, ""), (4, "不明"), (5, "2026-12-07"), (6, "https://example.test/")]:
        c = deepcopy(candidate); c["runners"][0][index] = value
        rejected(lambda: check(c))
    c = deepcopy(candidate); c["race"][2] = "東京"
    rejected(lambda: check(c))
    c = deepcopy(candidate); c["runners"][0][4] = "2"
    rejected(lambda: check(c))
    # Reject inconsistent inputs even when the supplied stored rows and
    # candidate are identical; replay equality alone cannot establish provenance.
    for wrong in (url.replace("04010320261205", "04010420261205"),
                  url.replace("04010320261205", "04010320261206"),
                  url.replace("10072026", "10062026")):
        c = deepcopy(candidate)
        c["race"][rh.index("出典URL")] = wrong
        for row in c["runners"]:
            row[hh.index("出典URL")] = wrong
        rejected(lambda: check(c, [rh, c["race"]], [hh, *c["runners"]]))
    for field, value in (("開催回", "5"), ("日次", "2"), ("取得日", "2026-12-15")):
        c = deepcopy(candidate)
        c["race"][rh.index(field)] = value
        if field == "取得日":
            for row in c["runners"]:
                row[hh.index(field)] = value
        rejected(lambda: check(c, [rh, c["race"]], [hh, *c["runners"]]))
    c = deepcopy(candidate)
    c["runners"][-1][hh.index("馬番")] = "4"
    rejected(lambda: check(c, [rh, c["race"]], [hh, *c["runners"]]))
    print("JRA_RESULT_PUBLICATION_PREVIEW_OK: replay, nonstarter, allowlist, 19 rejection cases, no publish")


if __name__ == "__main__":
    if sys.argv[1:] != ["--self-test"]:
        raise SystemExit("Offline self-test only; no live/public CLI")
    self_test()
