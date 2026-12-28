"""Run the Tap CI cask job's scripts against stub brew and ruby commands."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parent.parent


def cask_job():
    text = (ROOT / '.github' / 'workflows' / 'ci.yml').read_text()
    return re.search(r'(?ms)^  cask:\n(.*?)(?=^  \S|\Z)', text).group(1)


def cask_script(step=''):
    """Return the first `run: |` script at or after the named step."""
    job = cask_job()
    if step:
        job = job[job.index(f'- name: {step}\n'):]
    # [^\n]* not .* : with re.S a greedy .* would run past the step's last
    # line and swallow every later `run: |` step in the job (#502).
    script = re.search(r'(?m)^        run: \|\n((?:^          [^\n]*\n|^[ \t]*\n)+)', job).group(1)
    return textwrap.dedent(script)


class CaskJobTests(unittest.TestCase):
    def run_job(self, casks, fail_fetch=''):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'Casks').mkdir()
            for name in casks:
                (root / 'Casks' / f'{name}.rb').write_text(f'cask "{name}" do\nend\n')
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            calls = root / 'calls'
            stub = textwrap.dedent('''\
                #!/usr/bin/env bash
                echo "$(basename "$0") $*" >> "$CALLS"
                if [ "$(basename "$0")" = brew ] && [ "$1" = fetch ] && [ -n "$FAIL_FETCH" ] \\
                    && [ "${@: -1}" = "$FAIL_FETCH" ]; then
                  exit 1
                fi
                ''')
            for tool in ('brew', 'ruby'):
                (bin_dir / tool).write_text(stub)
                (bin_dir / tool).chmod(0o755)
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}',
                       CALLS=str(calls), FAIL_FETCH=fail_fetch)
            result = subprocess.run(['bash', '-c', cask_script()], cwd=root, env=env,
                                    capture_output=True, text=True)
            lines = calls.read_text().splitlines() if calls.exists() else []
            return result, lines

    def test_fetches_every_cask_so_pinned_sha256_is_verified(self):
        # audit --cask without --online never downloads the archive, so only
        # brew fetch compares it with the pinned sha256 (#406).
        result, calls = self.run_job(['alpha', 'beta'])
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ('alpha', 'beta'):
            self.assertIn(f'brew audit --cask --strict hivecommons/hive/{name}', calls)
            self.assertIn(f'brew fetch --cask hivecommons/hive/{name}', calls)

    def test_checksum_mismatch_fails_the_job(self):
        result, calls = self.run_job(['alpha', 'beta'], fail_fetch='hivecommons/hive/alpha')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('brew audit --cask --strict hivecommons/hive/beta', calls)

    def test_macos_job_installs_tests_and_dry_runs_contribute(self):
        self.assertIn('runs-on: macos-latest', cask_job())
        script = cask_script('Install and test contribute formula on macOS')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            calls = root / 'calls'
            (bin_dir / 'brew').write_text(textwrap.dedent('''\
                #!/usr/bin/env bash
                if [ "$1" = --prefix ]; then echo "$PREFIX"; exit 0; fi
                echo "brew $*" >> "$CALLS"
                '''))
            (bin_dir / 'brew').chmod(0o755)
            (bin_dir / 'hive-contribute').write_text(
                'echo "$HIVE_CONTRIBUTE_RUNTIME $HIVE_WORKSPACE_DIR $*" >> "$CALLS"\n')
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}',
                       CALLS=str(calls), PREFIX=str(root), RUNNER_TEMP=str(root))
            result = subprocess.run(['bash', '-c', script], cwd=root, env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls.read_text().splitlines(), [
                'brew install --build-from-source hivecommons/hive/contribute',
                'brew test hivecommons/hive/contribute',
                f'auto {root}/ws --wrapper-dry-run',
                f'lima {root}/ws --wrapper-dry-run',
            ])

    def test_rollback_runbook_routes_a_red_contribute_step(self):
        # The cask job also installs contribute, so a red job is not by itself
        # a bad cask: the runbook must name the step that says which it is.
        name = 'Install and test contribute formula on macOS'
        self.assertIn(f'- name: {name}\n', cask_job())
        runbook = ' '.join((ROOT / 'runbooks' / 'rollback.md').read_text().split())
        contribute, cask = runbook.split('## Rolling back `quorum-companion`')
        self.assertIn(name, contribute.split('## Why a plain upstream rollback')[0])
        self.assertIn(name, cask)


if __name__ == '__main__':
    unittest.main()
