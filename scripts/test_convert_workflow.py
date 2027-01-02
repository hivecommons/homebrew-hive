"""Tests for the inline shell logic in .github/workflows/convert.yml.

The workflow cannot run locally, so these tests pull the exact jq filters and
shell functions out of the workflow text, substitute the environment the shell
would, and run them through the real `jq` against fixture `gh api` output.
They guard the stale-PR sweep that once matched the candidate channel's
long-lived branch because `generated/contribute-candidate` starts with
`generated/contribute-`, the carriage search that decides whether an
existing release was ever carried (#392, #570), and the wrapper-change
section a regeneration must add to its release notes and PR body so a
re-shipped wrapper under an unchanged tag leaves a public record (#590).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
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
CONVERT_YML = REPO_ROOT / ".github" / "workflows" / "convert.yml"
GENERATOR = REPO_ROOT / "scripts" / "generate-formula.py"

CHANNEL_BRANCHES = ("generated/contribute", "generated/contribute-candidate")


def stale_sweep_filter() -> str:
    """Return the --jq filter of the stale-PR sweep, still holding ${FORMULA}."""
    text = CONVERT_YML.read_text()
    match = re.search(
        r'gh pr list --state open --json number,headRefName \\\n\s*--jq "(.*?)" \|\n',
        text,
    )
    if not match:
        raise AssertionError("stale-PR sweep `gh pr list --jq` not found in convert.yml")
    # The filter sits inside a double-quoted shell string: undo the escaping
    # the shell removes before jq sees it.
    return match.group(1).replace('\\"', '"')


def render_filter(formula: str) -> str:
    rendered = stale_sweep_filter().replace("${FORMULA}", formula)
    if "${" in rendered:
        raise AssertionError(f"unexpanded shell variable left in jq filter: {rendered}")
    return rendered


def run_jq(jq_filter: str, prs: list[dict]) -> list[int]:
    proc = subprocess.run(
        ["jq", "-r", jq_filter],
        input=json.dumps(prs),
        capture_output=True,
        text=True,
        check=True,
    )
    return [int(line) for line in proc.stdout.split()]


def pr_list(*heads: str) -> list[dict]:
    return [{"number": i + 1, "headRefName": head} for i, head in enumerate(heads)]


@unittest.skipUnless(shutil.which("jq"), "jq not installed")
class StaleSweepFilterTests(unittest.TestCase):
    def test_matches_only_legacy_per_tag_branches(self):
        prs = pr_list(
            "generated/contribute-8d0610f72958",
            "generated/contribute-0123456789ab",
            "generated/contribute",
            "generated/contribute-candidate",
            "generated/contribute-candidate-8d0610f72958",
            "generated/contribute-8d0610f7295",      # 11 hex
            "generated/contribute-8d0610f729580",    # 13 hex
            "generated/contribute-8D0610F72958",     # upper case
            "generated/contribute-8d0610f72958-wip",
            "feature/contribute-8d0610f72958",
            "generated/crux-8d0610f72958",
        )
        self.assertEqual(run_jq(render_filter("contribute"), prs), [1, 2])

    def test_stable_sweep_never_closes_a_channel_branch(self):
        prs = pr_list(*CHANNEL_BRANCHES)
        self.assertEqual(run_jq(render_filter("contribute"), prs), [])

    def test_candidate_sweep_leaves_stable_per_tag_branches_alone(self):
        prs = pr_list(
            "generated/contribute-8d0610f72958",
            "generated/contribute-candidate-8d0610f72958",
            "generated/contribute-candidate",
            "generated/contribute",
        )
        self.assertEqual(run_jq(render_filter("contribute-candidate"), prs), [2])

    def test_no_open_prs_yields_nothing(self):
        self.assertEqual(run_jq(render_filter("contribute"), []), [])

    def test_filter_is_anchored(self):
        jq_filter = stale_sweep_filter()
        self.assertIn('test("^generated/${FORMULA}-', jq_filter)
        self.assertIn('$")', jq_filter)
        self.assertNotIn("startswith", jq_filter)


def prune_step() -> str:
    """Return the YAML text of the 'Prune old generated releases' step."""
    text = CONVERT_YML.read_text()
    match = re.search(r"- name: Prune old generated releases\n(.*?)\n      - name: ", text, re.S)
    if not match:
        raise AssertionError("'Prune old generated releases' step not found in convert.yml")
    return match.group(1)


def prune_step_script() -> str:
    match = re.search(r"\n        run: \|\n(.*)\Z", prune_step(), re.S)
    if not match:
        raise AssertionError("prune step has no `run: |` block")
    return textwrap.dedent(match.group(1))


def run_prune_step(**env: str) -> list[str]:
    """Run the step's shell with ./scripts/prune-releases.py stubbed; return the argv it received."""
    with tempfile.TemporaryDirectory() as tmp:
        scripts = Path(tmp) / "scripts"
        scripts.mkdir()
        stub = scripts / "prune-releases.py"
        stub.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        stub.chmod(0o755)
        proc = subprocess.run(
            ["bash", "-c", prune_step_script()],
            cwd=tmp,
            env={**os.environ, "GITHUB_REPOSITORY": "o/r", "KEEP": "30", "MIN_AGE_DAYS": "14",
                 "TAG": "contribute-0123456789ab", "PRUNE": "", **env},
            capture_output=True,
            text=True,
            check=True,
        )
    return proc.stdout.splitlines()


class PruneStepTests(unittest.TestCase):
    """The prune step is the only place the workflow can delete releases."""

    def test_step_never_blocks_publication(self):
        self.assertIn("continue-on-error: true", prune_step())

    def test_delete_requires_variable_to_be_exactly_true(self):
        for value in ("", "false", "True", "TRUE", "yes", "1", " true"):
            with self.subTest(PRUNE=repr(value)):
                self.assertNotIn("--delete", run_prune_step(PRUNE=value))
        self.assertIn("--delete", run_prune_step(PRUNE="true"))

    def test_current_tag_is_always_protected(self):
        for value in ("", "true"):
            args = run_prune_step(PRUNE=value, TAG="contribute-feedfacecafe")
            self.assertIn("--protect-tag", args)
            self.assertEqual(args[args.index("--protect-tag") + 1], "contribute-feedfacecafe")

    def test_repo_and_retention_knobs_are_forwarded(self):
        args = run_prune_step(KEEP="5", MIN_AGE_DAYS="3")
        self.assertEqual(args[:6], ["--repo", "o/r", "--keep", "5", "--min-age-days", "3"])

    def test_retention_variables_default_when_unset(self):
        step = prune_step()
        self.assertIn("KEEP: ${{ vars.CONTRIBUTE_RELEASE_KEEP || '30' }}", step)
        self.assertIn("MIN_AGE_DAYS: ${{ vars.CONTRIBUTE_RELEASE_MIN_AGE_DAYS || '14' }}", step)
        self.assertIn("PRUNE: ${{ vars.CONTRIBUTE_RELEASE_PRUNE }}", step)

    def test_the_outcome_is_tracked_in_an_issue(self):
        """The step is continue-on-error and its job stays green, so without
        --track-issue the dry-run backlog and prune failures reach no one (#565)."""
        for value in ("", "true"):
            with self.subTest(PRUNE=repr(value)):
                self.assertIn("--track-issue", run_prune_step(PRUNE=value))

    def test_the_publish_job_can_write_issues(self):
        """prune-releases.py opens the retention tracking issue with the job's token."""
        text = CONVERT_YML.read_text()
        job = re.search(r"(?ms)^  publish:\n(.*?)(?=^  \S|\Z)", text).group(1)
        self.assertIn("issues: write", job)


def step_script(name: str) -> str:
    """Return the dedented `run: |` shell of the named step in convert.yml."""
    text = CONVERT_YML.read_text()
    match = re.search(rf"- name: {re.escape(name)}\n(.*?)        run: \|\n(.*?)(?=\n      - name: |\n  \w)", text, re.S)
    if not match:
        raise AssertionError(f"step {name!r} with a `run: |` block not found in convert.yml")
    return textwrap.dedent(match.group(2))


GH_STUB = """#!/bin/sh
# Stub gh: `release view` succeeds iff $RELEASE_EXISTS=1; the carriage queries
# return one page holding the PRs in $CHANNEL_PRS or $LEGACY_PRS depending on
# the head in the URL (the step's own jq flattens and filters the pages); the
# formula lookups print $MAIN_FORMULA / $BRANCH_FORMULA for their ref, failing
# with a 404 when the variable is empty. $CARRIAGE_FAIL=1 makes the carriage
# queries fail hard, like a real API error.
case "$1" in
  release)
    [ "$2" = view ] || { echo "unexpected gh release call: $*" >&2; exit 2; }
    [ "$RELEASE_EXISTS" = 1 ] && exit 0
    echo "release not found" >&2
    exit 1 ;;
  api)
    [ -z "${CARRIAGE_FAIL:-}" ] || { echo "gh: server error (HTTP 500)" >&2; exit 1; }
    case "$*" in
      *"/pulls?head=$OWNER:generated/$FORMULA-"*)
        printf '[%s]' "$LEGACY_PRS" ;;
      *"/pulls?head=$OWNER:generated/$FORMULA"*"&state=all"*)
        printf '[%s]' "$CHANNEL_PRS" ;;
      *"contents/Formula/$FORMULA.rb?ref=main"*)
        [ -n "${MAIN_FORMULA:-}" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
        printf '%s' "$MAIN_FORMULA" ;;
      *"contents/Formula/$FORMULA.rb?ref=generated/"*)
        [ -n "${BRANCH_FORMULA:-}" ] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
        printf '%s' "$BRANCH_FORMULA" ;;
      *)
        echo "unexpected gh api call: $*" >&2
        exit 2 ;;
    esac ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def run_exists_step(release_exists: bool, channel_prs: list[dict] | None = None,
                    legacy_prs: list[dict] | None = None, main_formula: str = "",
                    branch_formula: str = "", force: str = "false",
                    tag: str = "contribute-0123456789ab", formula: str = "contribute",
                    carriage_fail: bool = False) -> dict[str, str]:
    """Run 'Check for existing release' with gh stubbed; return its GITHUB_OUTPUT."""
    with tempfile.TemporaryDirectory() as tmp:
        bindir = Path(tmp) / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        out = Path(tmp) / "output"
        out.touch()
        subprocess.run(
            ["bash", "-c", step_script("Check for existing release")],
            cwd=tmp,
            env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out),
                 "GH_REPO": "o/r", "OWNER": "o", "TAG": tag, "FORMULA": formula, "FORCE": force,
                 "RELEASE_EXISTS": "1" if release_exists else "0",
                 "CHANNEL_PRS": json.dumps(channel_prs or []),
                 "LEGACY_PRS": json.dumps(legacy_prs or []),
                 "MAIN_FORMULA": main_formula, "BRANCH_FORMULA": branch_formula,
                 "CARRIAGE_FAIL": "1" if carriage_fail else ""},
            capture_output=True,
            text=True,
            check=True,
        )
        return dict(line.split("=", 1) for line in out.read_text().splitlines())


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class ExistingReleaseStepTests(unittest.TestCase):
    """A published release without a generated PR must not strand its digest (#392)."""

    TAG = "contribute-0123456789ab"

    def pr(self, tag: str) -> dict:
        return {"title": f"✨ tap: generated contribute formula {tag}"}

    def formula(self, tag: str) -> str:
        return f'url "https://github.com/o/r/releases/download/{tag}/hive-contributor-amd64.sif"\n'

    def test_no_release_builds(self):
        self.assertEqual(run_exists_step(False), {"exists": "false"})

    def test_force_builds_without_resume(self):
        self.assertEqual(run_exists_step(True, channel_prs=[self.pr(self.TAG)], force="true"),
                         {"exists": "false"})

    def test_release_carried_by_a_pr_is_skipped(self):
        self.assertEqual(
            run_exists_step(True, channel_prs=[self.pr("contribute-ffffffffffff"), self.pr(self.TAG)]),
            {"exists": "true"})

    def test_release_carried_by_a_legacy_head_pr_is_skipped(self):
        # #570: digests published before the long-lived-branch model were
        # carried from generated/contribute-<digest12> heads, which the old
        # --head generated/contribute filter could never match.
        self.assertEqual(run_exists_step(True, legacy_prs=[self.pr(self.TAG)]), {"exists": "true"})

    def test_release_pinned_by_the_formula_on_main_is_skipped(self):
        # #570: the state rollback.md Option A leaves the tap in — formula on
        # main reverted to the old digest, upstream re-pointed at it.
        self.assertEqual(run_exists_step(True, main_formula=self.formula(self.TAG)), {"exists": "true"})

    def test_release_pinned_by_the_channel_branch_formula_is_skipped(self):
        self.assertEqual(run_exists_step(True, branch_formula=self.formula(self.TAG)), {"exists": "true"})

    def test_stranded_release_resumes(self):
        self.assertEqual(run_exists_step(True), {"exists": "false", "resume": "true"})
        self.assertEqual(
            run_exists_step(True, channel_prs=[self.pr("contribute-ffffffffffff")],
                            main_formula=self.formula("contribute-ffffffffffff")),
            {"exists": "false", "resume": "true"})

    def test_tag_match_is_exact_suffix(self):
        # contribute-0123456789ab must not be satisfied by a PR for a longer tag.
        self.assertEqual(run_exists_step(True, channel_prs=[self.pr(self.TAG + "cd")])["exists"],
                         "false")

    def test_carriage_api_failure_fails_the_step(self):
        # A failed carriage lookup must fail the run, never look like
        # "not carried" and resume publication over a pinned release.
        with self.assertRaises(subprocess.CalledProcessError):
            run_exists_step(True, carriage_fail=True)

    def test_carriage_search_is_complete_not_a_newest_prs_window(self):
        script = step_script("Check for existing release")
        self.assertIn('carried "generated/${FORMULA}"', script)
        self.assertIn('carried "generated/${TAG}"', script)
        self.assertIn("--paginate --slurp", script)
        self.assertIn("&state=all&per_page=100", script)
        self.assertNotIn("--limit", script)

    def test_publish_clobbers_only_on_force_or_resume(self):
        script = step_script("Publish release assets")
        self.assertIn('if [ "$FORCE" != "true" ] && [ "$RESUME" != "true" ]; then', script)
        text = CONVERT_YML.read_text()
        self.assertIn("RESUME: ${{ needs.resolve.outputs.resume }}", text)
        self.assertIn("resume: ${{ steps.exists.outputs.resume }}", text)


def run_publish_step(event: str, pinned_tag: str, tag: str = "contribute-0123456789ab",
                     channel_prs: list[dict] | None = None, legacy_prs: list[dict] | None = None,
                     force: str = "true", resume: str = "") -> tuple[list[str], str]:
    """Run 'Publish release assets' for an existing release with gh stubbed.

    The step runs inside a real git repo holding the pinned formula commit,
    because it reads the formula's history to list wrapper changes (#590).
    Return the `gh release` subcommands it ran and the amd64 checksum left in
    dist/, which is what 'Generate formula' reads next.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(
            "#!/usr/bin/env bash\n"
            'printf "%s\\n" "$*" >> "$GH_LOG"\n'
            'if [ "$2" = download ]; then echo published > dist/hive-contributor-amd64.sif.sha256; fi\n'
            'if [ "$1" = api ]; then\n'
            '  if [[ "$*" == *":generated/$FORMULA-"* ]]; then printf "[%s]" "$LEGACY_PRS"\n'
            '  else printf "[%s]" "$CHANNEL_PRS"; fi\n'
            'fi\n'
        )
        gh.chmod(0o755)
        (root / "dist").mkdir()
        (root / "dist" / "hive-contributor-amd64.sif").write_text("sif")
        (root / "dist" / "hive-contributor-amd64.sif.sha256").write_text("rebuilt\n")
        (root / "Formula").mkdir()
        (root / "Formula" / "contribute.rb").write_text(
            f'url "https://github.com/o/r/releases/download/{pinned_tag}/hive-contributor-amd64.sif"\n'
        )
        git("init", "-q", cwd=root)
        git("add", "Formula", cwd=root)
        git("-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "-qm", "formula", cwd=root)
        subprocess.run(
            ["bash", "-c", step_script("Publish release assets")],
            cwd=tmp,
            env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                 "GH_LOG": str(root / "log"), "GITHUB_OUTPUT": str(root / "out"),
                 "GITHUB_REPOSITORY": "o/r", "GITHUB_EVENT_NAME": event, "TAG": tag,
                 "GH_REPO": "o/r", "FORMULA": "contribute", "CHANNEL": "stable", "DIGEST": "sha256:x",
                 "IMAGE_REF": "image@sha256:x", "FORCE": force, "RESUME": resume,
                 "VERSION": "0123456789ab",
                 "CHANNEL_PRS": json.dumps(channel_prs or []),
                 "LEGACY_PRS": json.dumps(legacy_prs or [])},
            capture_output=True,
            text=True,
            check=True,
        )
        return ((root / "log").read_text().split(),
                (root / "dist" / "hive-contributor-amd64.sif.sha256").read_text().strip())


def git(*args: str, cwd: Path) -> None:
    """Run git quietly in cwd; test fixtures never need its output."""
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "jq and git are required")
class PublishServedReleaseTests(unittest.TestCase):
    """Assets whose checksums a formula or generated PR pins are never replaced."""

    TAG = "contribute-0123456789ab"

    def pr(self, tag: str) -> dict:
        return {"title": f"✨ tap: generated contribute formula {tag}"}

    def test_push_keeps_served_assets_and_uses_their_checksums(self):
        calls, sha = run_publish_step("push", self.TAG)
        self.assertNotIn("upload", calls)
        self.assertEqual(sha, "published")

    def test_push_replaces_assets_nothing_pins(self):
        calls, sha = run_publish_step("push", "contribute-ffffffffffff")
        self.assertIn("upload", calls)
        self.assertEqual(sha, "rebuilt")

    def test_push_keeps_assets_a_generated_pr_carried(self):
        # #510: the run checked out main before the generated PR pinning this
        # tag merged, so only the PR shows the assets are already served.
        calls, sha = run_publish_step("push", "contribute-ffffffffffff",
                                      channel_prs=[self.pr("contribute-0123456789ab")])
        self.assertNotIn("upload", calls)
        self.assertEqual(sha, "published")

    def test_push_keeps_assets_a_legacy_head_pr_carried(self):
        # #570: PRs from the legacy per-tag heads count as carriage too.
        calls, sha = run_publish_step("push", "contribute-ffffffffffff",
                                      legacy_prs=[self.pr("contribute-0123456789ab")])
        self.assertNotIn("upload", calls)
        self.assertEqual(sha, "published")

    def test_resume_run_keeps_assets_the_checkout_formula_pins(self):
        # #570: the served guard used to be computed on push runs only, so a
        # scheduled resume republished — and clobbered — assets a formula on
        # main already pinned.
        calls, sha = run_publish_step("workflow_dispatch", self.TAG, force="false", resume="true")
        self.assertNotIn("upload", calls)
        self.assertEqual(sha, "published")

    def test_resume_run_replaces_assets_nothing_pins(self):
        # #392: a genuinely stranded release still gets its assets rebuilt.
        calls, sha = run_publish_step("schedule", "contribute-ffffffffffff",
                                      force="false", resume="true")
        self.assertIn("upload", calls)
        self.assertEqual(sha, "rebuilt")

    def test_served_guard_is_not_push_only(self):
        script = step_script("Publish release assets")
        self.assertIn('if [ "$FORCE" != "true" ] || [ "$GITHUB_EVENT_NAME" = push ]; then', script)

    def test_manual_force_still_replaces_served_assets(self):
        calls, sha = run_publish_step("workflow_dispatch", self.TAG)
        self.assertIn("upload", calls)
        self.assertEqual(sha, "rebuilt")

    def test_carriage_helper_matches_the_resolve_one(self):
        # The two copies of carried() must stay identical: resolve decides
        # "carried" with it and publish decides "served" with it, so a drift
        # between them would make publish clobber what resolve skipped for.
        def carried_body(step: str) -> str:
            match = re.search(r"carried\(\) \{\n(.*?)\n\}", step_script(step), re.S)
            self.assertIsNotNone(match, f"carried() not found in the {step} step")
            return match.group(1)

        self.assertEqual(carried_body("Publish release assets"),
                         carried_body("Check for existing release"))


# Serves the fixture history's commit shas to the carried() search (always
# empty: nothing carried the tag) and honours $RELEASE_EXISTS for the
# release-exists branch, logging every call's full argv for note assertions.
NOTES_GH_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
case "$1 $2" in
  "release view")
    [ "${RELEASE_EXISTS:-0}" = 1 ] && exit 0
    echo "release not found" >&2; exit 1 ;;
  "release download")
    echo published > dist/hive-contributor-amd64.sif.sha256 ;;
  "release upload"|"release edit"|"release create") ;;
  "api --paginate") printf '[]' ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def parse_github_output(text: str) -> dict[str, str]:
    """Parse a $GITHUB_OUTPUT file, including heredoc (<<EOF) multi-line values."""
    outputs: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if "<<" in lines[i]:
            key, delimiter = lines[i].split("<<", 1)
            value: list[str] = []
            i += 1
            while i < len(lines) and lines[i] != delimiter:
                value.append(lines[i])
                i += 1
            outputs[key] = "\n".join(value)
        elif "=" in lines[i]:
            key, value = lines[i].split("=", 1)
            outputs[key] = value
        i += 1
    return outputs


def run_publish_for_notes(history: list[tuple[str, dict[str, str]]],
                          release_exists: bool = True) -> tuple[str, dict[str, str], list[str]]:
    """Run 'Publish release assets' over a fixture main history with gh stubbed.

    history entries are (message, {path: content}) committed in order, so the
    repo's HEAD plays the pushed main tip the workflow checks out. Return the
    stubbed gh call log (full argv, one call per line), the step's
    GITHUB_OUTPUT, and the commit shas in history order.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        git("init", "-q", cwd=root)
        shas: list[str] = []
        for message, files in history:
            for path, content in files.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            git("add", "-A", cwd=root)
            git("-c", "user.name=t", "-c", "user.email=t@example.com",
                "commit", "-qm", message, cwd=root)
            shas.append(subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                                       capture_output=True, text=True).stdout.strip())
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(NOTES_GH_STUB)
        gh.chmod(0o755)
        (root / "dist").mkdir()
        (root / "dist" / "hive-contributor-amd64.sif").write_text("sif")
        (root / "dist" / "hive-contributor-amd64.sif.sha256").write_text("rebuilt\n")
        out = root / "output"
        out.write_text("")
        proc = subprocess.run(
            ["bash", "-c", step_script("Publish release assets")],
            cwd=root,
            env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                 "GH_LOG": str(root / "log"), "GITHUB_OUTPUT": str(out),
                 "GITHUB_REPOSITORY": "o/r", "GH_REPO": "o/r", "GITHUB_EVENT_NAME": "push",
                 "TAG": "contribute-0123456789ab", "CHANNEL": "stable", "DIGEST": "sha256:x",
                 "IMAGE_REF": "image@sha256:x", "FORCE": "true", "RESUME": "",
                 "FORMULA": "contribute", "VERSION": "0123456789ab",
                 "RELEASE_EXISTS": "1" if release_exists else "0"},
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        log = (root / "log").read_text() if (root / "log").exists() else ""
        return log, parse_github_output(out.read_text()), shas


@unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "jq and git are required")
class WrapperNotesTests(unittest.TestCase):
    """A regeneration under an unchanged tag must say which wrapper changes it
    ships and which WRAPPER_VERSION carries them (#590): the release body and
    the generated PR used to stay digest-only boilerplate no matter how many
    wrapper changes the formula re-shipped under the same tag."""

    FORMULA_COMMIT = ("tap: generate stable contribute formula",
                      {"Formula/contribute.rb":
                       'url "https://github.com/o/r/releases/download/contribute-ffffffffffff/'
                       'hive-contributor-amd64.sif"\n'})

    def run_for_notes(self, history: list[tuple[str, dict[str, str]]],
                      release_exists: bool = True) -> tuple[str, dict[str, str], list[str]]:
        return run_publish_for_notes(history, release_exists)

    def test_notes_list_wrapper_commits_since_the_last_formula_commit(self):
        log, outputs, shas = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            self.FORMULA_COMMIT,
            ("wrapper: give the interactive tmux timeout a way out (#572)",
             {"scripts/contribute-wrapper.sh.in": "TMUX_WAIT_SECONDS=60\n"}),
            ("docs: unrelated change", {"docs.md": "x\n"}),
        ])
        self.assertIn("Wrapper changes shipped by this regeneration (WRAPPER_VERSION ", log)
        self.assertIn(
            "- [wrapper: give the interactive tmux timeout a way out (#572)]"
            f"(https://github.com/o/r/commit/{shas[2]})", log)
        # A commit that touched none of the push-trigger paths is not listed.
        self.assertNotIn("docs: unrelated change", log)
        self.assertEqual(
            outputs["wrapper_commits"],
            f"- [wrapper: give the interactive tmux timeout a way out (#572)]"
            f"(https://github.com/o/r/commit/{shas[2]})")

    def test_generator_and_workflow_commits_count_as_wrapper_changes(self):
        log, _, shas = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            self.FORMULA_COMMIT,
            ("ci: regenerate notes format", {".github/workflows/convert.yml": "name: x\n"}),
            ("gen: new resource block", {"scripts/generate-formula.py": "pass\n"}),
        ])
        for index, title in ((2, "ci: regenerate notes format"), (3, "gen: new resource block")):
            self.assertIn(f"- [{title}](https://github.com/o/r/commit/{shas[index]})", log)

    def test_wrapper_commits_already_in_the_last_formula_are_not_relisted(self):
        # The cut is the last formula commit on main: a change an earlier
        # generated formula already shipped must not be listed again.
        log, outputs, _ = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            ("wrapper: give the interactive tmux timeout a way out (#572)",
             {"scripts/contribute-wrapper.sh.in": "TMUX_WAIT_SECONDS=60\n"}),
            self.FORMULA_COMMIT,
        ])
        self.assertNotIn("Wrapper changes", log)
        self.assertNotIn("(#572)", log)
        self.assertEqual(outputs["wrapper_commits"], "")

    def test_no_wrapper_commits_keeps_the_digest_boilerplate(self):
        log, _, _ = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            self.FORMULA_COMMIT,
            ("docs: unrelated change", {"docs.md": "x\n"}),
        ])
        self.assertNotIn("Wrapper changes", log)
        self.assertIn("Hive contributor stable converted to Apptainer SIF.", log)
        self.assertIn("Digest: sha256:x", log)

    def test_first_publication_without_formula_history_stays_boilerplate(self):
        # No formula commit has ever landed, so nothing was published and no
        # upgrade can be surprised by a wrapper change; with no bound to list
        # against, the notes stay digest-only.
        log, outputs, _ = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            ("wrapper: give the interactive tmux timeout a way out (#572)",
             {"scripts/contribute-wrapper.sh.in": "TMUX_WAIT_SECONDS=60\n"}),
        ], release_exists=False)
        self.assertNotIn("Wrapper changes", log)
        self.assertEqual(outputs["wrapper_commits"], "")

    def test_new_release_from_a_push_also_lists_wrapper_changes(self):
        # A push run publishing a brand-new tag still delivers wrapper
        # changes to upgrading users, so the created release lists them too.
        log, _, _ = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            self.FORMULA_COMMIT,
            ("wrapper: give the interactive tmux timeout a way out (#572)",
             {"scripts/contribute-wrapper.sh.in": "TMUX_WAIT_SECONDS=60\n"}),
        ], release_exists=False)
        self.assertIn("release create", log)
        self.assertIn("Wrapper changes shipped by this regeneration (WRAPPER_VERSION ", log)

    def test_quoted_wrapper_version_is_the_one_the_formula_gets(self):
        # The notes' WRAPPER_VERSION is composed in the publish step while
        # generate-formula.py derives the formula's own version from
        # --generated-at; both must agree or the notes quote a version
        # `hive-contribute --wrapper-version` never prints.
        _, outputs, _ = self.run_for_notes([
            ("base", {"README.md": "tap\n"}),
            self.FORMULA_COMMIT,
            ("wrapper: give the interactive tmux timeout a way out (#572)",
             {"scripts/contribute-wrapper.sh.in": "TMUX_WAIT_SECONDS=60\n"}),
        ])
        gen = load_generator()
        expected = gen.formula_version(argparse.Namespace(
            generated_at=outputs["generated_at"], version="0123456789ab"))
        self.assertEqual(outputs["wrapper_version"], expected)
        self.assertRegex(expected, r"^\d{8}\.\d{6}\.0123456789ab$")

    def test_the_formula_version_comes_from_the_notes_stamp(self):
        # 'Generate formula' must pass the stamp the notes quoted, not its
        # own `date`, or the version drifts from the one in the notes.
        self.assertIn('--generated-at "$GENERATED_AT"', step_script("Generate formula"))
        self.assertIn("GENERATED_AT: ${{ steps.release.outputs.generated_at }}",
                      CONVERT_YML.read_text())

    def test_the_publish_checkout_has_full_history(self):
        # git log needs the history the notes list commits from; the default
        # depth-1 checkout would silently find no formula commit and drop
        # the wrapper section from every publication.
        text = CONVERT_YML.read_text()
        job = re.search(r"(?ms)^  publish:\n(.*?)(?=^  \S|\Z)", text).group(1)
        checkout = re.search(r"- name: Checkout tap\n(.*?)- name: ", job, re.S).group(1)
        self.assertIn("fetch-depth: 0", checkout)


class InstallApptainerStepTests(unittest.TestCase):
    """A hung Launchpad call must fail fast so the retry loop can recover."""

    def test_add_apt_repository_attempt_is_bounded_inside_retry_loop(self):
        script = step_script("Install Apptainer")
        loop = re.search(r"for i in 1 2 3 4 5; do\n(.*?)\n\s*done", script, re.S)
        self.assertIsNotNone(loop, script)
        match = re.search(r"sudo timeout (\d+) add-apt-repository ", loop.group(1))
        self.assertIsNotNone(match, "add-apt-repository must be wrapped in `sudo timeout N` inside the retry loop")
        self.assertTrue(0 < int(match.group(1)) <= 300)


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_formula", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SifManifestContractTests(unittest.TestCase):
    """The formula's top-level `url`/`sha256` point at the `<asset>.sha256`
    file the build job writes, and `generate-formula.py` predicts that file's
    digest from the SIF digest alone. Both halves must agree byte for byte or
    every `brew install` fails checksum verification, so run the workflow's
    real shell against a fixture SIF and compare it with the generator."""

    def write_manifest_like_workflow(self, tmp: Path, arch: str, payload: bytes) -> tuple[str, str]:
        """Run the build step's manifest line and the publish step's digest
        extraction exactly as convert.yml spells them; return (manifest, digest)."""
        build = step_script("Build SIF from pinned image digest")
        manifest_lines = [line for line in build.splitlines() if "sha256sum" in line]
        self.assertEqual(len(manifest_lines), 1, build)
        (manifest_line,) = manifest_lines
        asset_line = next(line for line in build.splitlines() if line.startswith("asset="))

        (tmp / f"hive-contributor-{arch}.sif").write_bytes(payload)
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", asset_line + "\n" + manifest_line],
            cwd=tmp,
            env={**os.environ, "ARCH": arch},
            check=True,
            capture_output=True,
        )

        publish = step_script("Generate formula")
        cut_line = next(line for line in publish.splitlines() if line.startswith(f"{arch[:3]}_sha="))
        # The publish step reads from dist/, where the artifact download lands.
        (tmp / "dist").mkdir(exist_ok=True)
        manifest_name = f"hive-contributor-{arch}.sif.sha256"
        shutil.copy(tmp / manifest_name, tmp / "dist" / manifest_name)
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", cut_line + f"\nprintf '%s' \"${arch[:3]}_sha\""],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=True,
        )
        return (tmp / manifest_name).read_text(), proc.stdout

    def test_generator_predicts_the_manifest_the_workflow_uploads(self):
        gen = load_generator()
        for arch, payload in (("amd64", b"amd64 sif bytes\n"), ("arm64", b"\x00arm64\xff")):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                manifest, digest = self.write_manifest_like_workflow(Path(tmp), arch, payload)
                self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
                url = f"https://github.com/o/r/releases/download/contribute-0123456789ab/hive-contributor-{arch}.sif"
                self.assertEqual(
                    gen.sha256_file_digest(digest, url),
                    hashlib.sha256(manifest.encode("utf-8")).hexdigest(),
                    f"generate-formula.py predicts a different .sha256 file than convert.yml writes: {manifest!r}",
                )

    def test_manifest_url_names_the_uploaded_release_asset(self):
        publish = step_script("Generate formula")
        build = step_script("Build SIF from pinned image digest")
        text = CONVERT_YML.read_text()
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch):
                # --<arch>-url must end in the SIF asset name so the formula's
                # `url "<sif-url>.sha256"` is exactly the manifest uploaded below.
                self.assertIn(f'--{arch}-url "https://github.com/${{GITHUB_REPOSITORY}}/releases/download/${{TAG}}/hive-contributor-{arch}.sif"', publish)
                self.assertIn(f"hive-contributor-${{{{ matrix.arch }}}}.sif.sha256", text)
        self.assertIn('asset="hive-contributor-${ARCH}.sif"', build)
        self.assertIn("gh release upload \"$TAG\" dist/*.sif dist/*.sha256", text)


COMMIT_STEP = "Commit generated formula"
RELEASE_RUN_STEP = "Release held Tap CI run on the generated PR"

# Logs every call, one line per argv, and applies the step's own --jq filters
# with the real jq to the JSON fixtures in $GH_DIR.
COMMIT_GH_STUB = """#!/usr/bin/env bash
record="$*"
printf '%s\\n' "${record//$'\\n'/ }" >> "$GH_DIR/calls.log"
filter=""
args=("$@")
for i in "${!args[@]}"; do [ "${args[$i]}" = --jq ] && filter="${args[$((i + 1))]}"; done
case "$1 $2" in
  "pr list")
    if [[ " $* " == *" --head "* ]]; then fixture=head.json; else fixture=open.json; fi
    jq -r "$filter" "$GH_DIR/$fixture" ;;
  "pr create") echo "https://github.com/o/r/pull/77" ;;
  "pr edit"|"pr close") ;;
  "pr view") [ -n "$MERGEABLE" ] || exit 1; echo "$MERGEABLE" ;;
  "api --paginate")
    echo x >> "$GH_DIR/polls"
    fixture="runs.json"
    [ "$(wc -l < "$GH_DIR/polls")" -ge "$RUNS_AFTER" ] || fixture=none.json
    jq -r "$filter" "$GH_DIR/$fixture" ;;
  "api -X") echo "{}" ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def stub_bin(root: Path) -> dict[str, str]:
    """Put the gh stub and a no-op sleep first on PATH; return the env for them."""
    bindir = root / "bin"
    bindir.mkdir()
    for name, body in (("gh", COMMIT_GH_STUB), ("sleep", "#!/bin/sh\n")):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    # An inherited GIT_AUTHOR_*/GIT_COMMITTER_* would override the step's own identity.
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**inherited, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "GH_DIR": str(root),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def logged_calls(root: Path) -> list[str]:
    log = root / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


@unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "jq and git are required")
class CommitFormulaStepTests(unittest.TestCase):
    """One long-lived branch and PR per channel, replaced on every run."""

    BRANCH = "generated/contribute"

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="commit-formula-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.env = stub_bin(self.root)
        self.work = self.root / "work"
        self.git("init", "-q", "--bare", "origin.git", cwd=self.root)
        self.git("clone", "-q", "origin.git", "work", cwd=self.root)
        (self.work / "Formula").mkdir()
        self.formula = self.work / "Formula" / "contribute.rb"
        self.formula.write_text("old\n")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base")
        self.git("push", "-q", "origin", "HEAD:main")
        self.fixture("head.json", [])
        self.fixture("open.json", [])

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.work, env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()

    def fixture(self, name: str, payload) -> None:
        (self.root / name).write_text(json.dumps(payload))

    def run_step(self, **extra_env: str) -> dict[str, str]:
        out = self.root / "output"
        out.write_text("")
        script = step_script(COMMIT_STEP).replace("${{ steps.release.outputs.url }}", "https://example/release")
        proc = subprocess.run(
            ["bash", "-c", script], cwd=self.work, capture_output=True, text=True,
            env={**self.env, "GITHUB_OUTPUT": str(out), "TAG": "contribute-0123456789ab",
                 "CHANNEL": "stable", "DIGEST": "sha256:x", "FORMULA": "contribute", **extra_env},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return dict(line.split("=", 1) for line in out.read_text().splitlines())

    def pushed(self, fmt: str) -> str:
        return self.git("log", "-1", f"--format={fmt}", self.BRANCH, cwd=self.root / "origin.git")

    def test_unchanged_formula_pushes_nothing(self):
        self.assertEqual(self.run_step(), {})
        self.assertEqual(logged_calls(self.root), [])
        self.assertEqual(self.git("branch", "--list", "generated/*", cwd=self.root / "origin.git"), "")

    def test_first_run_pushes_a_signed_off_commit_and_opens_the_pr(self):
        self.formula.write_text("new\n")
        outputs = self.run_step()
        self.assertEqual(outputs, {"pr": "77", "head_sha": self.pushed("%H")})
        self.assertIn("Signed-off-by: github-actions[bot]", self.pushed("%B"))
        self.assertIn("Image digest: sha256:x", self.pushed("%B"))
        creates = [c for c in logged_calls(self.root) if c.startswith("pr create")]
        self.assertEqual(len(creates), 1)
        self.assertIn(f"--head {self.BRANCH} --base main", creates[0])

    def test_existing_branch_is_replaced_and_its_pr_edited(self):
        self.git("push", "-q", "origin", f"HEAD:{self.BRANCH}")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com",
                 "commit", "-q", "--allow-empty", "-m", "diverged")
        self.git("push", "-qf", "origin", f"HEAD:{self.BRANCH}")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.formula.write_text("new\n")
        self.fixture("head.json", [{"number": 12}])
        outputs = self.run_step()
        self.assertEqual(outputs["pr"], "12")
        self.assertEqual(outputs["head_sha"], self.pushed("%H"))
        calls = logged_calls(self.root)
        self.assertTrue(any(c.startswith("pr edit 12 ") for c in calls), calls)
        self.assertFalse(any(c.startswith("pr create") for c in calls), calls)

    def advance_main(self) -> str:
        """Land a workflow change on origin's main behind the checkout's back."""
        other = self.root / "other"
        self.git("clone", "-q", "-b", "main", "origin.git", "other", cwd=self.root)
        (other / ".github" / "workflows").mkdir(parents=True)
        (other / ".github" / "workflows" / "x.yml").write_text("changed\n")
        self.git("add", "-A", cwd=other)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "workflow", cwd=other)
        self.git("push", "-q", "origin", "HEAD:main", cwd=other)
        return self.git("rev-parse", "HEAD", cwd=other)

    def reject_pushes(self, count: int) -> Path:
        """Make origin refuse the first `count` pushes; return the attempt log."""
        log = self.root / "pushes"
        hook = self.root / "origin.git" / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\necho x >> "{log}"\n[ "$(wc -l < "{log}")" -gt {count} ]\n')
        hook.chmod(0o755)
        return log

    def test_branch_is_cut_from_current_main_not_the_checked_out_sha(self):
        # A branch cut from a SHA older than a workflow change on main is
        # refused without the `workflows` permission (#617).
        main = self.advance_main()
        self.formula.write_text("new\n")
        self.run_step()
        self.assertEqual(self.pushed("%P"), main)
        changed = self.git("diff", "--name-only", "main", self.BRANCH, cwd=self.root / "origin.git")
        self.assertEqual(changed, "Formula/contribute.rb")

    def test_new_untracked_formula_is_committed_on_current_main(self):
        # Formula/contribute-candidate.rb does not exist on main.
        main = self.advance_main()
        (self.work / "Formula" / "contribute-candidate.rb").write_text("new\n")
        self.run_step(FORMULA="contribute-candidate", CHANNEL="candidate")
        origin = self.root / "origin.git"
        self.assertEqual(self.git("rev-parse", "generated/contribute-candidate^", cwd=origin), main)
        self.assertEqual(
            self.git("diff", "--name-only", "main", "generated/contribute-candidate", cwd=origin),
            "Formula/contribute-candidate.rb")

    def test_rejected_push_is_retried(self):
        log = self.reject_pushes(1)
        self.formula.write_text("new\n")
        outputs = self.run_step()
        self.assertEqual(outputs, {"pr": "77", "head_sha": self.pushed("%H")})
        self.assertEqual(len(log.read_text().split()), 2)

    def test_persistently_rejected_push_fails_before_touching_prs(self):
        log = self.reject_pushes(99)
        self.formula.write_text("new\n")
        with self.assertRaisesRegex(AssertionError, "pre-receive hook declined"):
            self.run_step()
        self.assertEqual(len(log.read_text().split()), 3)
        self.assertEqual(logged_calls(self.root), [])

    def test_closes_only_legacy_per_tag_prs_of_this_channel(self):
        self.formula.write_text("new\n")
        self.fixture("open.json", [
            {"number": 5, "headRefName": "generated/contribute-8d0610f72958"},
            {"number": 6, "headRefName": "generated/contribute-candidate"},
            {"number": 77, "headRefName": "generated/contribute-0123456789ab"},
        ])
        self.run_step()
        closes = [c for c in logged_calls(self.root) if c.startswith("pr close")]
        self.assertEqual(len(closes), 1, closes)
        self.assertTrue(closes[0].startswith("pr close 5 --delete-branch"), closes[0])
        self.assertIn("Superseded by #77", closes[0])

    def test_pr_body_lists_wrapper_changes_when_the_run_ships_them(self):
        # The generated PR is the other place a triaging operator looks for
        # what a regeneration shipped under an unchanged tag (#590); its body
        # must carry the same section and WRAPPER_VERSION as the notes.
        self.formula.write_text("new\n")
        self.run_step(
            WRAPPER_VERSION="20261231.101500.0123456789ab",
            WRAPPER_COMMITS="- [wrapper: give the interactive tmux timeout a way out (#572)]"
                            "(https://github.com/o/r/commit/abc123)")
        creates = [c for c in logged_calls(self.root) if c.startswith("pr create")]
        self.assertEqual(len(creates), 1, creates)
        self.assertIn("Wrapper changes shipped by this regeneration "
                      "(WRAPPER_VERSION 20261231.101500.0123456789ab):", creates[0])
        self.assertIn("[wrapper: give the interactive tmux timeout a way out (#572)]"
                      "(https://github.com/o/r/commit/abc123)", creates[0])

    def test_pr_body_stays_digest_only_without_wrapper_changes(self):
        self.formula.write_text("new\n")
        self.run_step()
        creates = [c for c in logged_calls(self.root) if c.startswith("pr create")]
        self.assertEqual(len(creates), 1, creates)
        self.assertNotIn("Wrapper changes", creates[0])
        self.assertIn("Image digest: sha256:x", creates[0])


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class ReleaseHeldRunStepTests(unittest.TestCase):
    """Only this repository's held runs for the pushed head get approved."""

    def run_step(self, runs: list[tuple[int, str]], runs_after: int = 1,
                 mergeable: str = "MERGEABLE") -> tuple[list[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = stub_bin(root)
            (root / "runs.json").write_text(json.dumps({"workflow_runs": [
                {"id": run_id, "head_repository": {"full_name": repo}} for run_id, repo in runs]}))
            (root / "none.json").write_text(json.dumps({"workflow_runs": []}))
            proc = subprocess.run(
                ["bash", "-c", step_script(RELEASE_RUN_STEP)], cwd=tmp, capture_output=True, text=True,
                env={**env, "GITHUB_REPOSITORY": "o/r", "HEAD_SHA": "abc123", "PR": "77",
                     "RUNS_AFTER": str(runs_after), "MERGEABLE": mergeable},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return logged_calls(root), proc.stdout

    def approvals(self, calls: list[str]) -> list[str]:
        return [c.split()[3] for c in calls if c.startswith("api -X POST ")]

    def test_approves_held_runs_from_this_repository_only(self):
        calls, out = self.run_step([(1, "o/r"), (2, "fork/r"), (3, "o/r")])
        self.assertEqual(self.approvals(calls),
                         ["repos/o/r/actions/runs/1/approve", "repos/o/r/actions/runs/3/approve"])
        self.assertIn("head_sha=abc123&status=action_required", calls[0])
        self.assertNotIn("::warning::", out)

    def test_keeps_polling_until_the_held_run_appears(self):
        calls, out = self.run_step([(1, "o/r")], runs_after=3)
        self.assertEqual(sum(c.startswith("api --paginate") for c in calls), 3)
        self.assertEqual(self.approvals(calls), ["repos/o/r/actions/runs/1/approve"])
        self.assertNotIn("::warning::", out)

    def test_warns_without_failing_when_no_run_appears(self):
        for mergeable, warning in (
            ("CONFLICTING", "PR #77 conflicts with main"),
            ("MERGEABLE", "(mergeable=MERGEABLE)"),
            ("", "(mergeable=UNKNOWN)"),  # `gh pr view` itself failed
        ):
            with self.subTest(mergeable=mergeable):
                calls, out = self.run_step([(2, "fork/r")], mergeable=mergeable)
                self.assertEqual(sum(c.startswith("api --paginate") for c in calls), 12)
                self.assertEqual(self.approvals(calls), [])
                self.assertIn("::warning::", out)
                self.assertIn(warning, out)

    def test_runs_only_after_a_formula_was_pushed(self):
        self.assertIn(f"- name: {RELEASE_RUN_STEP}\n        if: steps.commit.outputs.head_sha != ''\n",
                      CONVERT_YML.read_text())


class RollbackRunbookTest(unittest.TestCase):
    """runbooks/rollback.md must match what happens during a rollback."""

    RUNBOOK = REPO_ROOT / "runbooks" / "rollback.md"

    def test_names_every_push_path_that_reconverts(self) -> None:
        match = re.search(
            r"  push:\n    branches: \[main\]\n    paths:\n((?:      - .+\n)+)",
            CONVERT_YML.read_text(),
        )
        self.assertIsNotNone(match, "push paths not found in convert.yml")
        section = self.RUNBOOK.read_text().split("## Prevent re-introduction")[1]
        section = section.split("\n## ")[0]
        for line in match.group(1).splitlines():
            self.assertIn(f"`{line.split('- ', 1)[1]}`", section)

    def test_url_check_reports_the_status_after_redirects(self) -> None:
        # A release asset answers 302 first, so `head -n 1` never shows 200.
        text = self.RUNBOOK.read_text()
        self.assertNotRegex(text, r"curl -sIL[^\n]*\| head -n ?1")
        self.assertIn("-w '%{http_code}\\n'", text)

    def test_names_the_upstream_issues_a_revert_triggers(self) -> None:
        section = self.RUNBOOK.read_text().split("## While a hand-maintained rollback is in place")[1]
        section = " ".join(section.split("\n## ")[0].split())
        for name in ("hotshot", "crux", "quorum-companion"):
            workflow = (REPO_ROOT / ".github" / "workflows" / f"{name}.yml").read_text()
            title = re.search(r'title="([^"]+ behind upstream)"', workflow).group(1)
            self.assertIn(f"`{title}`", section)


if __name__ == "__main__":
    unittest.main()
