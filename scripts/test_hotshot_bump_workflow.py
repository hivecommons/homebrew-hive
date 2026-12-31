"""Tests for the inline shell logic in .github/workflows/hotshot-bump.yml.

The hotshot release workflow pushes a `hotshot-vX.Y.Z` branch to this tap with
a write deploy key, and hotshot-bump.yml opens the pull request for it and
approves the runs GitHub holds on a github-actions[bot] PR. Both happen
without a human, so the conditions under which the step acts are a trust
decision: the branch name, and a diff limited to Formula/hotshot.rb. These
tests pull the step's exact shell out of the workflow, stub `gh` with
fixture-backed responses that still run the real `--jq` filters, and check
what each push produces.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "hotshot-bump.yml"
STEP_NAME = "Open the hotshot bump PR and release its held runs"

REPO = "o/r"
HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"

# Every `gh` call is `gh api`; the stub maps the request to a fixture file in
# $GH_STUB_DIR, applies the workflow's own --jq filter with the real jq, and
# logs the argv so tests can assert what was (not) opened or approved.
GH_STUB = r"""#!/usr/bin/env bash
set -euo pipefail
call="$*"; printf '%s\n' "${call//$'\n'/\\n}" >>"$GH_STUB_DIR/calls.log"
[[ "${1:-}" == api ]] || { echo "stub gh: unexpected subcommand: $*" >&2; exit 97; }
shift
method=GET path="" filter=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -X) method="$2"; shift 2 ;;
    --jq) filter="$2"; shift 2 ;;
    -f) shift 2 ;;
    --paginate) shift ;;
    *) path="$1"; shift ;;
  esac
done
case "$method $path" in
  "GET repos/"*"/compare/"*) fixture=compare.json ;;
  "GET repos/"*"/pulls?"*) fixture=pulls.json ;;
  "POST repos/"*"/pulls") fixture=created.json ;;
  "GET repos/"*"/actions/runs?"*) fixture=runs.json ;;
  "POST repos/"*"/actions/runs/"*"/approve") exit 0 ;;
  *) echo "stub gh: unexpected request: $method $path" >&2; exit 98 ;;
esac
file="$GH_STUB_DIR/$fixture"
[[ -e "$file" ]] || { echo "stub gh: no fixture for $path" >&2; exit 99; }
if [[ -n "$filter" ]]; then jq -r "$filter" "$file"; else cat "$file"; fi
"""

SLEEP_STUB = "#!/usr/bin/env bash\necho \"sleep $*\" >>\"$GH_STUB_DIR/calls.log\"\n"


def step() -> str:
    match = re.search(rf"- name: {re.escape(STEP_NAME)}\n(.*?)(?=^  [#\w]|\Z)", WORKFLOW.read_text(), re.S | re.M)
    if not match:
        raise AssertionError("bump step not found in hotshot-bump.yml")
    return match.group(1)


def step_script() -> str:
    match = re.search(r"^        run: \|\n(.*)\Z", step(), re.S | re.M)
    if not match:
        raise AssertionError("bump step has no `run: |` block")
    return textwrap.dedent(match.group(1))


def compare(*filenames: str) -> dict:
    return {"files": [{"filename": name} for name in filenames]}


def runs(*heads: tuple[int, str]) -> dict:
    return {"workflow_runs": [{"id": run_id, "head_repository": {"full_name": repo}} for run_id, repo in heads]}


@unittest.skipUnless(shutil.which("jq"), "jq not installed")
class HotshotBumpStepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hotshot-bump-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub_dir = self.tmp / "stub"
        self.stub_dir.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("gh", GH_STUB), ("sleep", SLEEP_STUB)):
            stub = self.bin / name
            stub.write_text(text)
            stub.chmod(0o755)
        self.fixture("compare.json", compare("Formula/hotshot.rb"))
        self.fixture("pulls.json", [])
        self.fixture("created.json", {"number": 42})
        self.fixture("runs.json", runs((101, REPO)))

    def fixture(self, name: str, payload) -> None:
        (self.stub_dir / name).write_text(json.dumps(payload))

    def run_step(self, branch: str = "hotshot-v1.2.3", **env_overrides: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "GH_STUB_DIR": str(self.stub_dir),
            "GH_TOKEN": "stub",
            "GH_REPO": REPO,
            "BASE": "main",
            "BRANCH": branch,
            "HEAD_SHA": HEAD_SHA,
            "POLL_SECONDS": "10",
            "POLL_ATTEMPTS": "3",
            **env_overrides,
        }
        return subprocess.run(["bash", "-c", step_script()], env=env, capture_output=True, text=True)

    def calls(self) -> list[str]:
        log = self.stub_dir / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def created(self) -> list[str]:
        return [c for c in self.calls() if c.startswith(f"api -X POST repos/{REPO}/pulls ")]

    def approved(self) -> list[str]:
        return [re.search(r"actions/runs/(\d+)/approve", c).group(1) for c in self.calls() if "/approve" in c]

    def assert_refused(self, proc: subprocess.CompletedProcess, reason: str) -> None:
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(reason, proc.stderr)
        self.assertEqual(self.created(), [], "no PR may be opened on this path")
        self.assertEqual(self.approved(), [], "no run may be approved on this path")

    def test_workflow_runs_only_for_hotshot_version_branches_with_scoped_permissions(self):
        text = WORKFLOW.read_text()
        self.assertIn('  push:\n    branches: ["hotshot-v*"]\n', text)
        self.assertNotIn("pull_request", text.split("jobs:")[0])
        self.assertIn("\npermissions: {}\n", text)
        self.assertIn("      actions: write\n      contents: read\n      pull-requests: write\n", text)

    def test_formula_only_branch_opens_the_pr_and_approves_its_held_run(self):
        proc = self.run_step()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Opened bump PR #42 for hotshot-v1.2.3", proc.stdout)
        created = self.created()
        self.assertEqual(len(created), 1)
        self.assertIn("head=hotshot-v1.2.3", created[0])
        self.assertIn("base=main", created[0])
        self.assertIn("title=🌱 hotshot: bump to v1.2.3", created[0])
        self.assertIn("https://github.com/hivecommons/hotshot/releases/tag/v1.2.3", created[0])
        self.assertEqual(self.approved(), ["101"])
        self.assertIn(f"api repos/{REPO}/compare/main...{HEAD_SHA}", self.calls()[0])
        self.assertTrue(any(f"pulls?state=open&head=o:hotshot-v1.2.3" in c for c in self.calls()))
        self.assertTrue(any(f"head_sha={HEAD_SHA}&status=action_required" in c for c in self.calls()))

    def test_open_pr_is_not_duplicated_but_its_held_run_is_still_approved(self):
        self.fixture("pulls.json", [{"number": 7}])
        proc = self.run_step()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Bump PR #7 is already open", proc.stdout)
        self.assertEqual(self.created(), [])
        self.assertEqual(self.approved(), ["101"])

    def test_branch_changing_any_other_file_is_refused(self):
        for files in (
            ("Formula/hotshot.rb", ".github/workflows/ci.yml"),
            ("Formula/crux.rb",),
            ("Formula/hotshot.rb", "Formula/contribute.rb"),
            (),
        ):
            with self.subTest(files=files):
                self.setUp()
                self.fixture("compare.json", compare(*files))
                self.assert_refused(self.run_step(), "must change Formula/hotshot.rb and nothing else")

    def test_branch_name_must_be_a_plain_version(self):
        for branch in ("hotshot-v1.2", "hotshot-v1.2.3-rc1", "hotshot-vnext", "hotshot-v1.2.3/x"):
            with self.subTest(branch=branch):
                self.setUp()
                self.assert_refused(self.run_step(branch=branch), "is not hotshot-vX.Y.Z")
                self.assertEqual(self.calls(), [], "a refused branch name makes no API call")

    def test_runs_held_for_another_repository_are_not_approved(self):
        self.fixture("runs.json", runs((201, "fork/r"), (202, REPO)))
        proc = self.run_step()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.approved(), ["202"])

    def test_no_held_run_warns_after_the_polls_and_still_succeeds(self):
        self.fixture("runs.json", runs())
        proc = self.run_step()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.approved(), [])
        self.assertEqual([c for c in self.calls() if c.startswith("sleep")], ["sleep 10"] * 3)
        self.assertIn("::warning::no held run appeared", proc.stdout)
        self.assertEqual(len(self.created()), 1)


class NotifyFailureCheckoutTests(unittest.TestCase):
    def test_runs_the_default_branch_script_not_the_pushed_one(self):
        # The job holds issues: write and runs scripts/tracking-issue.sh, so
        # it must not take that script from a branch the deploy key pushed.
        job = WORKFLOW.read_text(encoding="utf-8").split("  notify-failure:\n", 1)[1]
        self.assertEqual(job.count("uses: actions/checkout@"), 1)
        checkout = job.split("uses: actions/checkout@", 1)[1].split("- name:", 1)[0]
        self.assertIn("ref: ${{ github.event.repository.default_branch }}", checkout)
        self.assertIn("persist-credentials: false", checkout)


if __name__ == "__main__":
    unittest.main()
