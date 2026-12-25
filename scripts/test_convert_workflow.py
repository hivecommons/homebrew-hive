"""Tests for the inline shell logic in .github/workflows/convert.yml.

The workflow cannot run locally, so these tests pull the exact jq filters out
of the workflow text, substitute the environment the shell would, and run them
through the real `jq` against fixture `gh pr list` output. They guard the
stale-PR sweep that once matched the candidate channel's long-lived branch
because `generated/contribute-candidate` starts with `generated/contribute-`.
"""

from __future__ import annotations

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


def step_script(name: str) -> str:
    """Return the dedented `run: |` shell of the named step in convert.yml."""
    text = CONVERT_YML.read_text()
    match = re.search(rf"- name: {re.escape(name)}\n(.*?)        run: \|\n(.*?)(?=\n      - name: |\n  \w)", text, re.S)
    if not match:
        raise AssertionError(f"step {name!r} with a `run: |` block not found in convert.yml")
    return textwrap.dedent(match.group(2))


GH_STUB = """#!/bin/sh
# Stub gh: `release view` succeeds iff $RELEASE_EXISTS=1; `pr list` applies
# its --jq filter with the real jq to the JSON in $PRS_JSON.
case "$1 $2" in
  "release view") [ "$RELEASE_EXISTS" = 1 ] && exit 0; echo "release not found" >&2; exit 1 ;;
  "pr list")
    while [ $# -gt 0 ]; do
      [ "$1" = --jq ] && { printf '%s' "$PRS_JSON" | jq -r "$2"; exit; }
      shift
    done
    printf '%s' "$PRS_JSON" ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def run_exists_step(release_exists: bool, prs: list[dict], force: str = "false",
                    tag: str = "contribute-0123456789ab", formula: str = "contribute") -> dict[str, str]:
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
                 "TAG": tag, "FORMULA": formula, "FORCE": force,
                 "RELEASE_EXISTS": "1" if release_exists else "0", "PRS_JSON": json.dumps(prs)},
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

    def test_no_release_builds(self):
        self.assertEqual(run_exists_step(False, []), {"exists": "false"})

    def test_force_builds_without_resume(self):
        self.assertEqual(run_exists_step(True, [self.pr(self.TAG)], force="true"), {"exists": "false"})

    def test_release_carried_by_a_pr_is_skipped(self):
        self.assertEqual(run_exists_step(True, [self.pr("contribute-ffffffffffff"), self.pr(self.TAG)]),
                         {"exists": "true"})

    def test_stranded_release_resumes(self):
        self.assertEqual(run_exists_step(True, []), {"exists": "false", "resume": "true"})
        self.assertEqual(run_exists_step(True, [self.pr("contribute-ffffffffffff")]),
                         {"exists": "false", "resume": "true"})

    def test_tag_match_is_exact_suffix(self):
        # contribute-0123456789ab must not be satisfied by a PR for a longer tag.
        self.assertEqual(run_exists_step(True, [self.pr(self.TAG + "cd")])["exists"], "false")

    def test_checks_the_channel_branch_with_all_states(self):
        script = step_script("Check for existing release")
        self.assertIn('--head "generated/${FORMULA}" --state all', script)

    def test_publish_clobbers_only_on_force_or_resume(self):
        script = step_script("Publish release assets")
        self.assertIn('if [ "$FORCE" != "true" ] && [ "$RESUME" != "true" ]; then', script)
        text = CONVERT_YML.read_text()
        self.assertIn("RESUME: ${{ needs.resolve.outputs.resume }}", text)
        self.assertIn("resume: ${{ steps.exists.outputs.resume }}", text)


def run_publish_step(event: str, pinned_tag: str, tag: str = "contribute-0123456789ab",
                     carried: int = 0) -> tuple[list[str], str]:
    """Run 'Publish release assets' for an existing release with gh stubbed.

    Return the `gh release` subcommands it ran and the amd64 checksum left in
    dist/, which is what 'Generate formula' reads next.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(
            "#!/usr/bin/env bash\n"
            'echo "$2" >> "$GH_LOG"\n'
            'if [ "$2" = download ]; then echo published > dist/hive-contributor-amd64.sif.sha256; fi\n'
            'if [ "$1 $2" = "pr list" ]; then echo "$CARRIED"; fi\n'
        )
        gh.chmod(0o755)
        (root / "dist").mkdir()
        (root / "dist" / "hive-contributor-amd64.sif").write_text("sif")
        (root / "dist" / "hive-contributor-amd64.sif.sha256").write_text("rebuilt\n")
        (root / "Formula").mkdir()
        (root / "Formula" / "contribute.rb").write_text(
            f'url "https://github.com/o/r/releases/download/{pinned_tag}/hive-contributor-amd64.sif"\n'
        )
        subprocess.run(
            ["bash", "-c", step_script("Publish release assets")],
            cwd=tmp,
            env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                 "GH_LOG": str(root / "log"), "GITHUB_OUTPUT": str(root / "out"),
                 "GITHUB_REPOSITORY": "o/r", "GITHUB_EVENT_NAME": event, "TAG": tag,
                 "FORMULA": "contribute", "CHANNEL": "stable", "DIGEST": "sha256:x",
                 "IMAGE_REF": "image@sha256:x", "FORCE": "true", "RESUME": "",
                 "CARRIED": str(carried)},
            capture_output=True,
            text=True,
            check=True,
        )
        return ((root / "log").read_text().split(),
                (root / "dist" / "hive-contributor-amd64.sif.sha256").read_text().strip())


class PublishServedReleaseTests(unittest.TestCase):
    """A push run must not replace assets whose checksums main's formula pins."""

    TAG = "contribute-0123456789ab"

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
        calls, sha = run_publish_step("push", "contribute-ffffffffffff", carried=1)
        self.assertNotIn("upload", calls)
        self.assertEqual(sha, "published")

    def test_carried_check_matches_the_resolve_filter(self):
        publish = step_script("Publish release assets")
        resolve = step_script("Check for existing release")
        flt = "--json title --jq '[.[] | select(.title | endswith(\" \" + env.TAG))] | length'"
        self.assertIn(flt, publish)
        self.assertIn(flt, resolve)
        self.assertIn('--head "generated/${FORMULA}" --state all', publish)

    def test_manual_force_still_replaces_served_assets(self):
        calls, sha = run_publish_step("workflow_dispatch", self.TAG)
        self.assertIn("upload", calls)
        self.assertEqual(sha, "rebuilt")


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


if __name__ == "__main__":
    unittest.main()
