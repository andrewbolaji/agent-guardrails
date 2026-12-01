"""Tests for hooks/gate-agent-start.py (the budget gate) and hooks/usage-check.py.

Run: python3 -m unittest discover -s tests -v
"""
import importlib.util, json, os, subprocess, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "gate-agent-start.py")
USAGE = os.path.join(ROOT, "hooks", "usage-check.py")

spec = importlib.util.spec_from_file_location("gate_agent_start", HOOK)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

OK = {"model": "sonnet", "effort": "medium", "description": "summarize logs"}
CX = "nohup nice -n 15 codex --search exec -m MODEL -c model_reasoning_effort=medium -C DIR - < BRIEF > LOG &"


class BudgetGate(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        g.STAMP = os.path.join(self.dir, "usage.json")
        self.stamp()

    def stamp(self, age=0, **kw):
        s = dict(claude_week=28, claude_5h=35, codex_week=40, ts=time.time() - age)
        s.update(kw)
        with open(g.STAMP, "w") as f:
            json.dump(s, f)

    def problems(self, tool, inp):
        return g.check(tool, inp)[0]

    def test_well_formed_starts_pass(self):
        self.assertEqual(self.problems("Agent", OK), [])
        self.assertEqual(self.problems("Bash", {"command": CX}), [])

    def test_agent_needs_model_and_effort(self):
        self.assertTrue(self.problems("Agent", {**OK, "model": None}))
        self.assertTrue(self.problems("Agent", {**OK, "effort": None}))
        self.assertEqual(self.problems("Agent", {"subagent_type": "fork"}), [], "forks inherit model and effort")

    def test_codex_needs_model_and_effort(self):
        self.assertTrue(self.problems("Bash", {"command": CX.replace("-c model_reasoning_effort=medium ", "")}))
        self.assertTrue(self.problems("Bash", {"command": CX.replace("-m MODEL ", "")}))

    def test_stale_or_missing_reading_blocks(self):
        self.stamp(age=4 * 3600)
        self.assertTrue(self.problems("Agent", OK))
        self.assertTrue(self.problems("Bash", {"command": CX}))
        os.unlink(g.STAMP)
        self.assertTrue(self.problems("Agent", OK))

    def test_over_cap_needs_quoted_approval(self):
        self.stamp(codex_week=96)
        self.assertTrue(self.problems("Bash", {"command": CX}))
        self.assertEqual(self.problems("Agent", OK), [], "codex budget does not block Claude agents")
        self.assertEqual(self.problems("Bash", {"command": 'AGENT_START_OK="owner said yes at 14:02" ' + CX}), [])
        self.stamp(claude_week=92)
        self.assertTrue(self.problems("Agent", OK))
        self.assertEqual(self.problems("Agent", {**OK, "prompt": "AGENT_START_OK=yes ..."}), [])

    def test_partial_reading_is_flagged(self):
        with open(g.STAMP, "w") as f:
            json.dump({"codex_week": 10, "ts": time.time()}, f)
        self.assertTrue(any("missing" in p for p in self.problems("Agent", OK)))

    def test_mentions_are_not_starts(self):
        for c in ("ls", "grep 'codex exec' notes.md", "cat codex-exec.md", "codex --version"):
            with self.subTest(cmd=c):
                self.assertEqual(g.check("Bash", {"command": c}), ([], None))
        self.assertEqual(g.check("Agent", {"subagent_type": "web-fetch"}), ([], None))

    def test_plain_codex_forms_are_starts(self):
        for c in ("codex exec hi", "cd x && codex exec hi", "(codex exec hi)", "env A=1 codex exec hi"):
            with self.subTest(cmd=c):
                self.assertIsNotNone(g.check("Bash", {"command": c})[1])


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = dict(os.environ, HOME=self.dir, USAGE_STAMP=os.path.join(self.dir, "u.json"),
                        AGENT_START_LOG=os.path.join(self.dir, "starts.jsonl"))

    def hook(self, event, raw=None):
        r = subprocess.run([sys.executable, "-I", "-S", HOOK], input=raw if raw is not None else json.dumps(event),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_denies_then_allows_after_usage_reading(self):
        ev = {"tool_name": "Agent", "tool_input": OK}
        out = json.loads(self.hook(ev).stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("usage", out["permissionDecisionReason"])
        subprocess.run([sys.executable, USAGE, "--claude-week", "20", "--claude-5h", "10"], env=self.env,
                       check=True, capture_output=True)
        self.assertEqual(self.hook(ev).stdout, "")
        with open(self.env["AGENT_START_LOG"]) as f:
            row = json.loads(f.readline())
        self.assertEqual((row["model"], row["effort"], row["kind"]), ("sonnet", "medium", "claude"))

    def test_usage_check_requires_a_reading(self):
        r = subprocess.run([sys.executable, USAGE], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)

    def test_fails_open(self):
        r = self.hook(None, raw="{broken")
        self.assertEqual(r.stdout, "")
        self.assertIn("fail-open", r.stderr)


if __name__ == "__main__":
    unittest.main()
