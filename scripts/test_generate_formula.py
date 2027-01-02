#!/usr/bin/env python3
"""Unit tests for scripts/generate-formula.py.

Run from the repository root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The tests render the formula with fixed inputs, check the Ruby output, then
extract the embedded bash wrapper and exercise it against stub container
runtimes so the hand-off of environment, binds and relay arguments is checked
without Homebrew, Apptainer or Docker being installed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import pty
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
GENERATOR = SCRIPTS_DIR / "generate-formula.py"

# Minimal host tools the wrapper needs; everything else is kept off PATH so
# the tests never pick up a real container runtime.
HOST_TOOLS = ("bash", "uname", "tr", "mkdir", "env", "sort", "cat", "sh", "mktemp", "rm", "cp", "sleep")


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_formula", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = load_generator()


def make_args(**overrides) -> argparse.Namespace:
    values = dict(
        formula="contribute",
        binary="hive-contribute",
        channel="stable",
        version="8d0610f72958",
        generated_at="2026-10-22T09:45:00+00:00",
        image_ref="ghcr.io/hivecommons/hive-contributor@sha256:" + "8d" * 32,
        amd64_url="https://github.com/hivecommons/homebrew-hive/releases/download/contribute-8d0610f72958/hive-contributor-amd64.sif",
        amd64_sha256="a" * 64,
        arm64_url="https://github.com/hivecommons/homebrew-hive/releases/download/contribute-8d0610f72958/hive-contributor-arm64.sif",
        arm64_sha256="b" * 64,
        output="unused",
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def extract_wrapper(formula_text: str, libexec: str) -> str:
    """Return the bash wrapper the formula writes to bin/, as Ruby would emit it.

    The wrapper lives in a `<<~SH` heredoc. Ruby strips the common indent,
    interpolates `#{libexec}` and processes backslash escapes; this emulates
    the subset the generator relies on.
    """
    match = re.search(r'\.write <<~SH\n(.*?)\n    SH\n', formula_text, re.S)
    if not match:
        raise AssertionError("wrapper heredoc not found in rendered formula")
    body = textwrap.dedent(match.group(1))
    body = body.replace("#{libexec}", libexec)
    body = body.replace('\\"', '"').replace("\\n", "\n")
    return body


class RenderTests(unittest.TestCase):
    def test_class_name_maps_formula_names_to_ruby_classes(self):
        self.assertEqual(gen.class_name("contribute"), "Contribute")
        self.assertEqual(gen.class_name("contribute-candidate"), "ContributeCandidate")
        self.assertEqual(gen.class_name("snake_case_name"), "SnakeCaseName")

    def test_ruby_quote_escapes_backslashes_and_quotes(self):
        self.assertEqual(gen.ruby_quote('plain'), 'plain')
        self.assertEqual(gen.ruby_quote('a"b'), 'a\\"b')
        self.assertEqual(gen.ruby_quote('a\\b'), 'a\\\\b')
        self.assertEqual(gen.ruby_quote('\\"'), '\\\\\\"')

    def test_stable_render_pins_inputs(self):
        args = make_args()
        text = gen.render(args)
        self.assertIn("class Contribute < Formula", text)
        self.assertIn('desc "Hive contribute relay wrapper"\n', text)
        self.assertIn(f'url "{args.amd64_url}.sha256"\n', text)
        self.assertIn('version "20261022.094500.8d0610f72958"\n', text)
        expected_manifest_sha = gen.sha256_file_digest(args.amd64_sha256, args.amd64_url)
        self.assertIn(f'sha256 "{expected_manifest_sha}"\n', text)
        self.assertNotIn("revision", text)
        self.assertIn(
            "  on_linux do\n"
            '    depends_on "apptainer"\n\n'
            '    resource "sif" do\n'
            "      on_arm do\n"
            f'        url "{args.arm64_url}"\n'
            f'        sha256 "{args.arm64_sha256}"\n'
            "      end\n"
            "      on_intel do\n"
            f'        url "{args.amd64_url}"\n'
            f'        sha256 "{args.amd64_sha256}"\n'
            "      end\n"
            "    end\n"
            "  end\n",
            text,
        )
        self.assertIn(
            "    if OS.linux?\n"
            '      resource("sif").stage { libexec.install Dir["*.sif"].first => "hive-contributor-stable.sif" }\n'
            "    end\n",
            text,
        )
        self.assertIn('(bin/"hive-contribute").write', text)
        self.assertIn(f'IMAGE_REF="{args.image_ref}"', text)
        # IMAGE_REF is the only image reference the wrapper reads at runtime,
        # so no second, never-read digest variable may reappear next to it.
        self.assertNotIn("IMAGE_DIGEST", text)
        self.assertIn("tracks the stable channel", text)
        self.assertIn("This file is generated by scripts/generate-formula.py", text)
        self.assertNotIn("pre-release", text)

    def test_sif_is_scoped_to_linux_only(self):
        args = make_args()
        text = gen.render(args)
        # Top-level url must be the small .sha256 manifest, never a raw .sif;
        # the .sif URLs live only inside on_linux -> resource "sif".
        before_on_linux, on_linux_and_after = text.split("  on_linux do\n", 1)
        self.assertNotIn('.sif"', before_on_linux)
        self.assertIn(f'url "{args.amd64_url}.sha256"', before_on_linux)
        on_linux_block, after_on_linux = on_linux_and_after.split("\n  def install\n", 1)
        self.assertIn('resource "sif" do', on_linux_block)
        self.assertIn(args.arm64_url, on_linux_block)
        self.assertIn(args.amd64_url, on_linux_block)
        self.assertIn('if OS.linux?\n      resource("sif").stage', after_on_linux)
        self.assertNotIn("Hardware::CPU", text)

    def test_sha256_file_digest_matches_convert_workflow_format(self):
        # convert.yml writes `sha256sum "$asset" > "$asset.sha256"`, which emits
        # `<digest>  <basename>\n` (two spaces, trailing newline).
        sif_sha = "2b0a5bb77902270340d76c00bb3684b9cfaa9e0078c9e5a923349fea110e02d6"
        sif_url = "https://github.com/hivecommons/homebrew-hive/releases/download/contribute-1dac15464e55/hive-contributor-amd64.sif"
        self.assertEqual(
            gen.sha256_file_digest(sif_sha, sif_url),
            "76c3e447fbd41f4dca1b406f372d77729e97b1a4bfb7da6d4cfc711b90e103a9",
        )

    def test_candidate_render_is_labelled_and_renamed(self):
        args = make_args(
            formula="contribute-candidate",
            binary="hive-contribute-candidate",
            channel="candidate",
            version="candidate-0123456789ab",
        )
        text = gen.render(args)
        self.assertIn("class ContributeCandidate < Formula", text)
        self.assertIn("(pre-release candidate channel)", text)
        self.assertIn('=> "hive-contributor-candidate.sif"', text)
        self.assertIn('(bin/"hive-contribute-candidate").write', text)
        self.assertIn('CHANNEL="candidate"', text)
        self.assertIn("tracks the candidate pre-release channel", text)
        self.assertIn(
            'assert_match(\n      "hive-contribute-candidate 20261022.094500.candidate-0123456789ab",',
            text,
        )

    def test_formula_version_is_stamp_then_digest(self):
        self.assertEqual(gen.formula_version(make_args()), "20261022.094500.8d0610f72958")
        # Naive and non-UTC stamps are normalised to UTC.
        self.assertEqual(gen.formula_version(make_args(generated_at="2026-10-22T09:45:00")),
                         "20261022.094500.8d0610f72958")
        self.assertEqual(gen.formula_version(make_args(generated_at="2026-10-22T05:45:00-04:00")),
                         "20261022.094500.8d0610f72958")
        self.assertEqual(gen.formula_version(make_args(generated_at="2026-10-22T09:45:00Z")),
                         "20261022.094500.8d0610f72958")

    def test_formula_version_orders_every_later_generation_above_every_earlier_one(self):
        # Homebrew's Version splits on dots and compares numeric tokens
        # numerically, so the two leading stamps decide the order regardless of
        # how the digest tokens would sort: a regenerated wrapper under the same
        # digest, and a new digest that starts with a letter, must both win.
        def brew_key(version: str):
            return tuple(int(tok) for tok in version.split(".")[:2])

        earlier = gen.formula_version(make_args(generated_at="2026-10-21T15:00:00+00:00", version="d08dd5046158"))
        same_digest_later = gen.formula_version(make_args(generated_at="2026-10-21T17:18:01+00:00", version="d08dd5046158"))
        lower_sorting_digest_later = gen.formula_version(make_args(generated_at="2026-10-22T00:00:00+00:00", version="a3f0123456ab"))
        self.assertLess(brew_key(earlier), brew_key(same_digest_later))
        self.assertLess(brew_key(same_digest_later), brew_key(lower_sorting_digest_later))
        self.assertTrue(earlier.endswith(".d08dd5046158"))
        self.assertTrue(lower_sorting_digest_later.endswith(".a3f0123456ab"))

    def test_main_rejects_malformed_generated_at(self):
        proc = subprocess.run(
            [sys.executable, str(GENERATOR), "--version", "v", "--generated-at", "yesterday",
             "--image-ref", "ghcr.io/hivecommons/hive-contributor@sha256:" + "8d" * 32,
             "--amd64-url", "u", "--amd64-sha256", "s",
             "--arm64-url", "u", "--arm64-sha256", "s", "--output", os.devnull],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--generated-at", proc.stderr)

    def test_wrapper_template_has_no_ruby_interpolation(self):
        # The template is emitted inside a Ruby `<<~SH` heredoc, which
        # interpolates `#{...}`, `#$global`, `#@ivar` and `#@@cvar`. Only the
        # deliberate `#{libexec}` may appear; anything else is rewritten by
        # Ruby and fails `brew style` in the convert workflow (issue #614).
        template = gen.WRAPPER_TEMPLATE.read_text(encoding="utf-8")
        stray = [m.group(0) for m in re.finditer(r"#(\{[^}]*\}|\$[A-Za-z_0-9]+|@@?[A-Za-z_])", template)
                 if m.group(0) != "#{libexec}"]
        self.assertEqual(stray, [])

    def test_render_substitutes_every_template_placeholder(self):
        # A placeholder added to contribute-wrapper.sh.in without a matching
        # entry in render_wrapper() would ship verbatim inside the formula's
        # heredoc; ruby -c, brew style and brew audit all accept a literal
        # "@FOO@" inside a string, so only this test would notice.
        placeholders = set(re.findall(r"@[A-Z_]+@", gen.WRAPPER_TEMPLATE.read_text(encoding="utf-8")))
        self.assertTrue(placeholders, "template defines no @PLACEHOLDER@ tokens")
        for args in (
            make_args(),
            make_args(formula="contribute-candidate", binary="hive-contribute-candidate",
                      channel="candidate", version="candidate-0123456789ab"),
        ):
            with self.subTest(channel=args.channel):
                text = gen.render(args)
                self.assertEqual(re.findall(r"@[A-Z_]+@", text), [], text)
        committed = SCRIPTS_DIR.parent / "Formula" / "contribute.rb"
        if committed.exists():
            self.assertEqual(re.findall(r"@[A-Z_]+@", committed.read_text(encoding="utf-8")), [])

    def test_render_does_not_force_a_tty_for_docker_run(self):
        text = gen.render(make_args())
        self.assertNotIn("run --rm -it", text)
        self.assertIn("run --rm -i --name", text)

    def test_render_includes_interactive_instance_and_headless_paths(self):
        for args in (make_args(), make_args(channel="candidate", formula="contribute-candidate",
                                            binary="hive-contribute-candidate")):
            with self.subTest(channel=args.channel):
                text = gen.render(args)
                self.assertIn('apptainer instance start', text)
                self.assertIn('TMUX_SESSION="contributor"', text)
                self.assertIn('apptainer exec --pwd /home/dev "instance://$name" tmux attach -t "$TMUX_SESSION"', text)
                self.assertIn('apptainer_args=(--containall', text)
                self.assertIn('Set CONTRIBUTOR_MODE=headless for non-TTY use', text)
                self.assertIn('Interactive Apptainer (Linux or Lima) starts a named instance', text)

    def test_render_escapes_quotes_in_inputs(self):
        text = gen.render(make_args(version='1"; system("id'))
        self.assertIn('version "20261022.094500.1\\"; system(\\"id"', text)
        self.assertNotIn('system("id"', text)

    def test_formula_test_block_matches_wrapper_version_output(self):
        args = make_args()
        text = gen.render(args)
        self.assertIn(f'"hive-contribute {gen.formula_version(args)}"', text)
        self.assertIn('shell_output("#{bin}/hive-contribute --wrapper-version")', text)

    def test_formula_test_block_covers_help_dry_run_and_fail_closed_paths(self):
        text = gen.render(make_args())
        self.assertIn('shell_output("#{bin}/hive-contribute --help")', text)
        self.assertIn('shell_output("#{bin}/hive-contribute --wrapper-dry-run")', text)
        for line in ("runtime=apptainer", "mode=interactive", "lifecycle=instance", "mode=headless",
                     "lifecycle=run", "container_name=hive-contributor", "container_name=relay-two",
                     "tmux_session=contributor", "image=#{libexec}/hive-contributor-stable.sif",
                     "bind=#{workspace}:/home/dev/workspace"):
            self.assertIn(f'"{line}\\n"', text, line)
        self.assertIn('shell_output("#{bin}/hive-contribute --wrapper-dry-run 2>&1", 2)', text)
        self.assertIn("unknown HIVE_CONTRIBUTE_RUNTIME=bogus", text)
        self.assertIn("refusing to use #{testpath} as the workspace", text)
        self.assertIn('refute_path_exists testpath/".config/hive"', text)

    @unittest.skipUnless(shutil.which("ruby"), "ruby not installed")
    def test_rendered_formula_is_valid_ruby(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contribute.rb"
            path.write_text(gen.render(make_args()), encoding="utf-8")
            proc = subprocess.run(["ruby", "-c", str(path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_main_writes_output_file(self):
        args = make_args()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "Formula" / "contribute.rb"
            out.parent.mkdir()
            cmd = [
                sys.executable, str(GENERATOR),
                "--version", args.version,
                "--generated-at", args.generated_at,
                "--image-ref", args.image_ref,
                "--amd64-url", args.amd64_url,
                "--amd64-sha256", args.amd64_sha256,
                "--arm64-url", args.arm64_url,
                "--arm64-sha256", args.arm64_sha256,
                "--output", str(out),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(out.read_text(encoding="utf-8"), gen.render(args))

    def test_main_rejects_unknown_channel(self):
        proc = subprocess.run(
            [sys.executable, str(GENERATOR), "--channel", "nightly", "--version", "v",
             "--image-ref", "ghcr.io/hivecommons/hive-contributor@sha256:" + "8d" * 32,
             "--amd64-url", "u", "--amd64-sha256", "s",
             "--arm64-url", "u", "--arm64-sha256", "s", "--output", os.devnull],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("invalid choice", proc.stderr)

    def test_render_rejects_an_unpinned_image_ref(self):
        # Every runtime path resolves the image through IMAGE_REF alone, so
        # the pin has to arrive on the ref itself; a mutable tag would make
        # every docker, podman and Lima pull unpinned (#568).
        for ref in (
            "ghcr.io/hivecommons/hive-contributor:stable",
            "ghcr.io/hivecommons/hive-contributor",
            "ghcr.io/hivecommons/hive-contributor@sha256:8d",
            "ghcr.io/hivecommons/hive-contributor@sha256:" + "8g" * 32,
        ):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    gen.render(make_args(image_ref=ref))

    def test_main_rejects_an_unpinned_image_ref(self):
        proc = subprocess.run(
            [sys.executable, str(GENERATOR), "--version", "v",
             "--generated-at", "2026-10-22T09:45:00+00:00",
             "--image-ref", "ghcr.io/hivecommons/hive-contributor:stable",
             "--amd64-url", "u", "--amd64-sha256", "s",
             "--arm64-url", "u", "--arm64-sha256", "s", "--output", os.devnull],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--image-ref", proc.stderr)
        self.assertIn("sha256", proc.stderr)


class WrapperLintTests(unittest.TestCase):
    """Lint the wrapper exactly the way the formula installs it (#568).

    `brew style` and `brew audit` only see Ruby (rubocop cannot look inside
    the `<<~SH` heredoc), so without this case the ~470-line bash script the
    formula writes into the user's PATH ships with no lint coverage at all.
    Tap CI installs shellcheck before running the unit suite; locally the
    case is skipped when shellcheck is not installed.
    """

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck not installed")
    def test_rendered_wrapper_passes_shellcheck(self):
        wrapper = extract_wrapper(gen.render(make_args()), "/usr/local/libexec")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hive-contribute"
            path.write_text(wrapper, encoding="utf-8")
            proc = subprocess.run(
                ["shellcheck", "--norc", str(path)],
                capture_output=True, text=True,
            )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class WrapperTests(unittest.TestCase):
    """Run the generated bash wrapper against stub runtimes."""

    STUB = textwrap.dedent('''\
        #!/usr/bin/env bash
        out="$STUB_OUT"
        : > "$out"
        printf 'ARGV:%s\\n' "$@" >> "$out"
        env | sed 's/^/ENV:/' | sort >> "$out"
        exit "${STUB_EXIT:-0}"
    ''')

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hive-contribute-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.args = make_args()
        self.libexec = self.tmp / "libexec"
        self.libexec.mkdir()
        (self.libexec / "hive-contributor-stable.sif").write_bytes(b"sif")
        self.wrapper = self.tmp / "hive-contribute"
        self.wrapper.write_text(extract_wrapper(gen.render(self.args), str(self.libexec)))
        self.wrapper.chmod(self.wrapper.stat().st_mode | stat.S_IXUSR)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bindir = self.tmp / "bin"
        self.bindir.mkdir()
        for tool in HOST_TOOLS + ("sed",):
            src = shutil.which(tool)
            if src:
                os.symlink(src, self.bindir / tool)
        self.stub_out = self.tmp / "stub.out"

    def add_stub(self, name: str) -> None:
        path = self.bindir / name
        path.write_text(self.STUB)
        path.chmod(0o755)

    def run_wrapper(self, *argv, env=None, cwd=None, tty=False):
        """Run the wrapper; with tty=True, stdin/stdout sit on a pseudo-terminal.

        stderr is always captured so assertion messages stay diagnosable. The
        wrapper only tests ``-t 0 && -t 1``, so stderr need not be on the pty.
        """
        full_env = {
            "PATH": str(self.bindir),
            "HOME": str(self.home),
            "STUB_OUT": str(self.stub_out),
            "HIVE_WORKSPACE_DIR": str(self.tmp / "workspace"),
            # Most tests exercise the single-command headless hand-off. The
            # instance lifecycle tests below explicitly select interactive use.
            "CONTRIBUTOR_MODE": "headless",
        }
        if env:
            full_env.update(env)
            full_env = {name: value for name, value in full_env.items() if value is not None}
        cmd = ["bash", str(self.wrapper), *argv]
        if not tty:
            return subprocess.run(
                cmd, env=full_env, cwd=cwd or self.tmp, capture_output=True, text=True,
                stdin=subprocess.DEVNULL,
            )
        controller, follower = pty.openpty()
        try:
            return subprocess.run(
                cmd, env=full_env, cwd=cwd or self.tmp, text=True, timeout=30,
                stdin=follower, stdout=follower, stderr=subprocess.PIPE,
            )
        finally:
            os.close(follower)
            os.close(controller)

    def stub_record(self):
        lines = self.stub_out.read_text().splitlines()
        argv = [line[len("ARGV:"):] for line in lines if line.startswith("ARGV:")]
        env = dict(
            line[len("ENV:"):].split("=", 1)
            for line in lines if line.startswith("ENV:") and "=" in line
        )
        return argv, env

    @staticmethod
    def forwarded(argv, env, name):
        """Value a forwarded variable reached the runtime with, via argv or APPTAINERENV_*."""
        for i, arg in enumerate(argv):
            if arg == "--env" and i + 1 < len(argv) and argv[i + 1].startswith(name + "="):
                return argv[i + 1].split("=", 1)[1]
        return env.get("APPTAINERENV_" + name)

    def test_wrapper_is_valid_bash(self):
        proc = subprocess.run(["bash", "-n", str(self.wrapper)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_wrapper_version_matches_formula_test_assertion(self):
        proc = self.run_wrapper("--wrapper-version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.strip(),
            f"hive-contribute {gen.formula_version(self.args)} channel=stable image={self.args.image_ref}",
        )

    def test_help_flags_print_usage(self):
        for flag in ("--help", "-h"):
            proc = self.run_wrapper(flag)
            self.assertEqual(proc.returncode, 0, flag)
            self.assertIn("Usage: hive-contribute [--wrapper-version]", proc.stdout)
            self.assertIn("HIVE_REGISTRATION_TOKEN", proc.stdout)
            self.assertIn("TMUX_WAIT_SECONDS", proc.stdout)

    def test_unknown_runtime_is_rejected(self):
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "firecracker"})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown HIVE_CONTRIBUTE_RUNTIME=firecracker", proc.stderr)

    def test_bad_tmux_wait_seconds_is_rejected(self):
        for value in ("90s", "thirty", "-5"):
            proc = self.run_wrapper("--wrapper-dry-run", env={"TMUX_WAIT_SECONDS": value})
            self.assertEqual(proc.returncode, 2, value)
            self.assertIn("TMUX_WAIT_SECONDS must be a whole number of seconds", proc.stderr)

    def test_tmux_wait_seconds_leading_zeros_are_decimal(self):
        for value, expected in (("090", "90"), ("0", "0"), ("000", "0"), ("08", "8")):
            proc = self.run_wrapper("--wrapper-dry-run", env={"TMUX_WAIT_SECONDS": value})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"tmux_wait_seconds={expected}\n", proc.stdout, value)

    def test_contributor_mode_is_case_insensitive_and_validated(self):
        proc = self.run_wrapper("--wrapper-dry-run", env={"CONTRIBUTOR_MODE": "HEADLESS"})
        self.assertIn("mode=headless", proc.stdout)
        proc = self.run_wrapper("--wrapper-dry-run", env={"CONTRIBUTOR_MODE": "headles"})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown CONTRIBUTOR_MODE=headles", proc.stderr)

    def test_print_runtime_rejects_unknown_runtime_even_when_binary_installed(self):
        self.add_stub("nerdctl")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "nerdctl"})
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("unknown HIVE_CONTRIBUTE_RUNTIME=nerdctl", proc.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux auto-selects apptainer")
    def test_print_runtime_prefers_apptainer_on_linux(self):
        proc = self.run_wrapper("--wrapper-print-runtime")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "apptainer")

    def test_print_runtime_reports_none_when_nothing_installed(self):
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.strip(), "none")

    def test_print_runtime_finds_requested_engine(self):
        self.add_stub("podman")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "podman"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "podman")

    def test_print_runtime_explicit_docker_does_not_fall_through_to_podman(self):
        self.add_stub("podman")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.strip(), "none")

    def test_print_runtime_explicit_apptainer_does_not_fall_through_to_docker(self):
        self.add_stub("docker")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.strip(), "none")

    def test_print_runtime_does_not_create_workspace_config_or_state_dirs(self):
        proc = self.run_wrapper("--wrapper-print-runtime")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse((self.home / ".config" / "hive").exists())
        self.assertFalse((self.home / ".local" / "state" / "hive" / "contribute").exists())

    def parse_plan(self, stdout):
        plan, binds = {}, []
        for line in stdout.splitlines():
            key, _, value = line.partition("=")
            if key == "bind":
                binds.append(value)
            else:
                plan[key] = value
        return plan, binds

    def test_dry_run_reports_instance_lifecycle_without_any_engine(self):
        proc = self.run_wrapper("--wrapper-dry-run", env={
            "HIVE_CONTRIBUTE_RUNTIME": "apptainer", "CONTRIBUTOR_MODE": None,
            "GH_TOKEN": "secret-token",
        })
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, binds = self.parse_plan(proc.stdout)
        self.assertEqual(plan["runtime"], "apptainer")
        self.assertEqual(plan["runtime_available"], "no")
        self.assertEqual(plan["mode"], "interactive")
        self.assertEqual(plan["lifecycle"], "instance")
        self.assertEqual(plan["container_name"], "hive-contributor")
        self.assertEqual(plan["tmux_session"], "contributor")
        self.assertEqual(plan["tmux_wait_seconds"], "60")
        self.assertEqual(plan["image"], str(self.libexec / "hive-contributor-stable.sif"))
        self.assertEqual(plan["workspace"], str(self.tmp / "workspace"))
        self.assertIn(f"{self.tmp / 'workspace'}:/home/dev/workspace", binds)
        self.assertIn(f"{self.home}/.config/hive:/home/dev/.config/hive", binds)
        self.assertNotIn("secret-token", proc.stdout)
        self.assertFalse(self.stub_out.exists())
        self.assertFalse((self.tmp / "workspace").exists(), "dry run must not create the workspace")
        self.assertFalse((self.home / ".config" / "hive").exists())
        self.assertFalse((self.home / ".local" / "state" / "hive" / "contribute").exists())

    def test_dry_run_reports_tmux_wait_override(self):
        """The pane wait is a plan value, so the override must reach the plan
        the same way the run path's loop would read it."""
        proc = self.run_wrapper("--wrapper-dry-run", env={
            "HIVE_CONTRIBUTE_RUNTIME": "apptainer", "CONTRIBUTOR_MODE": None,
            "TMUX_WAIT_SECONDS": "90",
        })
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, _ = self.parse_plan(proc.stdout)
        self.assertEqual(plan["tmux_wait_seconds"], "90")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux auto-selects apptainer")
    def test_dry_run_linux_auto_reports_unavailable_without_apptainer(self):
        proc = self.run_wrapper("--wrapper-dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, _ = self.parse_plan(proc.stdout)
        self.assertEqual(plan["runtime"], "apptainer")
        self.assertEqual(plan["runtime_available"], "no")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux auto-selects apptainer")
    def test_dry_run_linux_auto_reports_available_with_apptainer(self):
        self.add_stub("apptainer")
        proc = self.run_wrapper("--wrapper-dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, _ = self.parse_plan(proc.stdout)
        self.assertEqual(plan["runtime"], "apptainer")
        self.assertEqual(plan["runtime_available"], "yes")

    def test_dry_run_runtime_available_probes_each_explicit_engine(self):
        """runtime_available must track the engine binary the run path execs.

        Each requested engine has its own probe: lima looks for limactl,
        gvisor for a docker/podman host engine, docker and podman for
        themselves. None of these arms is reached by the apptainer cases
        above or by the formula's brew test, so pin both answers for each.
        """
        cases = [
            ("lima", "limactl"),
            ("docker", "docker"),
            ("podman", "podman"),
            ("gvisor", "docker"),
            ("gvisor", "podman"),
        ]
        for requested, binary in cases:
            with self.subTest(runtime=requested, binary=binary):
                stub = self.bindir / binary
                if stub.exists():
                    stub.unlink()
                proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": requested})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                plan, _ = self.parse_plan(proc.stdout)
                self.assertEqual(plan["runtime"], requested)
                self.assertEqual(plan["runtime_available"], "no")
                self.assertFalse(self.stub_out.exists(), "dry run must not invoke the engine")

                self.add_stub(binary)
                proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": requested})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                plan, _ = self.parse_plan(proc.stdout)
                self.assertEqual(plan["runtime"], requested)
                self.assertEqual(plan["runtime_available"], "yes")
                self.assertFalse(self.stub_out.exists(), "dry run must not invoke the engine")
                stub.unlink()

    def test_dry_run_matches_run_path_contract(self):
        """The plan must name what the real lifecycle actually uses."""
        self.add_instance_stubs()
        proc = self.run_wrapper("--wrapper-dry-run", env={
            "HIVE_CONTRIBUTE_RUNTIME": "apptainer", "CONTRIBUTOR_MODE": None,
            "HIVE_CONTAINER_NAME": "relay-two",
        })
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, binds = self.parse_plan(proc.stdout)
        self.assertEqual(plan["runtime_available"], "yes")
        self.reset_instance_records()
        proc = self.run_wrapper("relay", tty=True, env={
            "HIVE_CONTRIBUTE_RUNTIME": "apptainer", "CONTRIBUTOR_MODE": None,
            "HIVE_CONTAINER_NAME": "relay-two",
        })
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = [record["argv"] for record in self.instance_records()]
        self.assertEqual(calls[0][-2:], [plan["image"], plan["container_name"]])
        self.assertIn(["exec", "--pwd", "/home/dev", f"instance://{plan['container_name']}", "tmux", "attach", "-t", plan["tmux_session"]], calls)
        self.assertEqual([calls[0][i + 1] for i, a in enumerate(calls[0]) if a == "--bind"], binds)

    def test_dry_run_headless_lima_and_docker_plans(self):
        proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": "lima"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, binds = self.parse_plan(proc.stdout)
        self.assertEqual((plan["runtime"], plan["mode"], plan["lifecycle"]), ("lima", "headless", "run"))
        self.assertEqual(plan["image"], f"docker://{self.args.image_ref}")
        self.assertTrue(binds)
        proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": "docker", "CONTRIBUTOR_MODE": None})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan, docker_binds = self.parse_plan(proc.stdout)
        self.assertEqual((plan["runtime"], plan["mode"], plan["lifecycle"]), ("docker", "interactive", "run"))
        # The plan names the resolved binds for every runtime, not just
        # apptainer/lima, and the set is the same one the apptainer path
        # binds: the list is defined once, so a docker install cannot
        # silently miss a mount (#573).
        self.assertEqual(docker_binds, binds)

    def test_dry_run_fails_closed_like_the_run_path(self):
        proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": "firecracker"})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown HIVE_CONTRIBUTE_RUNTIME=firecracker", proc.stderr)
        proc = self.run_wrapper("--wrapper-dry-run", env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": str(self.home)})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("refusing to use", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_missing_apptainer_fails_with_127(self):
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer"})
        self.assertEqual(proc.returncode, 127)
        self.assertIn("apptainer is required on Linux", proc.stderr)

    def test_apptainer_hand_off(self):
        self.add_stub("apptainer")
        (self.home / ".config" / "gh").mkdir(parents=True)
        (self.home / ".gitconfig").write_text("[user]\n")
        proc = self.run_wrapper(
            "relay", "--flag", "value",
            env={
                "HIVE_CONTRIBUTE_RUNTIME": "apptainer",
                "HIVE_REGISTRATION_TOKEN": "reg-token-value",
                "AGENT_BACKEND": "copilot",
                "OPENAI_API_KEY": "openai-value",
                "GH_TOKEN": "gh-token-value",
                "NOT_FORWARDED_SECRET": "must-not-leak",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, env = self.stub_record()

        self.assertEqual(argv[:5], ["run", "--pwd", "/home/dev", "--containall", "--writable-tmpfs"])
        self.assertEqual(argv[-4:], [str(self.libexec / "hive-contributor-stable.sif"), "relay", "--flag", "value"])

        self.assertEqual(self.forwarded(argv, env, "HIVE_REGISTRATION_TOKEN"), "reg-token-value")
        self.assertEqual(self.forwarded(argv, env, "AGENT_BACKEND"), "copilot")
        self.assertEqual(self.forwarded(argv, env, "OPENAI_API_KEY"), "openai-value")
        self.assertEqual(self.forwarded(argv, env, "HIVE_CONTAINER_RUNTIME"), "apptainer")
        self.assertEqual(self.forwarded(argv, env, "HIVE_WORKSPACE_DIR"), "/home/dev/workspace")
        self.assertIsNone(self.forwarded(argv, env, "NOT_FORWARDED_SECRET"))
        self.assertNotIn("must-not-leak", " ".join(argv))

        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
        self.assertIn(f"{self.tmp / 'workspace'}:/home/dev/workspace", binds)
        self.assertIn(f"{self.home}/.config/hive:/home/dev/.config/hive", binds)
        self.assertIn(f"{self.home}/.gitconfig:/etc/gitconfig:ro", binds)
        self.assertFalse(any(":/home/dev/.gitconfig" in b for b in binds), binds)
        self.assertFalse(any(b.startswith(f"{self.home}/.config/gh:") for b in binds), "gh dir is opt-in")
        self.assertFalse(any(b.startswith(f"{self.home}/.ssh:") for b in binds), "ssh dir is opt-in")
        self.assertEqual(self.forwarded(argv, env, "GIT_CONFIG_COUNT"), "1")
        self.assertEqual(self.forwarded(argv, env, "GIT_CONFIG_KEY_0"), "credential.https://github.com.helper")
        helper = self.forwarded(argv, env, "GIT_CONFIG_VALUE_0")
        self.assertNotIn("gh-token-value", helper, "helper must read the token lazily, not embed it")
        self.assertEqual(
            self.run_credential_helper(helper, {"GH_TOKEN": "gh-token-value"}),
            "username=x-access-token\npassword=gh-token-value\n",
        )

        for created in ("workspace", "home/.config/hive", "home/.local/state/hive/contribute/home",
                        "home/.local/state/hive/contribute/metrics"):
            self.assertTrue((self.tmp / created).is_dir(), created)

    def add_instance_stubs(self):
        # Model an OCI SIF: starting an instance alone does not start the relay.
        # Record every call so ordering, retries, and cleanup are observable.
        script = "#!" + sys.executable + "\n" + textwrap.dedent('''\
            import json, os, signal, sys, time
            from pathlib import Path
            args = sys.argv[1:]
            base = Path(os.environ["STUB_OUT"])
            with base.open("a") as out:
                out.write(json.dumps({"argv": args, "env": dict(os.environ)}) + "\\n")
            if args[:2] == ["instance", "start"]:
                sys.exit(int(os.environ.get("STUB_START_EXIT", "0")))
            if args[:2] == ["instance", "stop"]:
                Path(str(base) + ".stopped").touch()
                sys.exit(int(os.environ.get("STUB_STOP_EXIT", "0")))
            elif args[0] == "run":
                if "STUB_RELAY_EXIT" in os.environ:
                    sys.exit(int(os.environ["STUB_RELAY_EXIT"]))
                Path(str(base) + ".running").touch()
                while not Path(str(base) + ".stopped").exists():
                    time.sleep(0.01)
            elif args[0] == "exec":
                if args[3] == "has-session":
                    probe = Path(str(base) + ".probes")
                    count = int(probe.read_text()) + 1 if probe.exists() else 1
                    probe.write_text(str(count))
                    ready = (count >= 2 and Path(str(base) + ".running").exists()
                             and not os.environ.get("STUB_NEVER_READY"))
                    sys.exit(0 if ready else 1)
                if os.environ.get("STUB_ATTACH_SIGNAL"):
                    os.kill(os.getppid(), signal.SIGTERM)
                    time.sleep(10)
                sys.exit(int(os.environ.get("STUB_ATTACH_EXIT", "0")))
        ''')
        (self.bindir / "apptainer").write_text(script)
        (self.bindir / "apptainer").chmod(0o755)
        # Execute the guest shell, unlike the headless argument-snapshot stub.
        (self.bindir / "limactl").write_text(textwrap.dedent('''\
            #!/usr/bin/env bash
            [[ "$1" == shell ]] || exit 0
            shift 2
            exec "$@"
        '''))
        (self.bindir / "limactl").chmod(0o755)
        # Keep bounded-readiness tests fast without a real container startup.
        (self.bindir / "sleep").unlink()
        (self.bindir / "sleep").write_text(
            "#!" + sys.executable + "\nimport time\ntime.sleep(0.01)\n")
        (self.bindir / "sleep").chmod(0o755)

    def instance_records(self):
        return [json.loads(line) for line in self.stub_out.read_text().splitlines()]

    def reset_instance_records(self):
        for path in self.tmp.glob("stub.out*"):
            path.unlink()

    def test_interactive_apptainer_and_lima_start_run_attach_stop(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            for mode, name in ((None, "hive-contributor"), ("interactive", "relay-two")):
                with self.subTest(runtime=runtime, mode=mode):
                    self.reset_instance_records()
                    proc = self.run_wrapper("relay", "arg with spaces", tty=True, env={
                        "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": mode,
                        "HIVE_CONTAINER_NAME": "" if not mode else name,
                        "GH_TOKEN": "test-token", "HIVE_REGISTRATION_TOKEN": "registration",
                    })
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    records = self.instance_records()
                    calls = [record["argv"] for record in records]
                    start = calls[0]
                    self.assertEqual(start[:4], ["instance", "start", "--containall", "--writable-tmpfs"])
                    # Apptainer registers --pwd/--cwd only for exec/shell/run/test;
                    # instance start fails with "unknown flag" if either is passed.
                    self.assertNotIn("--pwd", start)
                    self.assertNotIn("--cwd", start)
                    image = (str(self.libexec / "hive-contributor-stable.sif") if runtime == "apptainer"
                             else f"docker://{self.args.image_ref}")
                    self.assertEqual(start[-2:], [image, name])
                    self.assertIn(f"{self.tmp / 'workspace'}:/home/dev/workspace", start)
                    self.assertEqual(records[0]["env"]["APPTAINERENV_HIVE_CONTAINER_NAME"], name)
                    self.assertEqual(records[0]["env"]["APPTAINERENV_HIVE_CONTAINER_RUNTIME"], "apptainer")
                    self.assertEqual(records[0]["env"]["APPTAINERENV_GH_TOKEN"], "test-token")
                    self.assertIn(["run", "--pwd", "/home/dev", f"instance://{name}", "relay", "arg with spaces"], calls)
                    attach = ["exec", "--pwd", "/home/dev", f"instance://{name}", "tmux", "attach", "-t", "contributor"]
                    self.assertEqual(calls[-2:], [attach, ["instance", "stop", name]])
                    self.assertGreaterEqual(sum("has-session" in c for c in calls), 2)
                    self.assertNotIn("test-token", json.dumps(calls))
                    self.assertEqual(self.lima_env_files(), [])

    def test_interactive_requires_a_terminal(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            with self.subTest(runtime=runtime):
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": ""})
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn("CONTRIBUTOR_MODE=headless", proc.stderr)
                self.assertFalse(self.stub_out.exists())
                self.assertEqual(self.lima_env_files(), [])

    def test_interactive_start_failure_does_not_stop_an_existing_instance(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            with self.subTest(runtime=runtime):
                self.reset_instance_records()
                proc = self.run_wrapper(tty=True, env={
                    "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": "interactive",
                    "STUB_START_EXIT": "9",
                })
                self.assertEqual(proc.returncode, 9, proc.stderr)
                self.assertEqual(len(self.instance_records()), 1)
                self.assertEqual(self.lima_env_files(), [])

    def test_interactive_failures_stop_instance_and_preserve_status(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            for failure, status in (({"STUB_ATTACH_EXIT": "7"}, 7),
                                    ({"STUB_RELAY_EXIT": "8"}, 8),
                                    ({"STUB_NEVER_READY": "1"}, 1),
                                    ({"STUB_ATTACH_SIGNAL": "1"}, 143)):
                with self.subTest(runtime=runtime, failure=failure):
                    self.reset_instance_records()
                    proc = self.run_wrapper(tty=True, env={
                        "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": "interactive", **failure,
                    })
                    self.assertEqual(proc.returncode, status, proc.stderr)
                    calls = [record["argv"] for record in self.instance_records()]
                    self.assertEqual(calls[-1], ["instance", "stop", "hive-contributor"])
                    if "STUB_NEVER_READY" in failure or "STUB_RELAY_EXIT" in failure:
                        self.assertFalse(any("attach" in call for call in calls))
                    self.assertEqual(self.lima_env_files(), [])

    def test_interactive_relay_exit_status_is_reported(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            # A relay status of 0 is turned into 1, but the message must still
            # name the relay's own status in both cases.
            for relay_exit, wrapper_status in (("8", 8), ("0", 1)):
                with self.subTest(runtime=runtime, relay_exit=relay_exit):
                    self.reset_instance_records()
                    proc = self.run_wrapper(tty=True, env={
                        "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": "interactive",
                        "STUB_RELAY_EXIT": relay_exit,
                    })
                    self.assertEqual(proc.returncode, wrapper_status, proc.stderr)
                    self.assertIn(
                        f"relay exited with status {relay_exit} before its tmux session was ready",
                        proc.stderr)
                    self.assertEqual(self.lima_env_files(), [])

    def test_interactive_timeout_names_remedy_state_and_wait(self):
        """The bare timeout exit must name the wait it actually used, the
        headless re-run that shows the relay's output, the state directory
        that survives cleanup, and the knob that raises the wait (#567)."""
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            with self.subTest(runtime=runtime):
                self.reset_instance_records()
                proc = self.run_wrapper(tty=True, env={
                    "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": "interactive",
                    "STUB_NEVER_READY": "1", "TMUX_WAIT_SECONDS": "3",
                })
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn(
                    "timed out after 3s waiting for the contributor tmux session",
                    proc.stderr)
                self.assertIn("CONTRIBUTOR_MODE=headless", proc.stderr)
                self.assertIn(f"{self.home}/.local/state/hive/contribute/home", proc.stderr)
                self.assertIn("TMUX_WAIT_SECONDS", proc.stderr)
                calls = [record["argv"] for record in self.instance_records()]
                self.assertFalse(any("attach" in call for call in calls))
                self.assertEqual(calls[-1], ["instance", "stop", "hive-contributor"])
                self.assertEqual(self.lima_env_files(), [])

    def test_interactive_failed_stop_names_instance_and_command(self):
        self.add_instance_stubs()
        for runtime in ("apptainer", "lima"):
            with self.subTest(runtime=runtime):
                self.reset_instance_records()
                proc = self.run_wrapper(tty=True, env={
                    "HIVE_CONTRIBUTE_RUNTIME": runtime, "CONTRIBUTOR_MODE": "interactive",
                    "STUB_ATTACH_EXIT": "0", "STUB_STOP_EXIT": "5",
                    "HIVE_CONTAINER_NAME": "relay-stuck",
                })
                # A failed stop is reported with the instance name and the
                # command to clear it, and does not change the exit status.
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("failed to stop Apptainer instance 'relay-stuck'", proc.stderr)
                # The hint must name a command the user can run where the
                # message reaches them: bare apptainer on Linux, but wrapped
                # in `limactl shell apptainer` when the function ran in the
                # Lima guest on macOS.
                prefix = "limactl shell apptainer " if runtime == "lima" else ""
                self.assertIn(
                    f"Stop it with '{prefix}apptainer instance stop relay-stuck'", proc.stderr)
                self.assertIn(
                    f"(or '{prefix}apptainer instance stop --force relay-stuck' if it refuses)",
                    proc.stderr)
                if runtime == "apptainer":
                    self.assertNotIn("limactl shell", proc.stderr)
                calls = [record["argv"] for record in self.instance_records()]
                self.assertEqual(calls[-1], ["instance", "stop", "relay-stuck"])
                self.assertEqual(self.lima_env_files(), [])

    def test_home_workspace_is_refused_by_default(self):
        self.add_stub("apptainer")
        for ws in (str(self.home), str(self.home) + "/", str(self.tmp), "/"):
            proc = self.run_wrapper(
                env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": ws},
            )
            self.assertEqual(proc.returncode, 2, ws)
            self.assertIn("refusing to use", proc.stderr, ws)
            self.assertFalse(self.stub_out.exists(), f"runtime must not start for {ws}")
        # $PWD is the default workspace, so running from $HOME is the same case.
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": ""}, cwd=self.home)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse(self.stub_out.exists())

    def test_home_workspace_is_refused_under_unnormalised_spellings(self):
        self.add_stub("apptainer")
        home_link = self.tmp / "home-link"
        home_link.symlink_to(self.home)
        parent_link = self.tmp / "tmp-link"
        parent_link.symlink_to(self.tmp)
        home = str(self.home)
        spellings = (
            f"{home}/.",
            f"{home}//",
            f"{home}/x/..",
            f"{home}/./x/../.",
            "/" + home,
            home.replace("/", "//", 1),
            str(home_link),
            str(home_link) + "/project/..",
            str(parent_link),
            str(parent_link / "home"),
        )
        for ws in spellings:
            proc = self.run_wrapper(
                env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": ws},
            )
            self.assertEqual(proc.returncode, 2, f"{ws}: {proc.stderr}")
            self.assertIn("refusing to use", proc.stderr, ws)
            self.assertFalse(self.stub_out.exists(), f"runtime must not start for {ws}")
        # Relative spellings resolve against $PWD, so `cd ~ && HIVE_WORKSPACE_DIR=.` is $HOME.
        for ws in (".", "./", "x/..", "./x/../."):
            proc = self.run_wrapper(
                env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": ws}, cwd=self.home,
            )
            self.assertEqual(proc.returncode, 2, f"{ws}: {proc.stderr}")
            self.assertIn("refusing to use", proc.stderr, ws)
            self.assertFalse(self.stub_out.exists(), f"runtime must not start for {ws}")
        # A symlinked $HOME is still refused when the workspace is spelled via the real path.
        proc = self.run_wrapper(
            env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": home, "HOME": str(home_link)},
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse(self.stub_out.exists())

    def test_home_workspace_override_and_sibling_dirs_are_allowed(self):
        self.add_stub("apptainer")
        proc = self.run_wrapper(
            env={
                "HIVE_CONTRIBUTE_RUNTIME": "apptainer",
                "HIVE_WORKSPACE_DIR": str(self.home),
                "HIVE_CONTRIBUTE_ALLOW_HOME_WORKSPACE": "1",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertIn(f"{self.home}:/home/dev/workspace", argv)

        # A directory inside $HOME, one that merely shares a prefix, an
        # unnormalised spelling of a project directory, or a symlink to one is fine.
        (self.home / "project").mkdir()
        project_link = self.tmp / "project-link"
        project_link.symlink_to(self.home / "project")
        for ws in (self.home / "project", Path(str(self.home) + "-other"),
                   self.home / "." / "project", self.home / "x" / ".." / "project", project_link):
            self.stub_out.unlink()
            proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_WORKSPACE_DIR": str(ws)})
            self.assertEqual(proc.returncode, 0, f"{ws}: {proc.stderr}")
            argv, _ = self.stub_record()
            self.assertIn(f"{ws}:/home/dev/workspace", argv)

    def test_print_runtime_works_from_home(self):
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_WORKSPACE_DIR": str(self.home)})
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertNotIn("refusing to use", proc.stderr)

    def test_apptainer_ssh_and_gh_mounts_are_opt_in(self):
        self.add_stub("apptainer")
        (self.home / ".config" / "gh").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
        self.assertFalse(any("/.ssh" in b or "/.config/gh" in b for b in binds), binds)

        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_CONTRIBUTE_MOUNT_SSH": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
        self.assertIn(f"{self.home}/.ssh:/home/dev/.ssh:ro", binds)
        self.assertFalse(any("/.config/gh" in b for b in binds), binds)

        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "HIVE_CONTRIBUTE_MOUNT_GH": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
        self.assertIn(f"{self.home}/.config/gh:/home/dev/.config/gh", binds)
        self.assertFalse(any("/.ssh" in b for b in binds), binds)

    def test_docker_ssh_and_gh_mounts_are_opt_in(self):
        self.add_stub("docker")
        (self.home / ".config" / "gh").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        volumes = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        self.assertFalse(any("/.ssh" in v or "/.config/gh" in v for v in volumes), volumes)

        proc = self.run_wrapper(env={
            "HIVE_CONTRIBUTE_RUNTIME": "docker",
            "HIVE_CONTRIBUTE_MOUNT_SSH": "1",
            "HIVE_CONTRIBUTE_MOUNT_GH": "1",
        })
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        volumes = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        self.assertIn(f"{self.home}/.ssh:/home/dev/.ssh:ro", volumes)
        self.assertIn(f"{self.home}/.config/gh:/home/dev/.config/gh", volumes)

    def test_docker_hand_off_passes_names_not_values(self):
        self.add_stub("docker")
        proc = self.run_wrapper(
            "relay",
            env={
                "HIVE_CONTRIBUTE_RUNTIME": "docker",
                "HIVE_REGISTRATION_TOKEN": "reg-token-value",
                "GITHUB_TOKEN": "gh-token-value",
                "NOT_FORWARDED_SECRET": "must-not-leak",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, env = self.stub_record()
        # stdin/stdout are not terminals under the test harness, so the wrapper
        # must stay interactive (-i) without allocating a TTY (-t).
        self.assertEqual(argv[:3], ["run", "--rm", "-i"])
        self.assertNotIn("-t", argv)
        self.assertNotIn("-it", argv)
        self.assertIn(self.args.image_ref, argv)
        self.assertEqual(argv[-1], "relay")
        self.assertNotIn("--runtime=runsc", argv)
        forwarded_names = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertIn("HIVE_REGISTRATION_TOKEN", forwarded_names)
        self.assertIn("GITHUB_TOKEN", forwarded_names)
        self.assertIn("GH_TOKEN", forwarded_names, "GITHUB_TOKEN must be copied to GH_TOKEN")
        self.assertIn("HIVE_CONTAINER_RUNTIME=docker", forwarded_names)
        self.assertNotIn("NOT_FORWARDED_SECRET", forwarded_names)
        self.assertNotIn("reg-token-value", " ".join(argv), "values must come from the environment, not argv")
        self.assertEqual(env.get("GH_TOKEN"), "gh-token-value")
        self.assertIn("GIT_CONFIG_COUNT=1", forwarded_names)
        self.assertIn("GIT_CONFIG_KEY_0=credential.https://github.com.helper", forwarded_names)
        helper = [n for n in forwarded_names if n.startswith("GIT_CONFIG_VALUE_0=")]
        self.assertEqual(len(helper), 1, forwarded_names)
        self.assertNotIn("gh-token-value", helper[0], "helper must read the token lazily, not embed it")
        self.assertEqual(proc.stderr, "", "no git-auth warning when a token is set")
        volumes = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        self.assertIn(f"{self.tmp / 'workspace'}:/home/dev/workspace", volumes)

    def test_docker_hand_off_allocates_a_tty_only_when_attached_to_one(self):
        for engine in ("docker", "podman"):
            self.add_stub(engine)
            with self.subTest(engine=engine):
                proc = self.run_wrapper("relay", env={"HIVE_CONTRIBUTE_RUNTIME": engine}, tty=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, _ = self.stub_record()
                self.assertEqual(argv[:6], ["run", "--rm", "-i", "--name", "hive-contributor", "-t"])
                self.assertEqual(argv.count("-t"), 1)
                self.assertEqual(argv[-1], "relay")

    def test_env_name_collection_ignores_lines_inside_multiline_values(self):
        # A value containing "\nHIVE_INJECTED=1" looks like a second variable in
        # `env` output; the wrapper must take names from the shell, not from
        # parsing `env`, so no such name is forwarded.
        self.add_stub("docker")
        proc = self.run_wrapper(
            "relay",
            env={
                "HIVE_CONTRIBUTE_RUNTIME": "docker",
                "HIVE_REAL": "kept",
                "NOT_FORWARDED_SECRET": "line one\nHIVE_INJECTED=1\nGH_TOKEN=forged",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        forwarded_names = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertIn("HIVE_REAL", forwarded_names)
        self.assertNotIn("HIVE_INJECTED", forwarded_names)
        self.assertNotIn("GH_TOKEN", forwarded_names, "no token was set; a forged line must not create one")
        self.assertNotIn("GH_TOKEN=forged", forwarded_names)
        self.assertNotIn("NOT_FORWARDED_SECRET", forwarded_names)

    @staticmethod
    def allow_list_patterns() -> list:
        """Every pattern in the wrapper's env_name_allowed() case arms that returns 0."""
        template = gen.WRAPPER_TEMPLATE.read_text(encoding="utf-8")
        match = re.search(r"env_name_allowed\(\) \{\n(.*?)\n\s*\}\n", template, re.S)
        if not match:
            raise AssertionError("env_name_allowed() not found in wrapper template")
        patterns = []
        for arm in re.findall(r"^\s*([A-Z0-9_*|]+)\)\n\s*return 0 ;;", match.group(1), re.M):
            patterns.extend(arm.split("|"))
        return patterns

    # The forwarding contract: exactly these families reach the container.
    # Changing the wrapper's allow list means changing this list in the same PR.
    ALLOWED_FAMILIES = (
        "HIVE_*", "AGENT_*", "CONTRIBUTOR_MODE", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_REPOSITORY",
        "GITHUB_ACTOR", "GIT_AUTHOR_*", "GIT_COMMITTER_*",
        "ANTHROPIC_*", "CLAUDE_*", "OPENAI_*", "CODEX_*", "COPILOT_*", "BOBSHELL_*", "GOOSE_*",
        "META_API_KEY", "MUSE_*",
        "OMP_*", "PI_*", "KILO_*", "GEMINI_*", "GOOGLE_*", "ANTIGRAVITY_*", "AWS_*", "AZURE_*",
        "OLLAMA_*", "LITELLM_*", "XAI_*", "GROQ_*",
    )

    # Names the wrapper must never forward: close spellings of allowed names,
    # host plumbing, and credentials for tools the relay does not run.
    NEVER_FORWARDED = (
        "GITHUB_SHA", "GITHUB_ACTIONS", "GITHUB_WORKSPACE", "GH_TOKEN_BACKUP", "GH_HOST",
        "GIT_SSH_COMMAND", "GIT_DIR", "GIT_CONFIG_GLOBAL", "META_SECRET", "CONTRIBUTOR_MODE_OLD",
        "SSH_AUTH_SOCK", "KUBECONFIG", "DOCKER_HOST", "NPM_TOKEN", "PYPI_TOKEN",
        "SLACK_TOKEN", "DATABASE_URL", "HIVELESS", "XHIVE_TOKEN",
    )

    def test_env_allow_list_forwards_every_family_and_nothing_else(self):
        # The allow-list decides which host variables reach the container, so
        # each case arm needs a representative: an arm dropped or narrowed by
        # mistake would silently stop forwarding a backend's credentials, and
        # an arm widened would leak host state. The patterns are read from the
        # template so a family added without a probe fails here.
        patterns = self.allow_list_patterns()
        self.assertEqual(sorted(patterns), sorted(self.ALLOWED_FAMILIES))
        probes = {}
        for pattern in patterns:
            if pattern.endswith("*"):
                self.assertNotIn("*", pattern[:-1], f"only a trailing glob is modelled: {pattern}")
                probes[pattern[:-1] + "PROBE"] = pattern
            else:
                probes[pattern] = pattern
        for name in self.NEVER_FORWARDED:
            self.assertNotIn(name, probes, f"{name} is in the allow list; pick another negative")

        for engine, flag in (("apptainer", None), ("docker", "-e")):
            with self.subTest(engine=engine):
                self.add_stub(engine)
                env = {"HIVE_CONTRIBUTE_RUNTIME": engine}
                env.update({name: f"value-of-{name}" for name in probes})
                env["CONTRIBUTOR_MODE"] = "headless"
                env.update({name: "must-not-leak" for name in self.NEVER_FORWARDED})
                proc = self.run_wrapper("relay", env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, stub_env = self.stub_record()
                if flag:
                    forwarded = {argv[i + 1] for i, a in enumerate(argv) if a == flag}
                    value_of = lambda n: n in forwarded and stub_env.get(n)  # noqa: E731
                else:
                    value_of = lambda n: self.forwarded(argv, stub_env, n)  # noqa: E731
                for name, pattern in probes.items():
                    self.assertEqual(value_of(name), env[name], f"{pattern} not forwarded via {name}")
                for name in self.NEVER_FORWARDED:
                    self.assertFalse(value_of(name), f"{name} must not be forwarded")
                    self.assertNotIn(f"APPTAINERENV_{name}", stub_env)
                self.assertNotIn("must-not-leak", " ".join(argv))

    def run_credential_helper(self, helper_value: str, env: dict) -> str:
        """Run the git credential helper body the way git would (leading '!' stripped)."""
        self.assertTrue(helper_value.startswith("!"), helper_value)
        proc = subprocess.run(
            ["bash", "-c", helper_value[1:]],
            env={"PATH": str(self.bindir), **env}, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_git_credential_helper_is_always_configured_and_reads_token_lazily(self):
        self.add_stub("docker")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("GH_TOKEN/GITHUB_TOKEN is not set", proc.stderr)
        self.assertIn("HIVE_CONTRIBUTE_MOUNT_SSH=1", proc.stderr)
        argv, _ = self.stub_record()
        forwarded = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertNotIn("GH_TOKEN", forwarded)
        self.assertIn("GIT_CONFIG_COUNT=1", forwarded, "helper is configured even without a host token")
        helper = next(n for n in forwarded if n.startswith("GIT_CONFIG_VALUE_0=")).split("=", 1)[1]

        self.assertEqual(self.run_credential_helper(helper, {}), "", "no token: helper stays silent")
        self.assertEqual(
            self.run_credential_helper(helper, {"GH_TOKEN": "tok-a"}),
            "username=x-access-token\npassword=tok-a\n",
        )
        self.assertEqual(
            self.run_credential_helper(helper, {"GITHUB_TOKEN": "tok-b"}),
            "username=x-access-token\npassword=tok-b\n",
            "falls back to GITHUB_TOKEN",
        )

    def test_no_git_auth_warning_is_suppressed_by_token_or_opt_in_mounts(self):
        self.add_stub("docker")
        for env in (
            {"GH_TOKEN": "t"},
            {"GITHUB_TOKEN": "t"},
            {"HIVE_CONTRIBUTE_MOUNT_SSH": "1"},
            {"HIVE_CONTRIBUTE_MOUNT_GH": "1"},
        ):
            proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "docker", **env})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("GH_TOKEN/GITHUB_TOKEN is not set", proc.stderr, env)
        for flag in ("--help", "--wrapper-version", "--wrapper-print-runtime"):
            proc = self.run_wrapper(flag, env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
            self.assertNotIn("GH_TOKEN/GITHUB_TOKEN is not set", proc.stderr, flag)

    def test_docker_hand_off_tail_is_image_then_relay_args(self):
        self.add_stub("docker")
        proc = self.run_wrapper("relay", "--flag", env={"HIVE_CONTRIBUTE_RUNTIME": "docker"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertEqual(argv[-3:], [self.args.image_ref, "relay", "--flag"])

    def test_docker_like_engines_drop_capabilities_and_forbid_privilege_gain(self):
        """Every docker-like path hands the engine cap-drop ALL and
        no-new-privileges, as hive's contributor compose does for this image."""
        for runtime, engine in (("docker", "docker"), ("podman", "podman"), ("gvisor", "docker")):
            with self.subTest(runtime=runtime):
                self.add_stub(engine)
                proc = self.run_wrapper("relay", env={"HIVE_CONTRIBUTE_RUNTIME": runtime})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, _ = self.stub_record()
                image_at = argv.index(self.args.image_ref)
                engine_flags = argv[:image_at]
                cap = engine_flags.index("--cap-drop")
                self.assertEqual(engine_flags[cap + 1], "ALL")
                sec = engine_flags.index("--security-opt")
                self.assertEqual(engine_flags[sec + 1], "no-new-privileges")
                self.assertNotIn("--privileged", engine_flags)
                self.assertNotIn("--cap-add", engine_flags)

    def test_gvisor_runtime_uses_docker_with_runsc(self):
        self.add_stub("docker")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertIn("--runtime=runsc", argv)

    def test_gvisor_runtime_picks_podman_when_docker_absent(self):
        self.add_stub("podman")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertIn("--runtime=runsc", argv)
        self.assertIn("HIVE_CONTAINER_RUNTIME=podman", argv)

    def test_gvisor_runtime_fails_when_neither_docker_nor_podman(self):
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertIn("needs docker or podman", proc.stderr)

    def test_print_runtime_gvisor_reports_docker_when_available(self):
        self.add_stub("docker")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "docker")

    def test_print_runtime_gvisor_reports_podman_when_docker_absent(self):
        self.add_stub("podman")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "podman")

    def test_print_runtime_gvisor_reports_none_when_neither_present(self):
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "gvisor"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.strip(), "none")

    def test_podman_runtime_selects_podman(self):
        self.add_stub("podman")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "podman"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertIn("HIVE_CONTAINER_RUNTIME=podman", argv)

    # Backend credential directories under $HOME that the wrapper binds when
    # present, and the container path each one lands on.
    BACKEND_DIRS = {
        ".claude": "/home/dev/.claude",
        ".claude.json": "/home/dev/.claude.json",
        ".copilot": "/home/dev/.copilot",
        ".codex": "/home/dev/.codex",
        ".config/goose": "/home/dev/.config/goose",
        ".config/muse": "/home/dev/.config/muse",
        ".bob": "/home/dev/.bob",
    }

    def mounts(self, argv, flag):
        return [argv[i + 1] for i, a in enumerate(argv) if a == flag]

    def test_backend_credential_dirs_are_bound_only_when_present(self):
        for engine, flag in (("apptainer", "--bind"), ("docker", "-v")):
            with self.subTest(engine=engine, present=False):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                binds = self.mounts(self.stub_record()[0], flag)
                for host in self.BACKEND_DIRS:
                    self.assertFalse(any(b.startswith(f"{self.home}/{host}:") for b in binds), (host, binds))

        for host in self.BACKEND_DIRS:
            target = self.home / host
            target.parent.mkdir(parents=True, exist_ok=True)
            if host.endswith(".json"):
                target.write_text("{}\n")
            else:
                target.mkdir()
        for engine, flag in (("apptainer", "--bind"), ("docker", "-v")):
            with self.subTest(engine=engine, present=True):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                binds = self.mounts(self.stub_record()[0], flag)
                for host, container in self.BACKEND_DIRS.items():
                    self.assertIn(f"{self.home}/{host}:{container}", binds)
                # Only ~/.gitconfig and the opt-in ~/.ssh are read-only; backend
                # CLIs write refresh tokens back to their directories.
                self.assertFalse(any(b.endswith(":ro") for b in binds), binds)

    def test_bind_sources_are_defined_once_not_per_runtime(self):
        """The bind set must live in one place, not one per runtime (#573).

        The apptainer and docker paths used to carry hand-duplicated copies
        of the mount list, so a bind added to one platform silently missed
        the other. Both now translate the single bind_specs list; counting
        each bind source in the wrapper source fails the moment a second
        copy (or a removal that leaves the other path's mount behind)
        reappears.
        """
        text = self.wrapper.read_text(encoding="utf-8")
        sources = [f'"$HOME/{host}"' for host in self.BACKEND_DIRS if host != ".codex"]
        sources += ['"$codex_home"', '"$HOME/.gitconfig"', '"$HOME/.config/gh"', '"$HOME/.ssh"']
        for source in sources:
            self.assertEqual(text.count(source), 1, f"{source} must appear exactly once in the wrapper")

    def test_gitconfig_mounts_at_system_path_not_home(self):
        (self.home / ".gitconfig").write_text("[user]\n")
        for engine, flag in (("apptainer", "--bind"), ("docker", "-v")):
            with self.subTest(engine=engine):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                binds = self.mounts(self.stub_record()[0], flag)
                self.assertIn(f"{self.home}/.gitconfig:/etc/gitconfig:ro", binds)
                self.assertFalse(any(":/home/dev/.gitconfig" in b for b in binds), binds)

    def test_codex_home_override_replaces_default_codex_bind(self):
        custom = self.tmp / "codex-profile"
        custom.mkdir()
        (self.home / ".codex").mkdir()
        for engine, flag in (("apptainer", "--bind"), ("docker", "-v")):
            with self.subTest(engine=engine):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine, "CODEX_HOME": str(custom)})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, env = self.stub_record()
                binds = self.mounts(argv, flag)
                self.assertIn(f"{custom}:/home/dev/.codex", binds)
                self.assertFalse(any(b.startswith(f"{self.home}/.codex:") for b in binds), binds)
                # The override is forwarded through the CODEX_* allow-list, so
                # inside the container it must name the bind target, not the
                # host path (which does not exist there).
                if engine == "apptainer":
                    self.assertEqual(self.forwarded(argv, env, "CODEX_HOME"), "/home/dev/.codex")
                else:
                    self.assertIn("CODEX_HOME", [argv[i + 1] for i, a in enumerate(argv) if a == "-e"])
                    self.assertEqual(env.get("CODEX_HOME"), "/home/dev/.codex")

        # Without an override nothing is forwarded: the container keeps the
        # codex default, which is where ~/.codex is bound.
        self.add_stub("apptainer")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, env = self.stub_record()
        self.assertIsNone(self.forwarded(argv, env, "CODEX_HOME"))
        self.assertIn(f"{self.home}/.codex:/home/dev/.codex", self.mounts(argv, "--bind"))

        # An override pointing at a directory that does not exist is skipped,
        # and the default ~/.codex is not silently used in its place.
        self.add_stub("apptainer")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", "CODEX_HOME": str(self.tmp / "absent")})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        binds = self.mounts(self.stub_record()[0], "--bind")
        self.assertFalse(any(":/home/dev/.codex" in b for b in binds), binds)

    def test_config_and_state_dir_overrides_are_created_and_bound(self):
        config = self.tmp / "profile" / "config"
        state = self.tmp / "profile" / "state"
        override = {
            "HIVE_CONTRIBUTOR_CONFIG_DIR": str(config),
            "HIVE_CONTRIBUTE_STATE_DIR": str(state),
        }
        expected = {
            f"{config}:/home/dev/.config/hive",
            f"{state}/home:/home/dev/.local/state/hive",
            f"{state}/metrics:/var/run/hive-metrics",
        }
        for engine, flag in (("apptainer", "--bind"), ("docker", "-v")):
            with self.subTest(engine=engine):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine, **override})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, env = self.stub_record()
                binds = self.mounts(argv, flag)
                self.assertTrue(expected <= set(binds), binds)
                self.assertFalse(any(b.startswith(f"{self.home}/.config/hive:") for b in binds), binds)
                self.assertFalse(any(b.startswith(f"{self.home}/.local/state/") for b in binds), binds)
                # The relay must see the container mount point, not the host path.
                if engine == "docker":
                    self.assertIn("HIVE_CONTRIBUTOR_CONFIG_DIR", [argv[i + 1] for i, a in enumerate(argv) if a == "-e"])
                    self.assertEqual(env.get("HIVE_CONTRIBUTOR_CONFIG_DIR"), "/home/dev/.config/hive")
                else:
                    self.assertEqual(self.forwarded(argv, env, "HIVE_CONTRIBUTOR_CONFIG_DIR"), "/home/dev/.config/hive")
        for created in (config, state / "home", state / "metrics"):
            self.assertTrue(created.is_dir(), created)
        self.assertFalse((self.home / ".config" / "hive").exists(), "default config dir must not be created")
        self.assertFalse((self.home / ".local").exists(), "default state dir must not be created")

        # Lima parks the forwarded-environment file in the overridden state dir
        # (the README says the override must be shared into the VM), not the default.
        self.add_lima_stub()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima", "GH_TOKEN": "t", **override})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertTrue(argv[6].startswith(f"{state}/lima-env."), argv[6])
        self.assertTrue(expected <= set(self.mounts(argv, "--bind")), argv)
        self.assertEqual(sorted(state.glob("lima-env.*")), [], "host must remove the token file")
        self.assertFalse((self.home / ".local").exists())

    def test_container_name_defaults_and_honours_override(self):
        for engine in ("docker", "podman"):
            with self.subTest(engine=engine, override=False):
                self.add_stub(engine)
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, _ = self.stub_record()
                self.assertEqual(argv[:4], ["run", "--rm", "-i", "--name"])
                self.assertNotIn("-t", argv)
                self.assertEqual(argv[4], "hive-contributor")
                self.assertIn("HIVE_CONTAINER_NAME=hive-contributor", argv)
            with self.subTest(engine=engine, override=True):
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": engine, "HIVE_CONTAINER_NAME": "relay-two"})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, _ = self.stub_record()
                self.assertEqual(argv[:5], ["run", "--rm", "-i", "--name", "relay-two"])
                self.assertEqual(argv.count("--name"), 1)
                self.assertIn("HIVE_CONTAINER_NAME=relay-two", argv)

    def test_container_name_reaches_headless_apptainer_and_lima(self):
        # The relay keys its container-vs-local mode on HIVE_CONTAINER_NAME, so
        # the headless hand-offs that never start an instance must still export
        # the resolved default, not only the interactive path that names one.
        self.add_stub("apptainer")
        for name in ("hive-contributor", "relay-two"):
            override = {} if name == "hive-contributor" else {"HIVE_CONTAINER_NAME": name}
            with self.subTest(runtime="apptainer", name=name):
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "apptainer", **override})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv, env = self.stub_record()
                self.assertEqual(self.forwarded(argv, env, "HIVE_CONTAINER_NAME"), name)
            with self.subTest(runtime="lima", name=name):
                self.add_lima_stub()
                proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima", **override})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                contents = Path(f"{self.stub_out}.env").read_text()
                self.assertIn(f"APPTAINERENV_HIVE_CONTAINER_NAME={name}\n", contents)

    # limactl stub: `list` always succeeds; `shell` snapshots the env file
    # (mode preserved) before the wrapper removes it on the host, then exits
    # with STUB_EXIT.
    LIMA_STUB = textwrap.dedent('''\
        #!/usr/bin/env bash
        out="$STUB_OUT"
        [ "${1:-}" = shell ] || exit 0
        : > "$out"
        printf 'ARGV:%s\\n' "$@" >> "$out"
        env | sed 's/^/ENV:/' | sort >> "$out"
        cp -p "$7" "$out.env"
        exit "${STUB_EXIT:-0}"
    ''')

    def add_lima_stub(self) -> None:
        path = self.bindir / "limactl"
        path.write_text(self.LIMA_STUB)
        path.chmod(0o755)

    def lima_env_files(self):
        return sorted((self.home / ".local/state/hive/contribute").glob("lima-env.*"))

    def test_lima_forwards_env_and_opt_in_mounts_like_apptainer(self):
        self.add_lima_stub()
        (self.home / ".config" / "gh").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        proc = self.run_wrapper(
            "relay", "--flag",
            env={
                "HIVE_CONTRIBUTE_RUNTIME": "lima",
                "HIVE_CONTRIBUTE_MOUNT_SSH": "1",
                "HIVE_CONTRIBUTE_MOUNT_GH": "1",
                "GH_TOKEN": "gh-token-value",
                "NOT_FORWARDED_SECRET": "must-not-leak",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertEqual(argv[:4], ["shell", "apptainer", "bash", "-c"])
        script, placeholder, env_file_arg = argv[4], argv[5], argv[6]
        self.assertIn('. "$1"', script)
        self.assertEqual(placeholder, "_")
        self.assertTrue(env_file_arg.startswith(f"{self.home}/.local/state/hive/contribute/lima-env."), env_file_arg)
        rest = argv[7:]
        self.assertEqual(rest[:5], ["run", "--pwd", "/home/dev", "--containall", "--writable-tmpfs"])
        self.assertEqual(rest[-3:], [f"docker://{self.args.image_ref}", "relay", "--flag"])
        binds = [rest[i + 1] for i, a in enumerate(rest) if a == "--bind"]
        self.assertIn(f"{self.tmp / 'workspace'}:/home/dev/workspace", binds)
        self.assertIn(f"{self.home}/.ssh:/home/dev/.ssh:ro", binds)
        self.assertIn(f"{self.home}/.config/gh:/home/dev/.config/gh", binds)

        joined = " ".join(argv)
        self.assertNotIn("gh-token-value", joined, "token values must stay out of argv")
        snapshot = Path(f"{self.stub_out}.env")
        self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o600)
        contents = snapshot.read_text()
        self.assertIn("APPTAINERENV_GH_TOKEN=gh-token-value", contents)
        self.assertIn("APPTAINERENV_HIVE_CONTAINER_RUNTIME=apptainer", contents)
        self.assertIn("APPTAINERENV_GIT_CONFIG_COUNT=1", contents)
        self.assertIn("APPTAINERENV_GIT_CONFIG_KEY_0=credential.https://github.com.helper", contents)
        self.assertNotIn("must-not-leak", contents)
        self.assertEqual(self.lima_env_files(), [], "host must remove the token file after limactl exits")

    def test_lima_removes_env_file_and_propagates_failure(self):
        self.add_lima_stub()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima", "GH_TOKEN": "t", "STUB_EXIT": "7"})
        self.assertEqual(proc.returncode, 7, proc.stderr)
        self.assertTrue(Path(f"{self.stub_out}.env").exists(), "env file must exist while limactl runs")
        self.assertEqual(self.lima_env_files(), [], "host must remove the token file even when limactl fails")

    def test_lima_create_hint_requires_writable_home(self):
        self.add_stub("limactl")
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima", "STUB_EXIT": "1"})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--mount-writable", proc.stderr)
        self.assertEqual(self.lima_env_files(), [])

    def test_lima_mounts_are_opt_in(self):
        self.add_lima_stub()
        (self.home / ".config" / "gh").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
        self.assertFalse(any("/.ssh" in b or "/.config/gh" in b for b in binds), binds)

    def test_lima_requires_limactl(self):
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima"})
        self.assertEqual(proc.returncode, 127)
        self.assertIn("limactl not found", proc.stderr)

    # macOS dispatch. The wrapper reads `uname -s` once, so swapping the
    # uname on PATH for a stub that reports Darwin drives the non-Linux
    # branches of `auto` and `--wrapper-print-runtime` without a Mac. Each
    # *_run function execs, so the first runtime found must be the only
    # one invoked; a stub left behind in STUB_OUT by a later runtime would
    # mean the fallthrough did not stop.

    def pretend_macos(self) -> None:
        uname = self.bindir / "uname"
        uname.unlink()
        uname.write_text("#!/usr/bin/env bash\necho Darwin\n")
        uname.chmod(0o755)

    def test_auto_on_macos_prefers_docker_over_podman_and_lima(self):
        self.pretend_macos()
        for engine in ("apptainer", "docker", "podman"):
            self.add_stub(engine)
        self.add_lima_stub()
        proc = self.run_wrapper("relay-arg")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertEqual(argv[0], "run")
        self.assertIn("HIVE_CONTAINER_RUNTIME=docker", argv)
        self.assertNotIn("HIVE_CONTAINER_RUNTIME=podman", argv)

    def test_auto_on_macos_falls_back_to_podman_when_docker_is_absent(self):
        self.pretend_macos()
        self.add_stub("apptainer")
        self.add_stub("podman")
        self.add_lima_stub()
        proc = self.run_wrapper()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertIn("HIVE_CONTAINER_RUNTIME=podman", argv)

    def test_auto_on_macos_falls_through_to_lima_when_no_oci_engine(self):
        self.pretend_macos()
        self.add_stub("apptainer")
        self.add_lima_stub()
        proc = self.run_wrapper("relay-arg", env={"GH_TOKEN": "t"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv, _ = self.stub_record()
        self.assertEqual(argv[:2], ["shell", "apptainer"])
        self.assertEqual(argv[-1], "relay-arg")
        self.assertEqual(self.lima_env_files(), [])

    def test_auto_on_macos_never_selects_native_apptainer(self):
        self.pretend_macos()
        self.add_stub("apptainer")
        proc = self.run_wrapper()
        self.assertEqual(proc.returncode, 127)
        self.assertIn("limactl not found", proc.stderr)
        self.assertFalse(self.stub_out.exists(), "apptainer must not run natively on macOS")

    def test_auto_on_macos_with_no_runtime_names_every_engine_it_looked_for(self):
        self.pretend_macos()
        proc = self.run_wrapper()
        self.assertEqual(proc.returncode, 127)
        self.assertIn("looked for docker, podman and limactl", proc.stderr)
        self.assertIn("limactl not found", proc.stderr)

    def test_explicit_lima_without_limactl_does_not_claim_a_runtime_search(self):
        self.pretend_macos()
        proc = self.run_wrapper(env={"HIVE_CONTRIBUTE_RUNTIME": "lima"})
        self.assertEqual(proc.returncode, 127)
        self.assertNotIn("looked for docker", proc.stderr)

    def test_print_runtime_on_macos_orders_docker_podman_lima_none(self):
        self.pretend_macos()
        self.add_stub("apptainer")
        expectations = [
            (("docker", "podman", "limactl"), 0, "docker"),
            (("podman", "limactl"), 0, "podman"),
            (("limactl",), 0, "lima"),
            ((), 1, "none"),
        ]
        for stubs, code, want in expectations:
            with self.subTest(stubs=stubs):
                for name in ("docker", "podman", "limactl"):
                    (self.bindir / name).unlink(missing_ok=True)
                for name in stubs:
                    self.add_stub(name)
                proc = self.run_wrapper("--wrapper-print-runtime")
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertEqual(proc.stdout.strip(), want)

    def test_print_runtime_on_macos_honours_explicit_lima_request(self):
        self.pretend_macos()
        self.add_stub("docker")
        self.add_stub("limactl")
        proc = self.run_wrapper("--wrapper-print-runtime", env={"HIVE_CONTRIBUTE_RUNTIME": "lima"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "lima")

    # Runtime dispatch contract. `--wrapper-print-runtime` promises to report
    # the engine the run path would exec (#126, #130). Rather than one test per
    # arm, enumerate every host × HIVE_CONTRIBUTE_RUNTIME × installed-engine
    # subset and check both paths against a single reference model, so any new
    # fallthrough (an explicit request silently landing on another engine) is
    # caught wherever it appears instead of only at the sites already tested.

    ENGINES = ("apptainer", "docker", "podman", "limactl", "nerdctl")
    # "nerdctl" is not a supported runtime: it must be rejected even when a
    # binary of that name is installed.
    RUNTIMES = ("auto", "apptainer", "docker", "podman", "gvisor", "lima", "nerdctl")
    SUPPORTED_RUNTIMES = ("auto", "apptainer", "docker", "podman", "gvisor", "lima")

    @classmethod
    def expected_engine(cls, host, requested, installed):
        """Engine the wrapper must hand off to, or None for 'nothing usable'."""
        if requested not in cls.SUPPORTED_RUNTIMES:
            return "rejected"
        if requested == "auto":
            if host == "linux":
                return "apptainer" if "apptainer" in installed else None
            for engine in ("docker", "podman"):
                if engine in installed:
                    return engine
            return "lima" if "limactl" in installed else None
        if requested == "gvisor":
            for engine in ("docker", "podman"):
                if engine in installed:
                    return engine
            return None
        if requested == "lima":
            return "lima" if "limactl" in installed else None
        return requested if requested in installed else None

    def add_name_stub(self, name: str) -> None:
        path = self.bindir / name
        path.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "${0##*/}" > "$STUB_OUT"\n')
        path.chmod(0o755)

    def install_only(self, installed) -> None:
        for name in self.ENGINES:
            (self.bindir / name).unlink(missing_ok=True)
        for name in installed:
            self.add_name_stub(name)

    def dispatch_cases(self):
        for host in ("linux", "darwin"):
            for requested in self.RUNTIMES:
                for bits in range(1 << len(self.ENGINES)):
                    installed = frozenset(e for i, e in enumerate(self.ENGINES) if bits >> i & 1)
                    yield host, requested, installed

    def test_print_runtime_matches_run_path_for_every_host_runtime_and_install_set(self):
        for host, requested, installed in self.dispatch_cases():
            with self.subTest(host=host, runtime=requested, installed=sorted(installed)):
                if host == "darwin":
                    self.pretend_macos()
                self.install_only(installed)
                self.stub_out.unlink(missing_ok=True)
                env = {"HIVE_CONTRIBUTE_RUNTIME": requested}
                want = self.expected_engine(host, requested, installed)

                proc = self.run_wrapper("--wrapper-print-runtime", env=env)
                if want == "rejected":
                    self.assertEqual((proc.returncode, proc.stdout.strip()), (2, ""), proc.stderr)
                    self.assertIn(f"unknown HIVE_CONTRIBUTE_RUNTIME={requested}", proc.stderr)
                elif host == "linux" and requested == "auto":
                    # Linux auto never probes: apptainer is the only choice.
                    self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "apptainer"))
                elif want is None:
                    self.assertEqual((proc.returncode, proc.stdout.strip()), (1, "none"), proc.stderr)
                else:
                    self.assertEqual((proc.returncode, proc.stdout.strip()), (0, want), proc.stderr)
                self.assertFalse(self.stub_out.exists(), "print-runtime must not exec an engine")

                proc = self.run_wrapper("relay-arg", env=env)
                if want == "rejected":
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn(f"unknown HIVE_CONTRIBUTE_RUNTIME={requested}", proc.stderr)
                    self.assertFalse(self.stub_out.exists(), "exec'd an engine for an unknown runtime")
                elif want is None:
                    self.assertEqual(proc.returncode, 127, proc.stderr)
                    self.assertFalse(self.stub_out.exists(), f"exec'd an engine despite none usable: {proc.stderr}")
                else:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    ran = self.stub_out.read_text().strip()
                    self.assertEqual(ran, "limactl" if want == "lima" else want)
            if host == "darwin":
                # pretend_macos replaced the uname symlink; restore for the next host.
                (self.bindir / "uname").unlink()
                os.symlink(shutil.which("uname"), self.bindir / "uname")


if __name__ == "__main__":
    unittest.main()
