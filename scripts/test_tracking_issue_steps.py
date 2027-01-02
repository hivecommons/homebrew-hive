"""Tests for the "tracking issue" steps shared by six scheduled workflows.

crux.yml, hotshot.yml and quorum-companion.yml also open a "behind upstream"
issue from their hand-copied "Check upstream release" step; those steps are
covered at the bottom of this file.

convert.yml, crux.yml, hotshot.yml, quorum-companion.yml, contribute-serve-check.yml and osv-lockfile-scan.yml each end in a notify-failure job that
keeps exactly one issue open while scheduled runs are red and closes it when
a later scheduled run is green; convert-freshness.yml does the same for the
convert.yml schedule itself going quiet and for the weekly drift workflows
(crux.yml, hotshot.yml, quorum-companion.yml, contribute-serve-check.yml, osv-lockfile-scan.yml), whose schedules can be silently
disabled the same way. For convert.yml the freshness check also requires a
recent successful scheduled run, because a job that hits its timeout-minutes
is cancelled rather than failed and notify-failure then writes nothing while
every run times out (#523). A cancelled dispatch-triggered run (a job timeout
or a superseded pending run in the per-channel concurrency group) has no such
backstop — the sweep queries only scheduled runs and the candidate channel
converts only via dispatch — so notify-failure reports it directly (#581). The
freshness sweep also fault-isolates its six
checks and reports its own failure through a "Convert freshness check failing"
issue, because it is the only detector for those workflows and a single failed
gh call used to abort it silently (#564). A check whose workflow has no
scheduled run at all only reports once the workflow itself is older than the
check window — a newly added workflow has no runs until its first cron fires,
up to a week for the weekly drift workflows (#611). Each step used to be a hand-copied
shell block carrying the same five-way decision (create / comment / close /
leave alone / leave alone), and a copy that drifted failed silently: nobody
is watching a scheduled run's log. That decision table now lives in
scripts/tracking-issue.sh (`report` = comment-or-create, `recover` =
close-or-leave, both behind an exact-title lookup); each step keeps only its
per-signal conditions — which needs.*.result counts as failure, which events
may close, the per-signal title and runbook — and calls the script.
hotshot-bump.yml has the same kind of job for
its push-triggered runs, where any later success closes the issue. These tests pull each step's exact shell out
of its workflow, stub `gh` with fixture-backed responses that still run the
workflow's own --jq filters, and check which GitHub write each outcome makes,
so both the shared script's decision table and each step's wiring stay
pinned.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

REPO = "o/r"
RUN_URL = "https://github.com/o/r/actions/runs/4242"
NOTIFY_STEP = "Open or update the tracking issue on failure, close it on success"
FRESHNESS_STEP = "Open or update the tracking issue when stale, close it when fresh"

# Every write goes through the gh CLI; the stub answers the reads from
# fixtures in $GH_STUB_DIR (applying the --jq filter with the real jq), accepts
# the three writes, and logs each argv so tests can assert what happened.
GH_STUB = r"""#!/usr/bin/env bash
set -euo pipefail
# One record per call; issue bodies span lines, so newlines are escaped.
record=""
for arg in "$@"; do record+="${arg//$'\n'/\\n}"$'\x1f'; done
printf '%s\n' "$record" >>"$GH_STUB_DIR/calls.log"
case "${1:-} ${2:-}" in
  "issue list"|"run list")
    [[ "$1" == issue ]] && fixture=issues.json || fixture=runs.json
    filter=""
    shift 2
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --jq) filter="$2"; shift 2 ;;
        --workflow)
          # A per-workflow fixture lets one workflow be stale while the others
          # are fresh; runs.json stays the shared fallback.
          [[ -e "$GH_STUB_DIR/runs-$2.json" ]] && fixture="runs-$2.json"
          shift 2 ;;
        --status)
          # A --status success query reads its own fixture (with the workflow
          # one as the fallback), so a workflow can be fresh by started-at
          # while its last success is old. Relies on --workflow coming first,
          # the way the workflow writes the command.
          [[ -e "$GH_STUB_DIR/${fixture%.json}-success.json" ]] && fixture="${fixture%.json}-success.json"
          shift 2 ;;
        --search|--state|--json|--event|--limit) shift 2 ;;
        *) echo "stub gh: unexpected list flag: $1" >&2; exit 97 ;;
      esac
    done
    file="$GH_STUB_DIR/$fixture"
    [[ -e "$file" ]] || { echo "stub gh: no fixture $fixture" >&2; exit 99; }
    # A fail-<fixture> marker simulates a gh error (rate limit, 5xx, network)
    # for just that read, so a test can fail one check's call and assert the
    # rest of the sweep still runs (#564).
    [[ -e "$GH_STUB_DIR/fail-$fixture" ]] && { echo "stub gh: simulated failure on $fixture" >&2; exit 1; }
    jq -r "$filter" "$file" ;;
  "release view")
    filter=""
    shift 2
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --jq) filter="$2"; shift 2 ;;
        --repo|--json) shift 2 ;;
        *) echo "stub gh: unexpected release flag: $1" >&2; exit 97 ;;
      esac
    done
    file="$GH_STUB_DIR/release.json"
    [[ -e "$file" ]] || { echo "stub gh: no fixture release.json" >&2; exit 99; }
    jq -r "$filter" "$file" ;;
  api\ *)
    # The freshness sweep reads a workflow's created_at — its onboarding
    # grace clock (#611) — from the workflows API; one fixture per
    # workflow, named by the workflow file at the end of the path.
    workflow_file="${2##*/}"
    filter=""
    shift 2
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --jq) filter="$2"; shift 2 ;;
        *) echo "stub gh: unexpected api flag: $1" >&2; exit 97 ;;
      esac
    done
    file="$GH_STUB_DIR/workflow-$workflow_file.json"
    [[ -e "$file" ]] || { echo "stub gh: no fixture workflow-$workflow_file.json" >&2; exit 99; }
    [[ -e "$GH_STUB_DIR/fail-workflow-$workflow_file.json" ]] && { echo "stub gh: simulated failure on workflow-$workflow_file.json" >&2; exit 1; }
    jq -r "$filter" "$file" ;;
  "issue comment")
    [[ -e "$GH_STUB_DIR/fail-issue-comment" ]] && { echo "stub gh: simulated failure on issue comment" >&2; exit 1; }
    exit 0 ;;
  "issue create"|"issue close") exit 0 ;;
  *) echo "stub gh: unexpected subcommand: $*" >&2; exit 98 ;;
esac
"""


def step_script(workflow: str, name: str) -> str:
    text = (WORKFLOWS / workflow).read_text()
    match = re.search(
        rf"- name: {re.escape(name)}\n(.*?)        run: \|\n(.*?)(?=\n      - name: |\n  \w|\Z)",
        text,
        re.S,
    )
    if not match:
        raise AssertionError(f"step {name!r} with a `run: |` block not found in {workflow}")
    return textwrap.dedent(match.group(2))


def step_literal_env(workflow: str, name: str) -> dict[str, str]:
    """Return the step's literal (non-expression) `env:` values."""
    text = (WORKFLOWS / workflow).read_text()
    match = re.search(rf"- name: {re.escape(name)}\n\s+env:\n(.*?)\n\s+run: \|", text, re.S)
    if not match:
        raise AssertionError(f"step {name!r} has no `env:` block in {workflow}")
    env = {}
    for line in match.group(1).splitlines():
        kv = re.match(r'\s+([A-Z_]+): "(.*)"$', line)
        if kv:
            env[kv.group(1)] = kv.group(2)
    return env


def iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


class Call:
    """One logged gh invocation, split back into argv."""

    def __init__(self, record: str):
        self.argv = record.rstrip("\x1f").split("\x1f")

    @property
    def action(self) -> str:
        return " ".join(self.argv[:2])

    def flag(self, name: str) -> str:
        return self.argv[self.argv.index(name) + 1]


@unittest.skipUnless(shutil.which("jq"), "jq not installed")
class TrackingIssueStepBase(unittest.TestCase):
    workflow = ""
    step = ""
    title = ""
    # Where a newly created issue must send its reader.
    runbook = "runbooks/"

    def setUp(self):
        if not self.workflow:
            self.skipTest("abstract base")
        self.tmp = Path(tempfile.mkdtemp(prefix="tracking-issue-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub_dir = self.tmp / "stub"
        self.stub_dir.mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.bin = gh.parent
        self.fixture("issues.json", [])
        self.fixture("runs.json", [])

    def fixture(self, name: str, payload) -> None:
        (self.stub_dir / name).write_text(json.dumps(payload))

    def existing_issue(self, number: int = 31, title: str | None = None) -> None:
        self.fixture("issues.json", [{"number": number, "title": title or self.title}])

    def run_step(
        self, event: str = "schedule", cwd: Path | None = None, check: bool = True, **env_overrides: str
    ) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            **step_literal_env(self.workflow, self.step),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "GH_STUB_DIR": str(self.stub_dir),
            "GH_TOKEN": "stub",
            "GH_REPO": REPO,
            "RUN_URL": RUN_URL,
            "GITHUB_WORKFLOW": self.workflow,
            "GITHUB_EVENT_NAME": event,
            **env_overrides,
        }
        # The steps call ./scripts/tracking-issue.sh, so they run from the
        # repository root — the checkout their job provides — unless a test
        # supplies its own working tree (the upstream checks read a formula
        # from one).
        proc = subprocess.run(
            ["bash", "-c", step_script(self.workflow, self.step)],
            env=env,
            cwd=cwd or REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if check:
            self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def calls(self) -> list[Call]:
        log = self.stub_dir / "calls.log"
        return [Call(r) for r in log.read_text().splitlines()] if log.exists() else []

    def writes(self) -> list[Call]:
        return [c for c in self.calls() if c.action in ("issue create", "issue comment", "issue close")]

    def assert_only_write(self, action: str) -> Call:
        writes = self.writes()
        self.assertEqual([w.action for w in writes], [action])
        return writes[0]

    def assert_no_write(self) -> None:
        self.assertEqual([w.action for w in self.writes()], [])


class TrackingIssueContract(TrackingIssueStepBase):
    """The decision table every tracking-issue step shares."""

    def test_lookup_matches_the_title_exactly(self):
        """The --jq filter must not pick up an issue that merely contains the title."""
        self.fixture("issues.json", [{"number": 8, "title": f"{self.title} (old)"}, {"number": 9, "title": self.title}])
        self.failing()
        self.assertEqual(self.assert_only_write("issue comment").argv[2], "9")

    def test_failure_without_an_issue_creates_one_pointing_at_the_run(self):
        self.failing()
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)
        self.assertIn(RUN_URL, call.flag("--body"))
        self.assertIn(self.runbook, call.flag("--body"), "the issue must point at its runbook")

    def test_failure_with_an_open_issue_comments_instead_of_duplicating(self):
        self.existing_issue(31)
        self.failing()
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "31")
        self.assertIn(RUN_URL, call.flag("--body"))

    def test_scheduled_success_closes_the_open_issue(self):
        self.existing_issue(31)
        self.succeeding(event="schedule")
        call = self.assert_only_write("issue close")
        self.assertEqual(call.argv[2], "31")
        self.assertIn(RUN_URL, call.flag("--comment"))

    def test_success_without_an_issue_writes_nothing(self):
        self.succeeding(event="schedule")
        self.assert_no_write()

    def failing(self, event: str = "schedule") -> None:
        raise NotImplementedError

    def succeeding(self, event: str = "schedule") -> None:
        raise NotImplementedError


class NotifyFailureBase(TrackingIssueContract):
    """convert.yml / crux.yml / hotshot.yml: outcome comes from needs.*.result."""

    step = NOTIFY_STEP
    result_var = "RESULT"
    success_value = "success"
    failure_value = "failure"

    def failing(self, event: str = "schedule") -> None:
        self.run_step(event, **{self.result_var: self.failure_value})

    def succeeding(self, event: str = "schedule") -> None:
        self.run_step(event, **{self.result_var: self.success_value})

    def test_manual_dispatch_success_never_closes_the_issue(self):
        """One green `workflow_dispatch` is not evidence the schedule recovered."""
        self.existing_issue(31)
        self.succeeding(event="workflow_dispatch")
        self.assert_no_write()

    def test_manual_dispatch_failure_still_reports(self):
        self.failing(event="workflow_dispatch")
        self.assert_only_write("issue create")

    def test_skipped_or_cancelled_result_writes_nothing(self):
        self.existing_issue(31)
        for result in ("cancelled", "skipped"):
            with self.subTest(result=result):
                self.setUp()
                self.existing_issue(31)
                self.run_step("schedule", **{self.result_var: result})
                self.assert_no_write()


class UpstreamNotifyFailureBase(NotifyFailureBase):
    """crux.yml / hotshot.yml: the closing decision also needs needs.check-upstream.result."""

    def failing(self, event: str = "schedule") -> None:
        self.run_step(event, RESULT="failure", UPSTREAM_RESULT="success")

    def succeeding(self, event: str = "schedule") -> None:
        self.run_step(event, RESULT="success", UPSTREAM_RESULT="success")

    def test_skipped_or_cancelled_result_writes_nothing(self):
        for result in ("cancelled", "skipped"):
            with self.subTest(result=result):
                self.setUp()
                self.existing_issue(31)
                self.run_step("schedule", RESULT=result, UPSTREAM_RESULT=result)
                self.assert_no_write()

    def test_only_a_fully_green_run_closes_the_issue(self):
        for result, upstream in (("success", "skipped"), ("success", "cancelled"), ("skipped", "success")):
            with self.subTest(result=result, upstream=upstream):
                self.setUp()
                self.existing_issue(31)
                self.run_step("schedule", RESULT=result, UPSTREAM_RESULT=upstream)
                self.assert_no_write()

    def test_failed_upstream_check_alone_reports(self):
        self.run_step("schedule", RESULT="success", UPSTREAM_RESULT="failure")
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)
        self.assertIn("check-upstream: failure", call.flag("--body"))

    def test_failed_upstream_check_alone_comments_on_an_open_issue(self):
        self.existing_issue(31)
        self.run_step("schedule", RESULT="success", UPSTREAM_RESULT="failure")
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "31")
        self.assertIn("check-upstream: failure", call.flag("--body"))


class HotshotBumpNotifyFailureTests(TrackingIssueContract):
    """hotshot-bump.yml runs on branch pushes only, so any later success closes."""

    workflow = "hotshot-bump.yml"
    step = NOTIFY_STEP
    title = "hotshot bump PR failing"
    runbook = "Formula/README.md"
    branch = "hotshot-v1.2.3"

    def failing(self, event: str = "push") -> None:
        self.run_step("push", RESULT="failure", BRANCH=self.branch)
        for call in self.writes():
            self.assertIn(self.branch, call.flag("--body"))

    def succeeding(self, event: str = "push") -> None:
        self.run_step("push", RESULT="success", BRANCH=self.branch)

    def test_cancelled_result_writes_nothing(self):
        self.existing_issue(31)
        self.run_step("push", RESULT="cancelled", BRANCH=self.branch)
        self.assert_no_write()


class CruxNotifyFailureTests(UpstreamNotifyFailureBase):
    workflow = "crux.yml"
    title = "crux formula failing"


class HotshotNotifyFailureTests(UpstreamNotifyFailureBase):
    workflow = "hotshot.yml"
    title = "hotshot formula failing"


class QuorumCompanionNotifyFailureTests(UpstreamNotifyFailureBase):
    workflow = "quorum-companion.yml"
    title = "quorum-companion cask failing"


class ContributeServeCheckNotifyFailureTests(NotifyFailureBase):
    workflow = "contribute-serve-check.yml"
    title = "contribute formula assets failing"


class OsvLockfileScanNotifyFailureTests(NotifyFailureBase):
    workflow = "osv-lockfile-scan.yml"
    title = "OSV lockfile scan failing"
    # The scan itself lives in the reusable workflow pinned from hivecommons/hive,
    # so the issue points at that repository's gate doc rather than a local
    # runbooks/ page (hotshot-bump.yml points outside runbooks/ the same way).
    runbook = "https://github.com/hivecommons/hive/blob/v6/src/docs/osv-lockfile-scan-gate.md"


class ConvertNotifyFailureTests(NotifyFailureBase):
    workflow = "convert.yml"
    title = "Convert pipeline failing"
    result_var = "RESULTS"
    success_value = "success success success"
    failure_value = "success failure skipped"

    def test_notify_failure_job_gates_repository_dispatch_runs_in(self):
        """Upstream promotions run via repository_dispatch; the job `if:` must not exclude them (#503)."""
        text = (WORKFLOWS / self.workflow).read_text()
        job = re.search(r"(?ms)^  notify-failure:\n(.*?)(?=^  \S|\Z)", text).group(1)
        self.assertIn("github.event_name == 'repository_dispatch'", job)

    def test_repository_dispatch_failure_still_reports(self):
        """A failed promotion-triggered run must not wait for the next cron to be noticed."""
        self.failing(event="repository_dispatch")
        self.assert_only_write("issue create")

    def test_repository_dispatch_success_never_closes_the_issue(self):
        """A green promotion-triggered run is not evidence the schedule recovered."""
        self.existing_issue(31)
        self.succeeding(event="repository_dispatch")
        self.assert_no_write()

    def test_skipped_or_cancelled_result_writes_nothing(self):
        self.existing_issue(31)
        self.run_step("schedule", RESULTS="success cancelled skipped")
        self.assert_no_write()

    def test_repository_dispatch_cancelled_reports(self):
        """A cancelled promotion-triggered run has no freshness-sweep backstop (#581).

        The sweep queries only `--event schedule`, and the candidate channel
        converts only via dispatch, so a run cancelled by a job timeout or by
        being superseded in the concurrency group would otherwise leave no
        trace until the next dispatch arrives.
        """
        self.run_step("repository_dispatch", RESULTS="success cancelled skipped")
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)
        self.assertIn("cancelled", call.flag("--body"))

    def test_repository_dispatch_cancelled_comments_on_an_open_issue(self):
        self.existing_issue(31)
        self.run_step("repository_dispatch", RESULTS="cancelled skipped skipped")
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "31")
        self.assertIn("cancelled", call.flag("--body"))

    def test_workflow_dispatch_cancelled_reports(self):
        """A manually dispatched run that times out is just as traceless (#581)."""
        self.run_step("workflow_dispatch", RESULTS="success cancelled skipped")
        self.assert_only_write("issue create")

    def test_repository_dispatch_skipped_only_writes_nothing(self):
        """A dispatch run that skipped build/publish found the digest already carried."""
        self.existing_issue(31)
        self.run_step("repository_dispatch", RESULTS="success skipped skipped")
        self.assert_no_write()

    def test_any_failed_job_in_the_chain_reports(self):
        for results in ("failure skipped skipped", "success failure skipped", "success success failure"):
            with self.subTest(results=results):
                self.setUp()
                self.run_step("schedule", RESULTS=results)
                self.assert_only_write("issue create")

    def test_skipped_publish_on_an_unchanged_digest_still_counts_as_success(self):
        """A no-op schedule run (resolve/build ok, publish skipped) must close a stale issue."""
        self.existing_issue(31)
        self.run_step("schedule", RESULTS="success skipped skipped")
        self.assert_only_write("issue close")


class ConvertCandidateFailureTests(TrackingIssueStepBase):
    """Schedules convert only stable, so they must not close a candidate failure."""

    workflow = "convert.yml"
    step = NOTIFY_STEP
    title = "Convert candidate pipeline failing"

    def test_candidate_failure_opens_its_own_issue(self):
        self.run_step("repository_dispatch", RESULTS="success failure skipped", CHANNEL="candidate")
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)

    def test_candidate_dispatch_cancelled_opens_its_own_issue(self):
        """Candidate converts only via dispatch, so a cancelled promotion has no other detector (#581)."""
        self.run_step("repository_dispatch", RESULTS="success cancelled skipped", CHANNEL="candidate")
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)
        self.assertIn("cancelled", call.flag("--body"))

    def test_scheduled_stable_success_keeps_the_candidate_issue_open(self):
        self.existing_issue(31)
        self.run_step("schedule", RESULTS="success skipped skipped", CHANNEL="stable", PUBLISH_RESULT="skipped")
        self.assert_no_write()

    def test_candidate_publish_closes_the_candidate_issue(self):
        self.existing_issue(31)
        self.run_step("workflow_dispatch", RESULTS="success success success", CHANNEL="candidate", PUBLISH_RESULT="success")
        self.assert_only_write("issue close")


class ConvertPushReconversionTests(TrackingIssueStepBase):
    """A failed push re-conversion stays visible after scheduled runs skip the digest."""

    workflow = "convert.yml"
    step = "Track a failed push re-conversion until a stable publish"
    title = "Convert push re-conversion failing"

    def run_results(self, event: str, results: str, channel: str = "stable") -> None:
        self.run_step(event, RESULTS=results, PUBLISH_RESULT=results.split()[-1], CHANNEL=channel)

    def test_notify_failure_job_gates_push_runs_in(self):
        text = (WORKFLOWS / self.workflow).read_text()
        job = re.search(r"(?ms)^  notify-failure:\n(.*?)(?=^  \S|\Z)", text).group(1)
        self.assertIn("github.event_name == 'push'", job)
        self.assertIn("if: github.event_name != 'push'", job)

    def test_push_failure_or_timeout_opens_the_issue(self):
        for results in ("failure skipped skipped", "success failure skipped", "success cancelled skipped"):
            with self.subTest(results=results):
                self.setUp()
                self.run_results("push", results)
                call = self.assert_only_write("issue create")
                self.assertEqual(call.flag("--title"), self.title)

    def test_repeated_push_failure_comments_on_the_open_issue(self):
        self.existing_issue(31)
        self.run_results("push", "success success failure")
        self.assert_only_write("issue comment")

    def test_scheduled_runs_without_a_publish_leave_the_issue_alone(self):
        for results in ("success skipped skipped", "success failure skipped"):
            with self.subTest(results=results):
                self.setUp()
                self.existing_issue(31)
                self.run_results("schedule", results)
                self.assert_no_write()

    def test_stable_publish_closes_the_issue(self):
        self.existing_issue(31)
        self.run_results("push", "success success success")
        self.assert_only_write("issue close")

    def test_candidate_publish_keeps_the_issue_open(self):
        self.existing_issue(31)
        self.run_results("workflow_dispatch", "success success success", channel="candidate")
        self.assert_no_write()


class FreshnessBase(TrackingIssueStepBase):
    """convert-freshness.yml checks one workflow per call; fixtures are per workflow."""

    workflow = "convert-freshness.yml"
    step = FRESHNESS_STEP

    def latest_run(self, age: timedelta, workflow: str = "convert.yml", conclusion: str = "success") -> None:
        self.fixture(f"runs-{workflow}.json", [{"createdAt": iso(age), "conclusion": conclusion}])

    def latest_success(self, age: timedelta, workflow: str = "convert.yml") -> None:
        """The newest scheduled run with --status success."""
        self.fixture(f"runs-{workflow}-success.json", [{"createdAt": iso(age), "conclusion": "success"}])

    def workflow_created(self, age: timedelta, workflow: str = "convert.yml") -> None:
        """When GitHub first registered the workflow: its onboarding grace clock.

        A workflow with no scheduled run yet is only stale once this is
        older than the check window (#611).
        """
        self.fixture(f"workflow-{workflow}.json", {"created_at": iso(age)})

    def fresh_elsewhere(self, exclude: str) -> None:
        """Every other checked workflow has a run fresh enough to stay silent."""
        for other in CHECKED_WORKFLOWS:
            if other != exclude:
                self.latest_run(timedelta(hours=1), workflow=other)


CHECKED_WORKFLOWS = (
    "convert.yml",
    "crux.yml",
    "hotshot.yml",
    "quorum-companion.yml",
    "contribute-serve-check.yml",
    "osv-lockfile-scan.yml",
)


class ConvertFreshnessTests(FreshnessBase, TrackingIssueContract):
    title = "Convert pipeline stale"

    def setUp(self):
        super().setUp()
        self.fresh_elsewhere(exclude="convert.yml")

    def failing(self, event: str = "schedule") -> None:
        self.latest_run(timedelta(hours=13))
        self.run_step(event)

    def succeeding(self, event: str = "schedule") -> None:
        self.latest_run(timedelta(hours=1))
        self.run_step(event)

    def test_max_age_is_twice_the_convert_schedule_period(self):
        self.assertEqual(step_literal_env(self.workflow, self.step)["MAX_AGE_SECONDS"], "43200")

    def test_run_just_inside_the_window_is_fresh(self):
        self.existing_issue(31)
        self.latest_run(timedelta(hours=11, minutes=50))
        self.run_step()
        self.assert_only_write("issue close")

    def test_no_scheduled_run_at_all_is_stale(self):
        """A schedule GitHub silently disabled leaves no run to be old."""
        self.fixture("runs-convert.yml.json", [])
        self.workflow_created(timedelta(days=30))
        self.run_step()
        call = self.assert_only_write("issue create")
        self.assertIn("No scheduled", call.flag("--body"))

    def test_no_scheduled_run_yet_on_a_newly_added_workflow_stays_quiet(self):
        """A workflow younger than the window has not had its first cron yet (#611)."""
        self.fixture("runs-convert.yml.json", [])
        self.workflow_created(timedelta(hours=1))
        self.run_step()
        self.assert_no_write()

    def test_no_scheduled_run_yet_closes_a_leftover_stale_issue(self):
        """A re-added workflow (created_at reset) must not keep its old stale issue open."""
        self.fixture("runs-convert.yml.json", [])
        self.workflow_created(timedelta(hours=1))
        self.existing_issue(31)
        self.run_step()
        call = self.assert_only_write("issue close")
        self.assertEqual(call.argv[2], "31")
        self.assertIn("first cron has not fired", call.flag("--comment"))

    def test_stale_body_names_the_run_and_the_threshold(self):
        self.failing()
        body = self.assert_only_write("issue create").flag("--body")
        self.assertIn("12 hours", body)
        self.assertIn(RUN_URL, body)

    def test_manual_dispatch_with_fresh_run_closes_too(self):
        """Freshness is about convert.yml's schedule, not this workflow's trigger."""
        self.existing_issue(31)
        self.succeeding(event="workflow_dispatch")
        self.assert_only_write("issue close")

    def test_runs_on_time_but_never_succeeding_opens_the_stale_issue(self):
        """A job that hits timeout-minutes is cancelled, not failed, so notify-failure stays quiet (#523)."""
        self.latest_run(timedelta(hours=1), conclusion="cancelled")
        self.latest_success(timedelta(hours=13))
        self.run_step()
        call = self.assert_only_write("issue create")
        body = call.flag("--body")
        self.assertIn("no scheduled run has succeeded", body)
        self.assertIn("12 hours", body)
        self.assertIn(RUN_URL, body)

    def test_runs_on_time_but_never_succeeding_comments_on_an_open_issue(self):
        self.existing_issue(31)
        self.latest_run(timedelta(hours=1), conclusion="cancelled")
        self.latest_success(timedelta(hours=13))
        self.run_step()
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "31")
        self.assertIn("no scheduled run has succeeded", call.flag("--body"))

    def test_no_successful_run_at_all_is_stale(self):
        self.latest_run(timedelta(hours=1), conclusion="cancelled")
        self.fixture("runs-convert.yml-success.json", [])
        self.run_step()
        call = self.assert_only_write("issue create")
        self.assertIn("ever succeeded", call.flag("--body"))

    def test_a_single_cancelled_run_stays_quiet(self):
        """One cancelled run is transient; only a success older than the window reports."""
        self.latest_run(timedelta(hours=1), conclusion="cancelled")
        self.latest_success(timedelta(hours=7))
        self.run_step()
        self.assert_no_write()

    def test_a_success_within_the_window_closes_the_issue_after_timeouts(self):
        self.existing_issue(31)
        self.latest_run(timedelta(hours=1), conclusion="cancelled")
        self.latest_success(timedelta(hours=7))
        self.run_step()
        self.assert_only_write("issue close")


class WeeklyFreshnessBase(FreshnessBase, TrackingIssueContract):
    """The weekly drift workflows get the same treatment, on a weekly threshold."""

    workflow_file = ""

    def setUp(self):
        super().setUp()
        if not self.workflow_file:
            self.skipTest("abstract base")
        self.fresh_elsewhere(exclude=self.workflow_file)

    def failing(self, event: str = "schedule") -> None:
        self.latest_run(timedelta(days=15), workflow=self.workflow_file)
        self.run_step(event)

    def succeeding(self, event: str = "schedule") -> None:
        self.latest_run(timedelta(hours=1), workflow=self.workflow_file)
        self.run_step(event)

    def test_max_age_is_twice_the_weekly_schedule_period(self):
        self.assertEqual(step_literal_env(self.workflow, self.step)["WEEKLY_MAX_AGE_SECONDS"], "1209600")

    def test_run_just_inside_the_window_is_fresh(self):
        self.existing_issue(31)
        self.latest_run(timedelta(days=13, hours=23), workflow=self.workflow_file)
        self.run_step()
        self.assert_only_write("issue close")

    def test_no_scheduled_run_at_all_is_stale(self):
        """A schedule GitHub silently disabled leaves no run to be old."""
        self.fixture(f"runs-{self.workflow_file}.json", [])
        self.workflow_created(timedelta(days=60), workflow=self.workflow_file)
        self.run_step()
        call = self.assert_only_write("issue create")
        self.assertIn("No scheduled", call.flag("--body"))
        self.assertIn(self.workflow_file, call.flag("--body"))

    def test_no_scheduled_run_yet_on_a_newly_added_workflow_stays_quiet(self):
        """A workflow younger than the window has not had its first cron yet (#611).

        The weekly drift workflows run once a week, so a fresh one waits up
        to seven days for its first cron — that silence is onboarding, not
        a disabled schedule.
        """
        self.fixture(f"runs-{self.workflow_file}.json", [])
        self.workflow_created(timedelta(days=1), workflow=self.workflow_file)
        self.run_step()
        self.assert_no_write()

    def test_stale_body_names_the_workflow_and_the_threshold(self):
        self.failing()
        body = self.assert_only_write("issue create").flag("--body")
        self.assertIn("14 days", body)
        self.assertIn(self.workflow_file, body)
        self.assertIn(RUN_URL, body)

    def test_stale_body_points_at_the_automated_detection_runbook(self):
        self.failing()
        body = self.assert_only_write("issue create").flag("--body")
        self.assertIn("runbooks/convert-stalled.md#automated-detection", body)

    def test_runs_on_time_but_no_success_for_two_periods_is_stale(self):
        """A weekly job that times out is cancelled, so notify-failure stays quiet."""
        self.latest_run(timedelta(hours=1), workflow=self.workflow_file, conclusion="cancelled")
        self.latest_success(timedelta(days=15), workflow=self.workflow_file)
        self.run_step()
        body = self.assert_only_write("issue create").flag("--body")
        self.assertIn("no scheduled run has succeeded", body)
        self.assertIn("14 days", body)

    def test_a_single_cancelled_weekly_run_stays_quiet(self):
        self.latest_run(timedelta(hours=1), workflow=self.workflow_file, conclusion="cancelled")
        self.latest_success(timedelta(days=7), workflow=self.workflow_file)
        self.run_step()
        self.assert_no_write()


class CruxFreshnessTests(WeeklyFreshnessBase):
    workflow_file = "crux.yml"
    title = "crux formula stale"


class HotshotFreshnessTests(WeeklyFreshnessBase):
    workflow_file = "hotshot.yml"
    title = "hotshot formula stale"


class QuorumCompanionFreshnessTests(WeeklyFreshnessBase):
    workflow_file = "quorum-companion.yml"
    title = "quorum-companion cask stale"


class ContributeServeCheckFreshnessTests(WeeklyFreshnessBase):
    workflow_file = "contribute-serve-check.yml"
    title = "contribute formula assets stale"


class OsvLockfileScanFreshnessTests(WeeklyFreshnessBase):
    workflow_file = "osv-lockfile-scan.yml"
    title = "OSV lockfile scan stale"


class ConvertFreshnessSweepFailureTests(FreshnessBase):
    """A gh call failing mid-sweep must not abort the remaining checks (#564).

    The sweep is the only detector for the six scheduled workflows, so its own
    error path has to be observable: the check that errored is named in a
    "Convert freshness check failing" tracking issue, the checks after it still
    make their writes, and the run exits non-zero. The issue is what the
    mechanism itself opens, so its create/comment/close lifecycle follows the
    same one-issue pattern as the staleness issues.
    """

    sweep_title = "Convert freshness check failing"

    def fail_read(self, fixture: str) -> None:
        """Simulate a gh error (rate limit, 5xx, network) on one read."""
        (self.stub_dir / f"fail-{fixture}").write_text("")

    def fail_run_list(self, workflow: str) -> None:
        """Make `gh run list --workflow <workflow>` fail for one check only.

        The per-workflow fixture must exist for the stub to resolve it, so the
        run is recorded as fresh before the failure marker claims the read.
        """
        self.latest_run(timedelta(hours=1), workflow=workflow)
        self.fail_read(f"runs-{workflow}.json")

    def all_fresh(self) -> None:
        for workflow in CHECKED_WORKFLOWS:
            self.latest_run(timedelta(hours=1), workflow=workflow)

    def test_failed_read_reports_and_keeps_the_later_checks_running(self):
        """The first check's gh call fails; the remaining checks still run and report."""
        self.fail_run_list("convert.yml")
        self.latest_run(timedelta(days=15), workflow="crux.yml")
        self.latest_run(timedelta(hours=1), workflow="hotshot.yml")
        self.latest_run(timedelta(hours=1), workflow="quorum-companion.yml")
        self.latest_run(timedelta(hours=1), workflow="contribute-serve-check.yml")
        self.latest_run(timedelta(hours=1), workflow="osv-lockfile-scan.yml")
        proc = self.run_step(check=False)
        self.assertNotEqual(proc.returncode, 0, "a failed check must leave the run red")
        creates = [w for w in self.writes() if w.action == "issue create"]
        self.assertEqual(
            [w.flag("--title") for w in creates],
            ["crux formula stale", self.sweep_title],
            "crux.yml is still checked after convert.yml's read failed, and the sweep reports itself",
        )
        self.assertIn("convert.yml", creates[1].flag("--body"))
        self.assertIn(RUN_URL, creates[1].flag("--body"))

    def test_failed_read_comments_on_an_open_sweep_issue(self):
        self.fail_run_list("convert.yml")
        self.fixture("issues.json", [{"number": 41, "title": self.sweep_title}])
        for workflow in ("crux.yml", "hotshot.yml", "quorum-companion.yml", "contribute-serve-check.yml", "osv-lockfile-scan.yml"):
            self.latest_run(timedelta(hours=1), workflow=workflow)
        proc = self.run_step(check=False)
        self.assertNotEqual(proc.returncode, 0)
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "41")
        self.assertIn("convert.yml", call.flag("--body"))

    def test_failed_write_mid_report_keeps_the_later_checks_running(self):
        """A comment failing on hotshot.yml's stale issue must not stop quorum-companion.yml."""
        self.latest_run(timedelta(hours=1))
        self.latest_run(timedelta(hours=1), workflow="crux.yml")
        self.latest_run(timedelta(days=15), workflow="hotshot.yml")
        self.latest_run(timedelta(days=15), workflow="quorum-companion.yml")
        self.latest_run(timedelta(hours=1), workflow="contribute-serve-check.yml")
        self.latest_run(timedelta(hours=1), workflow="osv-lockfile-scan.yml")
        self.fixture("issues.json", [{"number": 7, "title": "hotshot formula stale"}])
        (self.stub_dir / "fail-issue-comment").write_text("")
        proc = self.run_step(check=False)
        self.assertNotEqual(proc.returncode, 0)
        writes = self.writes()
        self.assertEqual([w.action for w in writes], ["issue comment", "issue create", "issue create"])
        self.assertEqual(writes[0].argv[2], "7")
        self.assertEqual(writes[1].flag("--title"), "quorum-companion cask stale")
        self.assertEqual(writes[2].flag("--title"), self.sweep_title)
        self.assertIn("hotshot.yml", writes[2].flag("--body"))

    def test_clean_sweep_closes_the_sweep_issue(self):
        self.all_fresh()
        self.fixture("issues.json", [{"number": 41, "title": self.sweep_title}])
        self.run_step()
        call = self.assert_only_write("issue close")
        self.assertEqual(call.argv[2], "41")

    def test_failing_sweep_lookup_exits_red_without_writes(self):
        """When even the sweep's own issue lookup fails, nothing is written but the run is red."""
        self.all_fresh()
        self.fail_read("issues.json")
        proc = self.run_step(check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_write()


class CheckUpstreamBase(TrackingIssueStepBase):
    """crux.yml / hotshot.yml: compare the formula's pinned tag with the latest upstream release."""

    step = "Check upstream release"
    formula = ""
    pinned = "v1.2.3"

    def setUp(self):
        super().setUp()
        if self.workflow:
            self.title = f"{self.formula} formula behind upstream"
            self.checkout = self.tmp / "checkout"
            # The step calls ./scripts/tracking-issue.sh from its working tree,
            # the checkout its job provides; mirror that here.
            scripts = self.checkout / "scripts"
            scripts.mkdir(parents=True)
            shutil.copy(REPO_ROOT / "scripts" / "tracking-issue.sh", scripts / "tracking-issue.sh")
            self.write_formula(f'  url "{self.url(self.pinned)}"\n')
            self.release(self.pinned)

    def url(self, tag: str) -> str:
        raise NotImplementedError

    def write_formula(self, url_line: str) -> None:
        path = self.checkout / "Formula" / f"{self.formula}.rb"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'class X < Formula\n  desc "x"\n{url_line}end\n')

    def release(self, tag: str) -> None:
        self.fixture("release.json", {"tagName": tag})

    def check(self, event: str = "schedule", **kwargs) -> subprocess.CompletedProcess:
        return self.run_step(event, cwd=self.checkout, **kwargs)

    def test_behind_upstream_without_an_issue_creates_one(self):
        self.release("v1.3.0")
        self.check()
        call = self.assert_only_write("issue create")
        self.assertEqual(call.flag("--title"), self.title)
        body = call.flag("--body")
        for expected in (self.pinned, "v1.3.0", RUN_URL):
            self.assertIn(expected, body)

    def test_behind_upstream_with_an_open_issue_comments_instead_of_duplicating(self):
        self.release("v1.3.0")
        self.existing_issue(31)
        self.check()
        call = self.assert_only_write("issue comment")
        self.assertEqual(call.argv[2], "31")
        self.assertIn(RUN_URL, call.flag("--body"))

    def test_lookup_matches_the_title_exactly(self):
        self.release("v1.3.0")
        self.fixture("issues.json", [{"number": 8, "title": f"{self.title} (old)"}, {"number": 9, "title": self.title}])
        self.check()
        self.assertEqual(self.assert_only_write("issue comment").argv[2], "9")

    def test_matching_scheduled_check_closes_the_open_issue(self):
        self.existing_issue(31)
        self.check("schedule")
        call = self.assert_only_write("issue close")
        self.assertEqual(call.argv[2], "31")
        self.assertIn(RUN_URL, call.flag("--comment"))

    def test_matching_manual_dispatch_never_closes_the_issue(self):
        self.existing_issue(31)
        self.check("workflow_dispatch")
        self.assert_no_write()

    def test_matching_without_an_issue_writes_nothing(self):
        self.check("schedule")
        self.assert_no_write()

    def test_unreadable_formula_fails_the_step(self):
        self.write_formula('  sha256 "abc"\n')
        proc = self.check(check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_write()


class CruxCheckUpstreamTests(CheckUpstreamBase):
    workflow = "crux.yml"
    formula = "crux"

    def url(self, tag: str) -> str:
        return f"https://github.com/hivecommons/crux/releases/download/{tag}/crux_{tag[1:]}_darwin_arm64.tar.gz"


class HotshotCheckUpstreamTests(CheckUpstreamBase):
    workflow = "hotshot.yml"
    formula = "hotshot"

    def url(self, tag: str) -> str:
        return f"https://github.com/hivecommons/hotshot/archive/refs/tags/{tag}.tar.gz"


class QuorumCompanionCheckUpstreamTests(CheckUpstreamBase):
    """The cask pins a `version` stanza (its url interpolates it), not a tagged url."""

    workflow = "quorum-companion.yml"
    formula = "quorum-companion"

    def setUp(self):
        super().setUp()
        self.title = "quorum-companion cask behind upstream"

    def url(self, tag: str) -> str:
        return f"https://github.com/hivecommons/quorum-companion/releases/download/{tag}/QuorumCompanion-{tag[1:]}-macos-arm64.zip"

    def write_formula(self, url_line: str) -> None:
        match = re.search(r"/download/v([0-9.]+)/", url_line)
        stanza = f'  version "{match.group(1)}"\n' if match else url_line
        path = self.checkout / "Casks" / "quorum-companion.rb"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'cask "quorum-companion" do\n{stanza}end\n')


del TrackingIssueStepBase, TrackingIssueContract, NotifyFailureBase, UpstreamNotifyFailureBase, CheckUpstreamBase, FreshnessBase, WeeklyFreshnessBase


if __name__ == "__main__":
    unittest.main()
