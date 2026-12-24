"""Exercise the real Git transport against a local bare remote."""
import json
import tempfile
import unittest
from pathlib import Path
from public_status_push import git, publish, STATUS, SCHEMA, SCOPE


def snapshot(second, count=1):
    return (json.dumps({"schema": SCHEMA, "scope": SCOPE,
                        "audited_at": f"2026-12-24T20:00:{second:02d}+09:00",
                        "results": {"verified_races": count}}) + "\n").encode()


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.remote, self.root, self.other = [base / x for x in ("remote.git", "root", "other")]
        git(base, "init", "--bare", "--initial-branch=main", str(self.remote))
        git(base, "clone", str(self.remote), str(self.root))
        self.configure(self.root)
        (self.root / STATUS).parent.mkdir()
        (self.root / STATUS).write_bytes(snapshot(1))
        (self.root / "preserve.txt").write_text("initial")
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "initial")
        git(self.root, "push", "origin", "HEAD:main")
        git(base, "clone", str(self.remote), str(self.other))
        self.configure(self.other)
        (self.root / STATUS).write_bytes(snapshot(2))

    def configure(self, path):
        git(path, "config", "user.email", "test@example.invalid")
        git(path, "config", "user.name", "Test")

    def remote_file(self, path):
        return git(self.remote, "show", f"refs/heads/main:{path}").stdout

    def competing_commit(self, data=None):
        (self.other / "preserve.txt").write_text("concurrent edit")
        if data is not None:
            (self.other / STATUS).write_bytes(data)
        git(self.other, "add", ".")
        git(self.other, "commit", "-m", "concurrent edit")
        git(self.other, "push", "origin", "HEAD:main")

    def test_normal_and_replay(self):
        self.assertEqual(publish(self.root), "published")
        self.assertEqual(self.remote_file(STATUS), snapshot(2))
        self.assertEqual(publish(self.root), "unchanged")

    def test_conflicting_main_commit_is_preserved(self):
        def race(attempt):
            if attempt == 1:
                self.competing_commit()
        self.assertEqual(publish(self.root, race), "published")
        self.assertEqual(self.remote_file("preserve.txt"), b"concurrent edit")
        self.assertEqual(self.remote_file(STATUS), snapshot(2))
        self.assertEqual((self.root / "preserve.txt").read_text(), "initial")

    def test_later_audit_wins_after_race(self):
        self.assertEqual(publish(self.root, lambda _: self.competing_commit(snapshot(3, 3))), "newer_remote")
        self.assertEqual(self.remote_file(STATUS), snapshot(3, 3))

    def test_same_timestamp_conflict_fails_without_overwrite(self):
        self.competing_commit(snapshot(2, 9))
        with self.assertRaisesRegex(RuntimeError, "same audit timestamp"):
            publish(self.root)
        self.assertEqual(self.remote_file(STATUS), snapshot(2, 9))

    def test_persistent_conflicts_are_bounded(self):
        attempts = []
        def race(attempt):
            attempts.append(attempt)
            (self.other / "preserve.txt").write_text(f"concurrent edit {attempt}")
            git(self.other, "add", "preserve.txt")
            git(self.other, "commit", "-m", f"concurrent {attempt}")
            git(self.other, "push", "origin", "HEAD:main")
        with self.assertRaisesRegex(RuntimeError, "retry limit"):
            publish(self.root, race)
        self.assertEqual(attempts, [1, 2, 3])
        self.assertEqual(self.remote_file(STATUS), snapshot(1))
        self.assertEqual(self.remote_file("preserve.txt"), b"concurrent edit 3")

    def test_rejected_without_main_change_fails(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "without main advancing"):
            publish(self.root)
        self.assertEqual(self.remote_file(STATUS), snapshot(1))


if __name__ == "__main__":
    unittest.main()
