"""Publish an audited aggregate without overwriting concurrent main changes."""
import json
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

STATUS = "ri3/public-status.json"
SCHEMA = "ri3.jra.audit-status.v1"
SCOPE = "RI3_VERIFIED_LEDGER_COUNTS_ONLY"
MAX_ATTEMPTS = 3


def git(root, *args, check=True):
    return subprocess.run(["git", "-C", str(root), *args], check=check,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def audited_time(raw):
    obj = json.loads(raw)
    if obj.get("schema") != SCHEMA or obj.get("scope") != SCOPE:
        raise ValueError("unexpected aggregate schema or scope")
    value = obj["audited_at"]
    t = datetime.fromisoformat(value)
    if t.utcoffset() != timedelta(hours=9) or t.isoformat(timespec="seconds") != value:
        raise ValueError("invalid audit timestamp")
    return t


def fetch_main(root):
    git(root, "fetch", "--no-tags", "origin", "refs/heads/main")
    return git(root, "rev-parse", "FETCH_HEAD").stdout.decode().strip()


def publish(root, before_push=None):
    root = Path(root).resolve()
    candidate = (root / STATUS).read_bytes()
    candidate_at = audited_time(candidate)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        base = fetch_main(root)
        current = git(root, "show", f"{base}:{STATUS}").stdout
        current_at = audited_time(current)
        if current == candidate:
            print("RI3_PUBLIC_PUSH_UNCHANGED")
            return "unchanged"
        if current_at > candidate_at:
            print("RI3_PUBLIC_PUSH_NEWER_REMOTE")
            return "newer_remote"
        if current_at == candidate_at:
            raise RuntimeError("same audit timestamp with different content; do not overwrite")
        # Only this isolated worktree is modified; never rebase/reset the source checkout.
        with tempfile.TemporaryDirectory(prefix="ri3-public-push-") as tmp:
            work = Path(tmp) / "checkout"
            git(root, "worktree", "add", "--detach", str(work), base)
            try:
                (work / STATUS).write_bytes(candidate)
                git(work, "add", "--", STATUS)
                git(work, "commit", "-m", "RI3: update verified JRA and NAR aggregate status")
                if before_push is not None:  # deterministic integration tests only
                    before_push(attempt)
                push = git(work, "push", "origin", "HEAD:refs/heads/main", check=False)
                if push.returncode == 0:
                    print(f"RI3_PUBLIC_PUSH_SUCCESS attempt={attempt}")
                    return "published"
            finally:
                git(root, "worktree", "remove", "--force", str(work))
        # Retry only when main actually moved. Authentication/other failures stay visible.
        if fetch_main(root) == base:
            raise RuntimeError("aggregate push failed without main advancing")
        print(f"RI3_PUBLIC_PUSH_CONCURRENT_UPDATE attempt={attempt}")
    # If another run finished with equal/newer data after the final rejection, it is safe.
    base = fetch_main(root)
    current = git(root, "show", f"{base}:{STATUS}").stdout
    if current == candidate:
        return "unchanged"
    if audited_time(current) > candidate_at:
        return "newer_remote"
    raise RuntimeError("aggregate push conflict retry limit reached")


if __name__ == "__main__":
    publish(Path(__file__).resolve().parents[1])
