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
    # Adapter-defined canonical key; include race ID and participant number.
    key: tuple[str, ...]
    values: tuple[str, ...]


# Use ordered immutable rows per ledger; names/headers remain adapter-owned.
Snapshot = tuple[tuple[str, tuple[Row, ...]], ...]


def snapshot(ledgers: Mapping[str, tuple[Row, ...]]) -> Snapshot:
    if not ledgers:
        raise ValueError("missing ledgers")
    out = []
    for name, rows in sorted(ledgers.items()):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("invalid ledger name")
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
    existing = {name: {row.key: row for row in rows} for name, rows in old}
    seen = 0
    total = sum(len(rows) for _, rows in new)
    for name, rows in new:
        for row in rows:
            prior = existing[name].get(row.key)
            if prior is not None:
                if prior != row:
                    return Plan(Decision.PREWRITE_REJECTED, old, old, total, "conflicting_key")
                seen += 1
    if seen == total:
        return Plan(Decision.VERIFIED_NO_CHANGE, old, old, total, "identical_unit")
    if seen:
        return Plan(Decision.PREWRITE_REJECTED, old, old, total, "partial_unit")
    additions = dict(new)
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
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true", required=True)
    parser.parse_args()
    self_test()
