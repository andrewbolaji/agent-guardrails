"""Exercise the shell runner with a fake Codex binary and independent output streams."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / "codex" / "test-codex-rules.sh"
STUB = """#!/bin/sh
while [ "$1" != -- ]; do shift; done
shift
echo 'fixture diagnostic on stderr' >&2
case "$*" in
    'git push'*|'gh pr merge'*|*' deploy'*|'supabase db push'*|'asc review submit'*|'fastlane deliver'*|'rm -rf'*) decision=prompt ;;
    *) decision=allow ;;
esac
printf '{"decision":"%s"}\\n' "$decision"
exit "${STUB_STATUS:-0}"
"""


class CodexRuleRunner(unittest.TestCase):
    def run_runner(self, status):
        with tempfile.TemporaryDirectory() as temp:
            stub = Path(temp) / "codex"
            stub.write_text(STUB)
            stub.chmod(0o700)
            env = dict(os.environ, PATH=os.pathsep.join((temp, str(Path(sys.executable).parent),
                                                       os.environ["PATH"])), STUB_STATUS=str(status))
            return subprocess.run(["sh", str(RUNNER)], env=env, capture_output=True, text=True)

    def test_parses_stdout_with_stderr_diagnostic(self):
        run = self.run_runner(0)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.count("PASS "), 16)
        self.assertIn("fixture diagnostic on stderr", run.stderr)

    def test_cli_error_is_reported_even_if_stdout_is_valid_json(self):
        run = self.run_runner(7)
        self.assertEqual(run.returncode, 1)
        self.assertIn("exit 7", run.stdout + run.stderr)
        self.assertIn("fixture diagnostic on stderr", run.stderr)
        self.assertNotIn("PASS ", run.stdout)
