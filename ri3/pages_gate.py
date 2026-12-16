"""Read-only Pages deployment gate; never enables or changes Pages settings."""
import json
import os
import re
import sys
import unittest
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_api(path):
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN_MISSING")
    req = urllib.request.Request(
        "https://api.github.com" + path,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": "Bearer " + token,
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as r:
            raw = r.read(1048577)
            if len(raw) > 1048576:
                raise RuntimeError("API_RESPONSE_TOO_LARGE")
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (OSError, ValueError):
        raise RuntimeError("API_READ_FAILED") from None


def evaluate(get, event, repo, run_id="", attempt=""):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise RuntimeError("INVALID_REPOSITORY")
    if event == "workflow_run":
        if not all(re.fullmatch(r"[1-9][0-9]*", v) for v in (run_id, attempt)):
            raise RuntimeError("INVALID_UPSTREAM_RUN")
        code, data = get(f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        if code != 200:
            raise RuntimeError(f"UPSTREAM_JOBS_HTTP_{code}")
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise RuntimeError("UPSTREAM_JOBS_INVALID")
        jobs = data["jobs"]
        if data.get("total_count") != len(jobs) or not all(isinstance(j, dict) for j in jobs):
            raise RuntimeError("UPSTREAM_JOBS_INCOMPLETE")
        publish = [j for j in jobs if j.get("name") == "publish"]
        if len(publish) != 1 or publish[0].get("status") != "completed":
            raise RuntimeError("UPSTREAM_PUBLISH_UNCONFIRMED")
        if publish[0].get("conclusion") == "skipped":
            return False, "UPSTREAM_PUBLISH_SKIPPED"
        if publish[0].get("conclusion") != "success":
            raise RuntimeError("UPSTREAM_PUBLISH_NOT_SUCCESSFUL")
    elif event not in ("push", "workflow_dispatch"):
        raise RuntimeError("UNEXPECTED_EVENT")
    code, data = get(f"/repos/{repo}/pages")
    if code == 404:
        return False, "PAGES_UNAVAILABLE_HTTP_404"
    if code != 200:
        raise RuntimeError(f"PAGES_HTTP_{code}")
    if not isinstance(data, dict):
        raise RuntimeError("PAGES_RESPONSE_INVALID")
    if data.get("build_type") == "legacy":
        return False, "PAGES_NOT_WORKFLOW"
    if data.get("build_type") != "workflow":
        raise RuntimeError("PAGES_BUILD_TYPE_UNKNOWN")
    return True, "READY"


def main():
    ready, status = evaluate(read_api, os.environ["GITHUB_EVENT_NAME"],
                             os.environ["GITHUB_REPOSITORY"],
                             os.environ.get("UPSTREAM_RUN_ID", ""),
                             os.environ.get("UPSTREAM_RUN_ATTEMPT", ""))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"ready={str(ready).lower()}\nstatus={status}\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        out.write(f"## Pages preflight: {status}\n")
        if ready:
            out.write("Configuration confirmed; deployment may proceed.\n")
        elif status == "UPSTREAM_PUBLISH_SKIPPED":
            out.write("No upstream publication; deployment skipped.\n")
        else:
            out.write("BLOCKED: Pages availability/configuration unconfirmed; deployment skipped. No live publication verified.\n")
    level = "warning" if status.startswith("PAGES_") else "notice"
    print(f"::{level}::Pages preflight: {status}")


class GateTests(unittest.TestCase):
    repo = "owner/repo"

    def test_unavailable(self):
        self.assertEqual(evaluate(lambda _: (404, None), "push", self.repo),
                         (False, "PAGES_UNAVAILABLE_HTTP_404"))

    def test_legacy(self):
        self.assertEqual(evaluate(lambda _: (200, {"build_type": "legacy"}), "push", self.repo),
                         (False, "PAGES_NOT_WORKFLOW"))

    def test_ready(self):
        self.assertEqual(evaluate(lambda _: (200, {"build_type": "workflow"}), "workflow_dispatch", self.repo),
                         (True, "READY"))

    def test_skipped_publish(self):
        def get(path):
            self.assertEqual(path, "/repos/owner/repo/actions/runs/42/attempts/2/jobs?per_page=100")
            return 200, {"total_count": 1, "jobs": [{"name": "publish", "status": "completed", "conclusion": "skipped"}]}
        self.assertEqual(evaluate(get, "workflow_run", self.repo, "42", "2"),
                         (False, "UPSTREAM_PUBLISH_SKIPPED"))

    def test_successful_publish(self):
        for pages_response, expected in [((200, {"build_type": "workflow"}), (True, "READY")),
                                          ((404, None), (False, "PAGES_UNAVAILABLE_HTTP_404"))]:
            calls = []
            def get(path):
                calls.append(path)
                if path.endswith("jobs?per_page=100"):
                    return 200, {"total_count": 1, "jobs": [{"name": "publish", "status": "completed", "conclusion": "success"}]}
                self.assertEqual(path, "/repos/owner/repo/pages")
                return pages_response
            self.assertEqual(evaluate(get, "workflow_run", self.repo, "42", "2"), expected)
            self.assertEqual(len(calls), 2)

    def test_ambiguous_or_failed_publish(self):
        job = {"name": "publish", "status": "completed", "conclusion": "success"}
        for data in [{"total_count": 1, "jobs": []},
                     {"total_count": 2, "jobs": [job, job]},
                     {"total_count": 1, "jobs": [dict(job, conclusion="failure")]},
                     {"total_count": 0, "jobs": []}]:
            with self.assertRaises(RuntimeError):
                evaluate(lambda _: (200, data), "workflow_run", self.repo, "42", "2")

    def test_unexpected_api_errors(self):
        for code in (403, 429, 500):
            with self.assertRaisesRegex(RuntimeError, f"PAGES_HTTP_{code}"):
                evaluate(lambda _: (code, None), "push", self.repo)
        with self.assertRaisesRegex(RuntimeError, "UPSTREAM_JOBS_HTTP_404"):
            evaluate(lambda _: (404, None), "workflow_run", self.repo, "42", "2")
        with self.assertRaisesRegex(RuntimeError, "PAGES_BUILD_TYPE_UNKNOWN"):
            evaluate(lambda _: (200, {}), "push", self.repo)

    def test_invalid_run(self):
        with self.assertRaisesRegex(RuntimeError, "INVALID_UPSTREAM_RUN"):
            evaluate(lambda _: self.fail("unexpected API call"), "workflow_run", self.repo, "42", "")


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        unittest.main(argv=[sys.argv[0]])
    elif sys.argv[1:] == ["check"]:
        try:
            main()
        except RuntimeError as exc:
            sys.exit(str(exc))
    else:
        sys.exit("Usage: pages_gate.py check|self-test")
