"""Read-only comparison of existing JRA preflight and the V2 contract.

Input is supplied by the caller; no source fetch, network, credentials or writes.
Canonical comparison is not a raw post-write audit or proof of official provenance.
"""
from datetime import date
from decimal import Decimal

from intake_contract import Decision, Row, plan_unit, verify_snapshot
from check_sheets import preview_save_readiness, verify_saved_result
from save_result import MATCH_EXCEPTIONS, cell, normalized


def ledger_rows(header, rows, participant=False, *, replay=False):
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
                       for v in (normalized(field, cell(row, i)) for i, field in enumerate(header)
                                 if not replay or field not in MATCH_EXCEPTIONS))
        result.append(Row(key, values))
    return tuple(result)


def compare_candidate(day, races, runners, candidate):
    legacy = preview_save_readiness(day, races, runners, candidate)
    state = legacy["save_readiness"]
    if state not in ("preflight_pass", "already_saved"):
        return {"legacy": state, "v2": "NOT_RUN", "agreement": None, "writes": 0}
    return _compare_validated(races, runners, candidate, state)


def _snapshot(races, runners, *, replay=False):
    return {"races": ledger_rows(races[0], races[1:], replay=replay),
            "runners": ledger_rows(runners[0], runners[1:], True, replay=replay)}


def _candidate_plan(races, runners, candidate, *, replay=False):
    proposed = _snapshot([races[0], candidate["race"]],
                         [runners[0], *candidate["runners"]], replay=replay)
    return plan_unit(_snapshot(races, runners, replay=replay), proposed)


def prepare_append_check(races, runners, candidate):
    """Additional comparison only, called by the existing guarded writer."""
    plan = _candidate_plan(races, runners, candidate)
    if plan.decision != Decision.APPEND_CANDIDATE:
        raise ValueError("V2 new append plan rejected; no write")
    headers = (tuple(races[0]), tuple(runners[0]))

    def verify(after_races, after_runners):
        if (tuple(after_races[0]), tuple(after_runners[0])) != headers:
            raise ValueError("V2 append header changed")
        if verify_snapshot(plan, _snapshot(after_races, after_runners)) != Decision.VERIFIED_SAVED:
            raise ValueError("V2 append re-read unconfirmed")
    return verify


def save_with_v2(candidate, read_ledgers, sheet_ids, append):
    """Reuse the guarded writer for an authorized one-race intake.

    Does not grant permission; the caller retains the live specification,
    time-window, source and append authorization checks.
    """
    from save_result import save_result
    receipt = save_result(candidate, read_ledgers, sheet_ids, append,
                          append_guard=prepare_append_check)
    receipt["v2SaveVerification"] = (
        "NOT_RUN_EXISTING" if receipt["already_saved"] else "VERIFIED_SAVED")
    return receipt


def _compare_validated(races, runners, candidate, state):
    plan = _candidate_plan(races, runners, candidate)
    expected = "APPEND_CANDIDATE" if state == "preflight_pass" else "VERIFIED_NO_CHANGE"
    replay_plan = _candidate_plan(races, runners, candidate, replay=True) if state == "already_saved" else None
    return {"legacy": state, "v2": plan.decision.value,
            "reason": plan.reason, "agreement": plan.decision.value == expected,
            "replayComparison": replay_plan.decision.value if replay_plan else None,
            "replayAgreement": replay_plan.decision.value == expected if replay_plan else None,
            "writes": 0}


def report_verified_replay(races, runners, candidate):
    """Diagnostic after existing successful targeted replay; never re-fetch."""
    import json
    report = _compare_validated(races, runners, candidate, "already_saved")
    report.update(formalPass=False, scope="existing_verified_replay")
    print("V2_JRA_LIVE_REPLAY " + json.dumps(report, sort_keys=True))
    if not report["replayAgreement"]:
        raise ValueError("V2 replay comparison differs; no writes")
    return report


def compare_saved_source(races, runners, key, fetch_candidate):
    """One existing official replay, then V2 comparison of the same candidate.

    The caller supplies complete read-only ledgers and the approved source
    adapter. The old replay guard must succeed before V2 comparison. No write
    or second retrieval is performed here.
    """
    captured = []

    def observe(*args, **kwargs):
        if captured:
            raise ValueError("Repeated source fetch")
        candidate = fetch_candidate(*args, **kwargs)
        captured.append(candidate)
        return candidate

    try:
        receipt = verify_saved_result(races, runners, observe, True, key)
    except (ValueError, KeyError, TypeError):
        return {"legacy": "held_source_or_validation", "v2": "NOT_RUN",
                "writes": 0, "formalPass": False}
    if (len(captured) != 1 or not receipt.get("already_saved")
            or receipt.get("writes") != 0 or receipt.get("race_id") != key):
        raise ValueError("Unexpected replay receipt")
    report = _compare_validated(races, runners, captured[0], "already_saved")
    return {**report, "formalPass": False,
            "verifiedRunnerRows": receipt["verified_runner_rows"]}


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
    assert diff["replayComparison"] == "VERIFIED_NO_CHANGE" and diff["replayAgreement"] is True
    changed = [*horses[0]]
    changed[4] = 2
    assert compare_candidate(day, [rh, race], [hh, changed, horses[1]],
                             candidate)["legacy"] == "held_validation"
    assert compare_candidate(day, [rh, race], [hh, horses[0]], candidate)["v2"] == "NOT_RUN"
    invalid = {"race": race, "runners": [horses[0], [*horses[1]]]}
    invalid["runners"][1][1] = horses[0][1]
    assert compare_candidate(day, [rh], [hh], invalid)["legacy"] == "held_validation"
    assert compare_candidate(date(2026, 12, 5), [rh], [hh], candidate)["legacy"] == "held_date"
    from unittest.mock import Mock
    saved_key = "2020-12-05-CHUKYO-03"
    official_url = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1007202604010320261205/4C"
    # URL is a synthetic fixture; the existing replay verifies the selected ID.
    full_header = rh + ["勝ち時計"]
    saved_race = [saved_key, 2, "2020-12-06", official_url, "確認", "1:00.0"]
    saved_horses = [[saved_key, f"202410000{i}", i, f"馬{i}", i,
                     saved_race[2], official_url] for i in (1, 2)]
    fresh_race = [*saved_race]
    fresh_race[2] = "2020-12-07"
    fresh = {"race": fresh_race, "runners": saved_horses}
    fetch = Mock(return_value=fresh)
    report = compare_saved_source([full_header, saved_race], [hh, *saved_horses],
                                  saved_key, fetch)
    assert report["replayComparison"] == "VERIFIED_NO_CHANGE"
    assert report["verifiedRunnerRows"] == 2 and report["writes"] == 0
    fetch.assert_called_once()
    fetch.reset_mock()
    assert compare_saved_source([full_header], [hh], saved_key, fetch)["v2"] == "NOT_RUN"
    fetch.assert_not_called()
    fetch.side_effect = ValueError("source unavailable")
    assert compare_saved_source([full_header, saved_race], [hh, *saved_horses],
                                saved_key, fetch)["v2"] == "NOT_RUN"
    from save_result import RACE_TAB, RUNNERS_TAB, save_result, PostWriteVerificationUnconfirmed
    ids = {RACE_TAB: 1, RUNNERS_TAB: 2}
    empty = ([rh], [hh])
    complete = ([rh, race], [hh, *horses])
    read = Mock(side_effect=[empty, complete])
    append = Mock()
    receipt = save_with_v2(candidate, read, ids, append)
    assert receipt["v2SaveVerification"] == "VERIFIED_SAVED"
    assert receipt["writes"] == 3 and read.call_count == 2
    append.assert_called_once()
    guard = Mock(side_effect=ValueError("rejected"))
    append = Mock()
    try:
        save_result(candidate, Mock(return_value=empty), ids, append, append_guard=guard)
    except ValueError:
        append.assert_not_called()
    else:
        raise AssertionError("Rejected V2 plan reached append")
    # Legacy accepts runner ordering; V2 requires the planned snapshot order.
    append = Mock()
    try:
        save_with_v2(candidate, Mock(side_effect=[empty, ([rh, race], [hh, *reversed(horses)])]),
                     ids, append)
    except PostWriteVerificationUnconfirmed:
        append.assert_called_once()
    else:
        raise AssertionError("V2 post-write mismatch accepted")
    append = Mock()
    receipt = save_with_v2(candidate, Mock(return_value=complete), ids, append)
    assert receipt["already_saved"] and receipt["writes"] == 0
    assert receipt["v2SaveVerification"] == "NOT_RUN_EXISTING"
    append.assert_not_called()
    # Exercise V2 after an ambiguous HTTP response, without a second append.
    from save_result import WriteOutcomeUnknown
    append = Mock(side_effect=WriteOutcomeUnknown())
    read = Mock(side_effect=[empty, complete])
    receipt = save_with_v2(candidate, read, ids, append)
    assert receipt["v2SaveVerification"] == "VERIFIED_SAVED"
    assert receipt["confirmed_after_unknown_response"] and receipt["writes"] == 3
    append.assert_called_once()
    append = Mock(side_effect=WriteOutcomeUnknown())
    read = Mock(side_effect=[empty, ([rh, race], [hh, *reversed(horses)])])
    try:
        save_with_v2(candidate, read, ids, append)
    except PostWriteVerificationUnconfirmed as error:
        assert error.response_unknown and error.error_type == "ValueError"
        append.assert_called_once()
    else:
        raise AssertionError("Unconfirmed V2 recovery was accepted")
    # The production helper must not swallow the existing scheduled append gate.
    append = Mock(side_effect=ValueError("Scheduled write authorization revoked or window closed; no append"))
    read = Mock(return_value=empty)
    try:
        save_with_v2(candidate, read, ids, append)
    except ValueError as error:
        assert "authorization revoked" in str(error)
        assert read.call_count == 1
        append.assert_called_once()
    else:
        raise AssertionError("Revoked scheduled authorization was accepted")
    print("V2_JRA_ADAPTER_OK: guarded mock append, prewrite rejection, unconfirmed reread, no-op replay, ambiguous response recovery")


if __name__ == "__main__":
    self_test()
