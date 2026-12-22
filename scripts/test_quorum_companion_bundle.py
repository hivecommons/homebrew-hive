"""Run the quorum-companion bundle validation (#502) against stub tools.

`brew fetch` proves the pinned archive downloads and matches its sha256, but
until #502 nothing ever installed the cask: a broken or repacked app bundle
that still matched the checksum shipped with every check green. The weekly
quorum-companion job and the Tap CI cask job now install the cask and run
scripts/validate-quorum-companion-bundle.sh on the installed bundle. These
tests run the validator against stub `file` and `codesign` commands, and run
both workflows' install steps against a stub `brew` and a stub validator, so
a step that silently stops installing or validating fails here.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parent.parent
VALIDATOR = ROOT / 'scripts' / 'validate-quorum-companion-bundle.sh'
WORKFLOWS = ROOT / '.github' / 'workflows'
INSTALL_STEP = 'Install and validate the app bundle'
APP_PATH = '/Applications/Quorum Companion.app'


def make_app(root: Path) -> Path:
    """A stand-in installed bundle with both bundled executables."""
    macos = root / 'Quorum Companion.app' / 'Contents' / 'MacOS'
    macos.mkdir(parents=True)
    for name in ('quorum-companion', 'quorum-capture'):
        exe = macos / name
        exe.write_text('#!/bin/sh\n')
        exe.chmod(0o755)
    return root / 'Quorum Companion.app'


def install_step(workflow: str) -> str:
    """The install step's script, pulled out of the workflow YAML."""
    text = (WORKFLOWS / workflow).read_text()
    match = re.search(
        rf"- name: {re.escape(INSTALL_STEP)}\n(.*?)        run: \|\n(.*?)(?=\n      - name: |\n  \w|\Z)",
        text,
        re.S,
    )
    if not match:
        raise AssertionError(f"step {INSTALL_STEP!r} with a `run: |` block not found in {workflow}")
    return textwrap.dedent(match.group(2))


class ValidatorTests(unittest.TestCase):
    """scripts/validate-quorum-companion-bundle.sh against stub file/codesign."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='qc-bundle-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.app = make_app(self.tmp)
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        # `file` answers from $FILE_INFO so each test picks the architecture.
        file_stub = self.bin / 'file'
        file_stub.write_text('#!/usr/bin/env bash\necho "$FILE_INFO"\n')
        file_stub.chmod(0o755)
        codesign_stub = self.bin / 'codesign'
        codesign_stub.write_text(
            '#!/usr/bin/env bash\necho "codesign $*" >> "$CALLS"\nexit "$CODESIGN_STATUS"\n'
        )
        codesign_stub.chmod(0o755)
        self.calls = self.tmp / 'calls'

    def run_validator(self, app=None, file_info='Mach-O 64-bit executable arm64', codesign_status=0):
        env = dict(
            os.environ,
            PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
            FILE_INFO=file_info,
            CODESIGN_STATUS=str(codesign_status),
            CALLS=str(self.calls),
        )
        return subprocess.run(
            ['bash', str(VALIDATOR), str(app or self.app)],
            env=env, capture_output=True, text=True,
        )

    def codesign_calls(self) -> list[str]:
        if not self.calls.exists():
            return []
        return [line for line in self.calls.read_text().splitlines() if line.startswith('codesign')]

    def test_valid_bundle_passes(self):
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.codesign_calls(), [f'codesign --verify {self.app}'])

    def test_missing_app_bundle_fails(self):
        result = self.run_validator(app=self.tmp / 'nope.app')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.codesign_calls(), [])

    def test_missing_main_executable_fails(self):
        (self.app / 'Contents' / 'MacOS' / 'quorum-companion').unlink()
        result = self.run_validator()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.codesign_calls(), [])

    def test_x86_binary_fails_without_verifying_the_signature(self):
        result = self.run_validator(file_info='Mach-O 64-bit executable x86_64')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not an arm64 Mach-O', result.stderr)
        self.assertEqual(self.codesign_calls(), [])

    def test_non_macho_payload_fails(self):
        result = self.run_validator(file_info='Zip archive data')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.codesign_calls(), [])

    def test_broken_signature_fails(self):
        result = self.run_validator(codesign_status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.codesign_calls(), [f'codesign --verify {self.app}'])

    def test_requires_the_app_path_argument(self):
        env = dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}')
        result = subprocess.run(['bash', str(VALIDATOR)], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


class InstallStepTests(unittest.TestCase):
    """Both workflows' install step, run against a stub brew and validator."""

    def run_step(self, workflow: str):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bin_dir = root / 'bin'
            (root / 'scripts').mkdir()
            bin_dir.mkdir()
            calls = root / 'calls'
            stub = textwrap.dedent('''\
                #!/usr/bin/env bash
                echo "$(basename "$0") $*" >> "$CALLS"
                ''')
            for tool in ('brew',):
                path = bin_dir / tool
                path.write_text(stub)
                path.chmod(0o755)
            validator = root / 'scripts' / 'validate-quorum-companion-bundle.sh'
            validator.write_text(stub)
            validator.chmod(0o755)
            env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}', CALLS=str(calls))
            result = subprocess.run(
                ['bash', '-c', install_step(workflow)], cwd=root, env=env,
                capture_output=True, text=True,
            )
            lines = calls.read_text().splitlines() if calls.exists() else []
            return result, lines

    def test_installs_the_cask_and_validates_the_bundle(self):
        for workflow in ('quorum-companion.yml', 'ci.yml'):
            with self.subTest(workflow=workflow):
                result, calls = self.run_step(workflow)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('brew install --cask hivecommons/hive/quorum-companion', calls)
                self.assertIn(
                    f'validate-quorum-companion-bundle.sh {APP_PATH}',
                    calls,
                )

    def test_ci_step_only_runs_when_the_cask_exists(self):
        """The Tap CI cask job is generic; the install step must stay optional."""
        step = re.search(
            rf"- name: {re.escape(INSTALL_STEP)}\n\s+if: (.+)\n", (WORKFLOWS / 'ci.yml').read_text()
        )
        self.assertIsNotNone(step, 'the ci.yml install step needs an if: guard')
        self.assertIn("hashFiles('Casks/quorum-companion.rb') != ''", step.group(1))

    def test_quorum_companion_step_runs_after_the_fetch(self):
        """The weekly job must validate the same archive the fetch verified."""
        text = (WORKFLOWS / 'quorum-companion.yml').read_text()
        self.assertLess(
            text.index('brew fetch --cask --force'),
            text.index(INSTALL_STEP),
        )


if __name__ == '__main__':
    unittest.main()
