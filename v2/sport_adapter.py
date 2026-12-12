"""Read-only comparison of existing JRA preflight and the V2 contract.

Input is supplied by the caller; no source fetch, network, credentials or writes.
Canonical comparison is not a raw post-write audit or proof of official provenance.
"""
from datetime import date
from decimal import Decimal

from intake_contract import Row, plan_unit
from check_sheets import preview_save_readiness
from save_result import cell, normalized


def ledger_rows(header, rows, participant=False):
    if len(header) != len(set(header)):
        raise ValueError("duplicate header")
    race_index = header.index("レースID")
    number_index = header.index("馬番") if participant else None
    result = []
    for row in rows:
        if not any(row):
            continue
        if len(row) > len(header):
            raise ValueError("row exceeds schema")
        key = (cell(row, race_index),)
        if participant:
            number = normalized("馬番", cell(row, number_index))
            if not isinstance(number, Decimal) or number != number.to_integral_value() or number <= 0:
                raise ValueError("invalid participant number")
            key += (str(int(number)),)
        values = tuple(str(v.normalize()) if isinstance(v, Decimal) else v
                       for v in (normalized(field, cell(row, i)) for i, field in enumerate(header)))
        result.append(Row(key, values))
    return tuple(result)


def compare_candidate(day, races, runners, candidate):
    legacy = preview_save_readiness(day, races, runners, candidate)
    state = legacy["save_readiness"]
    if state not in ("preflight_pass", "already_saved"):
        return {"legacy": state, "v2": "NOT_RUN", "agreement": None, "writes": 0}
    before = {"races": ledger_rows(races[0], races[1:]),
              "runners": ledger_rows(runners[0], runners[1:], True)}
    proposed = {"races": ledger_rows(races[0], [candidate["race"]]),
                "runners": ledger_rows(runners[0], candidate["runners"], True)}
    plan = plan_unit(before, proposed)
    expected = "APPEND_CANDIDATE" if state == "preflight_pass" else "VERIFIED_NO_CHANGE"
    return {"legacy": state, "v2": plan.decision.value,
            "reason": plan.reason, "agreement": plan.decision.value == expected, "writes": 0}


def self_test():
    day = date(2026, 12, 12)
    key = "2026-12-05-NAKAYAMA-06"
    rh = ["レースID", "頭数", "取得日", "出典URL", "検証状態"]
    hh = ["レースID", "馬ID", "馬番", "馬名", "着順", "取得日", "出典URL"]
    url = "https://example.test/result"
    race = [key, 2, "2026-12-12", url, "候補"]
    horses = [[key, f"202410000{i}", i, f"馬{i}", i, race[2], url] for i in (1, 2)]
    candidate = {"race": race, "runners": horses}
    assert compare_candidate(day, [rh], [hh], candidate)["agreement"] is True
    replay = compare_candidate(day, [rh, race], [hh, *horses], candidate)
    assert replay["v2"] == "VERIFIED_NO_CHANGE" and replay["agreement"] is True
    stale = [*race]
    stale[2] = "2026-12-06"
    diff = compare_candidate(day, [rh, stale], [hh, *horses], candidate)
    assert diff["legacy"] == "already_saved" and diff["agreement"] is False
    assert compare_candidate(day, [rh, race], [hh, horses[0]], candidate)["v2"] == "NOT_RUN"
    invalid = {"race": race, "runners": [horses[0], [*horses[1]]]}
    invalid["runners"][1][1] = horses[0][1]
    assert compare_candidate(day, [rh], [hh], invalid)["legacy"] == "held_validation"
    assert compare_candidate(date(2026, 12, 5), [rh], [hh], candidate)["legacy"] == "held_date"
    print("V2_JRA_ADAPTER_OK: six synthetic comparisons, replay metadata difference retained")


if __name__ == "__main__":
    self_test()
