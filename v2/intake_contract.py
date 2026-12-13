"""RACE INSIGHT V2 offline ledger comparison contract, pilot only.

No network, credentials, write, publication, or official PASS capability.
Adapters must independently establish complete rosters, identity, provenance,
time and authorization. This module cannot establish any of those conditions.
"""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Mapping


class Decision(str, Enum):
    PREWRITE_REJECTED = "PREWRITE_REJECTED"
    APPEND_CANDIDATE = "APPEND_CANDIDATE"
    VERIFIED_NO_CHANGE = "VERIFIED_NO_CHANGE"
    WRITE_UNCONFIRMED = "WRITE_UNCONFIRMED"
    VERIFIED_SAVED = "VERIFIED_SAVED"


@dataclass(frozen=True)
class Row:
    # The first key component is the full canonical race ID; subsequent
    # components distinguish participant rows within that race.
    key: tuple[str, ...]
    values: tuple[str, ...]


# Use ordered immutable rows per ledger; names/headers remain adapter-owned.
Snapshot = tuple[tuple[str, tuple[Row, ...]], ...]


def snapshot(ledgers: Mapping[str, tuple[Row, ...]]) -> Snapshot:
    if not isinstance(ledgers, Mapping) or not ledgers:
        raise ValueError("missing or invalid ledgers")
    if any(not isinstance(name, str) or not name.strip() for name in ledgers):
        raise ValueError("invalid ledger name")
    out = []
    for name, rows in sorted(ledgers.items()):
        keys = set()
        stable = tuple(rows)
        for row in stable:
            if (not isinstance(row, Row) or not isinstance(row.key, tuple)
                    or not row.key or not all(isinstance(x, str) and x.strip() for x in row.key)
                    or not isinstance(row.values, tuple) or not row.values
                    or not all(isinstance(x, str) for x in row.values)):
                raise ValueError("invalid normalized row")
            if row.key in keys:
                raise ValueError("duplicate row key")
            keys.add(row.key)
        out.append((name, stable))
    return tuple(out)


@dataclass(frozen=True)
class Plan:
    decision: Decision
    before: Snapshot
    expected: Snapshot
    candidate_rows: int
    reason: str


def plan_unit(before: Mapping[str, tuple[Row, ...]],
              candidate: Mapping[str, tuple[Row, ...]]) -> Plan:
    """Compare one adapter-validated complete unit, not a repair or writer."""
    try:
        old = snapshot(before)
        new = snapshot(candidate)
    except (ValueError, TypeError):
        return Plan(Decision.PREWRITE_REJECTED, (), (), 0, "invalid_snapshot")
    if tuple(n for n, _ in old) != tuple(n for n, _ in new) or any(not r for _, r in new):
        return Plan(Decision.PREWRITE_REJECTED, old, old, 0, "ledger_scope_or_empty_unit")
    race_keys = {row.key[0] for _, rows in new for row in rows}
    total = sum(len(rows) for _, rows in new)
    if len(race_keys) != 1:
        return Plan(Decision.PREWRITE_REJECTED, old, old, total, "mixed_race_unit")
    race_key = next(iter(race_keys))
    additions = dict(new)
    seen = 0
    # Only index rows belonging to the target race. An unexpected existing
    # key in that race must never be mistaken for an unrelated row.
    for name, rows in old:
        prior = {row.key: row for row in rows if row.key[0] == race_key}
        wanted = {row.key: row for row in additions[name]}
        if prior.keys() - wanted.keys():
            return Plan(Decision.PREWRITE_REJECTED, old, old, total, "unexpected_existing_key")
        if any(wanted[key] != row for key, row in prior.items()):
            return Plan(Decision.PREWRITE_REJECTED, old, old, total, "conflicting_key")
        seen += len(prior)
    if seen == total:
        return Plan(Decision.VERIFIED_NO_CHANGE, old, old, total, "identical_unit")
    if seen:
        return Plan(Decision.PREWRITE_REJECTED, old, old, total, "partial_unit")
    expected = tuple((name, rows + additions[name]) for name, rows in old)
    return Plan(Decision.APPEND_CANDIDATE, old, expected, total, "offline_plan_only")


def verify_snapshot(plan: Plan, observed: Mapping[str, tuple[Row, ...]] | None) -> Decision:
    """Pure post-attempt comparison; an exact snapshot is not official PASS.

    None represents a failed/unavailable read. Never initiate or retry a write.
    """
    if plan.decision != Decision.APPEND_CANDIDATE:
        return Decision.PREWRITE_REJECTED
    try:
        if observed is not None and snapshot(observed) == plan.expected:
            return Decision.VERIFIED_SAVED
    except (ValueError, TypeError):
        pass
    return Decision.WRITE_UNCONFIRMED


def before_event(captured: datetime, scheduled: datetime) -> bool:
    """Strict time boundary only; caller must establish trusted timestamp sources."""
    if captured.tzinfo is None or scheduled.tzinfo is None:
        return False
    if captured.utcoffset() is None or scheduled.utcoffset() is None:
        return False
    return captured < scheduled


def compare_saved_reads(first, second, race_key):
    """Compare two caller-supplied, target-only snapshots without writing.

    This checks only supplied rows, not completeness of the original ledger,
    independent acquisition, official provenance, or authorization.
    """
    report = {"status": "READBACK_INVALID", "scope": "supplied_rows_only",
              "formalPass": False, "writes": 0}
    try:
        if not isinstance(race_key, str) or not race_key.strip():
            return report
        a, b = snapshot(first), snapshot(second)
        if any(not rows or any(row.key[0] != race_key for row in rows)
               for view in (a, b) for _, rows in view):
            return report
        if tuple(name for name, _ in a) != tuple(name for name, _ in b):
            return report
    except (ValueError, TypeError):
        return report
    report["firstRows"] = sum(len(rows) for _, rows in a)
    report["secondRows"] = sum(len(rows) for _, rows in b)
    plan = plan_unit(dict(a), dict(b))
    report["comparison"] = plan.decision.value
    report["status"] = "READBACK_MATCH" if a == b else "READBACK_MISMATCH"
    return report


def read_comparison_payload(payload):
    """Decode a supplied comparison only; no file/network/ledger operations."""
    if not isinstance(payload, dict) or set(payload) != {"raceKey", "first", "second"}:
        raise ValueError("invalid comparison envelope")

    def decode(obj):
        if not isinstance(obj, dict):
            raise ValueError("invalid snapshot")
        result = {}
        for name, rows in obj.items():
            if not isinstance(rows, list):
                raise ValueError("invalid ledger rows")
            converted = []
            for row in rows:
                if (not isinstance(row, dict) or set(row) != {"key", "values"}
                        or not isinstance(row["key"], list)
                        or not isinstance(row["values"], list)):
                    raise ValueError("invalid row")
                converted.append(Row(tuple(row["key"]), tuple(row["values"])))
            result[name] = tuple(converted)
        return result

    return compare_saved_reads(decode(payload["first"]), decode(payload["second"]),
                               payload["raceKey"])


def self_test():
    from datetime import timedelta, timezone
    import unittest

    class ContractTests(unittest.TestCase):
        def test_two_sports(self):
            for race, count, ledger_names in (
                ("2026-11-01|24|1", 7, ("entries",)),
                ("2026-11-01-TOKYO-01", 16, ("races", "runners")),
            ):
                with self.subTest(race=race):
                    participant_ledger = ledger_names[-1]
                    candidate = {participant_ledger: tuple(
                        Row((race, str(n)), ("synthetic", str(n)))
                        for n in range(1, count + 1))}
                    if len(ledger_names) == 2:
                        candidate["races"] = (Row((race,), ("synthetic", str(count))),)
                    prior = {name: (Row(("unrelated",), ("preserve",)),) for name in ledger_names}
                    plan = plan_unit(prior, candidate)
                    self.assertEqual(plan.decision, Decision.APPEND_CANDIDATE)
                    complete = dict(plan.expected)
                    self.assertEqual(verify_snapshot(plan, complete), Decision.VERIFIED_SAVED)
                    self.assertEqual(plan_unit(complete, candidate).decision, Decision.VERIFIED_NO_CHANGE)
                    partial = dict(prior)
                    partial[participant_ledger] += candidate[participant_ledger][:1]
                    self.assertEqual(plan_unit(partial, candidate).reason, "partial_unit")
                    conflict = dict(partial)
                    conflict[participant_ledger] = prior[participant_ledger] + (
                        Row(candidate[participant_ledger][0].key, ("different",)),)
                    self.assertEqual(plan_unit(conflict, candidate).reason, "conflicting_key")
                    extra = Row((race, str(count + 1)), ("unexpected",))
                    for existing in (prior, partial, complete):
                        wrong = dict(existing)
                        wrong[participant_ledger] += (extra,)
                        self.assertEqual(plan_unit(wrong, candidate).reason,
                                         "unexpected_existing_key")
                    mixed = dict(candidate)
                    mixed[participant_ledger] += (Row(("another-race", "1"), ("mixed",)),)
                    self.assertEqual(plan_unit(prior, mixed).reason, "mixed_race_unit")
                    self.assertEqual(plan_unit(prior, [("invalid", ())]).decision,
                                     Decision.PREWRITE_REJECTED)
                    self.assertEqual(plan_unit({"valid": (), 1: ()}, candidate).decision,
                                     Decision.PREWRITE_REJECTED)
                    duplicate = dict(complete)
                    duplicate[participant_ledger] += candidate[participant_ledger][:1]
                    self.assertEqual(plan_unit(duplicate, candidate).decision, Decision.PREWRITE_REJECTED)
                    self.assertEqual(verify_snapshot(plan, duplicate), Decision.WRITE_UNCONFIRMED)
                    self.assertEqual(verify_snapshot(plan, None), Decision.WRITE_UNCONFIRMED)
                    self.assertEqual(verify_snapshot(plan, prior), Decision.WRITE_UNCONFIRMED)
                    changed = dict(complete)
                    changed[participant_ledger] = (Row(("unrelated",), ("changed",)),) + changed[participant_ledger][1:]
                    self.assertEqual(verify_snapshot(plan, changed), Decision.WRITE_UNCONFIRMED)
                    self.assertEqual(plan_unit(prior, {}).decision, Decision.PREWRITE_REJECTED)
                    self.assertEqual(verify_snapshot(plan_unit(complete, candidate), complete),
                                     Decision.PREWRITE_REJECTED)
                    self.assertEqual(prior[participant_ledger][0].values, ("preserve",))

        def test_readonly_comparison(self):
            race = "synthetic-race"
            row = Row((race, "1"), ("fixture", "1"))
            first = {"runners": (row,)}
            self.assertEqual(compare_saved_reads(first, first, race)["status"],
                             "READBACK_MATCH")
            changed = {"runners": (Row(row.key, ("different",)),)}
            self.assertEqual(compare_saved_reads(first, changed, race)["status"],
                             "READBACK_MISMATCH")
            for invalid in ({"runners": ()}, {"runners": (row, row)},
                            {"runners": (Row(("other-race", "1"), ("x",)),)},
                            {"other": (row,)}):
                self.assertEqual(compare_saved_reads(first, invalid, race)["status"],
                                 "READBACK_INVALID")
            payload = {"raceKey": race, "first": {"runners": [
                {"key": list(row.key), "values": list(row.values)}]}}
            payload["second"] = payload["first"]
            report = read_comparison_payload(payload)
            self.assertEqual(report["status"], "READBACK_MATCH")
            self.assertFalse(report["formalPass"])
            self.assertEqual(report["writes"], 0)
            self.assertNotIn("fixture", str(report))
            with self.assertRaises(ValueError):
                read_comparison_payload({"raceKey": race, "first": {}, "second": [],
                                         "extra": "invalid"})

        def test_time_boundary(self):
            start = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
            self.assertTrue(before_event(start - timedelta(seconds=1), start))
            self.assertFalse(before_event(start, start))
            self.assertFalse(before_event(start + timedelta(seconds=1), start))
            self.assertFalse(before_event(start.replace(tzinfo=None), start))
            self.assertTrue(before_event(
                (start - timedelta(seconds=1)).astimezone(timezone(timedelta(hours=9))), start))

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ContractTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
    print("V2_OFFLINE_CONTRACT_OK: KEIRIN and JRA synthetic units; no external writes")


if __name__ == "__main__":
    import argparse
    import json
    import sys
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--compare-snapshots", action="store_true",
                      help="Read target-only comparison JSON on stdin; print counts only")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        try:
            report = read_comparison_payload(json.load(sys.stdin))
        except (ValueError, TypeError, RecursionError):
            report = {"status": "READBACK_INVALID", "scope": "supplied_rows_only",
                      "formalPass": False, "writes": 0}
        print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        if report["status"] != "READBACK_MATCH":
            raise SystemExit(1)
