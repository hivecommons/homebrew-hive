"""Run the Tap CI cask job's script against stub brew and ruby commands."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parent.parent


def cask_script():
    text = (ROOT / '.github' / 'workflows' / 'ci.yml').read_text()
    job = re.search(r'(?ms)^  cask:\n(.*?)(?=^  \S|\Z)', text).group(1)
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


if __name__ == '__main__':
    unittest.main()
