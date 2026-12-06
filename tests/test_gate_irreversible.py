"""End-to-end tests for hooks/gate-irreversible.py.

Each case runs the hook exactly as Claude Code does (a fresh `python3 -I -S` process with the JSON
event on stdin), inside a throwaway HOME and a fake repo, so the real escalation log is never touched.

Run: python3 -m unittest discover -s tests -v
"""
import importlib.util, json, os, resource, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "gate-irreversible.py")
DENY = "regulator.example"

ALLOW = [
    "ls -la", "git status", "git diff main", "git push origin feature-x",
    "git push --force-with-lease origin feature-x", "git push", 'git commit -m "git push origin main"',
    "gh pr view 12", "gh pr create --title x", "vercel deploy", "vercel ls", "firebase emulators:start",
    "supabase db diff", "netlify status", "asc apps list", "rm -rf /tmp/foo", "rm -rf node_modules",
    "rm file.txt", "rm -rf /private/tmp/agent/scratchpad/out", 'psql -c "select 1"', "echo DROP TABLE users",
]
ASK = [
    "git push origin main", "git push origin HEAD:master", "git push --force origin feature-x", "git push -f",
    "git push origin +feature-x", "git push --force-with-lease origin main",
    "git -C /x push --delete origin feature-x", "cd x && git push origin main",
    "bash -c 'git push origin main'", "FOO=1 nohup sh -c 'git push origin main'", "gh pr merge 12 --squash",
    "gh repo delete me/x", "vercel deploy --prod", "vercel promote dpl_1", "firebase deploy --only functions",
    "supabase db push", "supabase functions deploy foo", "scripts/deploy-supabase.sh prod",
    "netlify deploy --prod", "wrangler deploy", "asc review submit --app 1", "asc versions submit 3",
    "eas submit -p ios", "fastlane deliver", "fastlane supply --track production",
    "rm -rf /home/user/projects/app", "rm -r $DIR", "rm --recursive /srv/data",
    'psql -c "DROP TABLE users"', 'supabase db query "truncate jobs"', "supabase db reset --linked",
]
MCP_ALLOW = ["mcp__x__list_messages", "mcp__gmail__get_message", "mcp__gmail__create_draft", "mcp__x__get_post",
             "mcp__x__search_posts"]
MCP_ASK = ["mcp__gmail__send_message", "mcp__gmail__reply", "mcp__gmail__forward", "mcp__x__publish_page",
           "mcp__x__create_post", "mcp__x__delete_file", "mcp__drive__share_file"]
PROTECTED = "# test\nsupabase/migrations/**\n.env*\n*.p8\n*.keystore\ngoogle-services.json\n!.env.example\n"
EDIT_ALLOW = [("src/app.ts", "Edit"), (".env.example", "Write"), ("docs/migrations.md", "Edit")]
EDIT_ASK = [("supabase/migrations/001_init.sql", "Edit"), (".env", "Write"), (".env.production", "Edit"),
            ("ios/AuthKey_AB12.p8", "Write"), ("android/app/google-services.json", "MultiEdit"),
            ("release.keystore", "Edit")]


def load_core():
    spec = importlib.util.spec_from_file_location("gate_core", os.path.join(ROOT, "hooks", "gate_core.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class HookProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.env = dict(os.environ, HOME=cls.tmp, GATE_DENY_DOMAINS=DENY)
        cls.env.pop("GATE_LOG", None)
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(os.path.join(cls.repo, ".git"))
        os.makedirs(os.path.join(cls.repo, "supabase", "migrations"))
        with open(os.path.join(cls.repo, ".git", "HEAD"), "w") as f:
            f.write("ref: refs/heads/feature-x\n")
        with open(os.path.join(cls.repo, ".agent-protected-paths"), "w") as f:
            f.write(PROTECTED)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_hook(self, event, raw=None, deny_domains=DENY):
        r = subprocess.run([sys.executable, "-I", "-S", HOOK], input=raw if raw is not None else json.dumps(event),
                           capture_output=True, text=True, env=dict(self.env, GATE_DENY_DOMAINS=deny_domains))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def decision(self, event, deny_domains=DENY):
        out = self.run_hook(event, deny_domains=deny_domains).stdout.strip()
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None

    def bash(self, cmd, cwd=None):
        return {"tool_name": "Bash", "cwd": cwd or self.repo, "tool_input": {"command": cmd}}

    def test_read_only_and_safe_commands_pass_silently(self):
        for cmd in ALLOW:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.decision(self.bash(cmd)))

    def test_irreversible_commands_ask(self):
        for cmd in ASK:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision(self.bash(cmd)), "ask")

    def test_bare_push_from_main_asks(self):
        main_repo = os.path.join(self.tmp, "main-repo")
        os.makedirs(os.path.join(main_repo, ".git"), exist_ok=True)
        with open(os.path.join(main_repo, ".git", "HEAD"), "w") as f:
            f.write("ref: refs/heads/main\n")
        self.assertEqual(self.decision(self.bash("git push", cwd=main_repo)), "ask")
        self.assertIsNone(self.decision(self.bash("git push origin feature-y", cwd=main_repo)))

    def test_bare_push_uses_git_c_target_and_prompts_if_unknown(self):
        main_repo = os.path.join(self.tmp, "main-target")
        os.makedirs(os.path.join(main_repo, ".git"), exist_ok=True)
        with open(os.path.join(main_repo, ".git", "HEAD"), "w") as f:
            f.write("ref: refs/heads/main\n")
        for cwd, cmd, decision in (
            (self.repo, "git -C ../main-target push", "ask"),
            (main_repo, "git -C ../repo push origin HEAD", None),
            (self.repo, "git -C .. -C main-target push", "ask"),
            (self.repo, "git -C missing push", "ask"),
            (self.repo, "cd ../main-target && git push", "ask"),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision(self.bash(cmd, cwd=cwd)), decision)

    def test_mcp_tools_judged_by_verb(self):
        for tool in MCP_ALLOW:
            with self.subTest(tool=tool):
                self.assertIsNone(self.decision({"tool_name": tool, "cwd": self.repo, "tool_input": {}}))
        for tool in MCP_ASK:
            with self.subTest(tool=tool):
                self.assertEqual(self.decision({"tool_name": tool, "cwd": self.repo, "tool_input": {}}, deny_domains=""), "ask")

    def test_deny_listed_recipient_is_denied(self):
        ev = {"tool_name": "mcp__gmail__send_message", "cwd": self.repo, "tool_input": {"to": f"desk@{DENY}"}}
        self.assertEqual(self.decision(ev), "deny")
        ev["tool_input"]["to"] = "friend@example.com"
        self.assertEqual(self.decision(ev), "ask")

    def test_hard_deny_requires_known_recipients(self):
        for verb, args, decision in (
            ("send_message", {"to": ["Safe Name <friend@example.com>"], "cc": []}, "ask"),
            ("send_message", {"to": ["friend@example.com"], "bcc": [f"a@sub.{DENY}"]}, "deny"),
            ("send_message", {"draft_id": "D1", "body": "friend@example.com"}, "deny"),
            ("send_message", {"to": ["friend@example.com", "unknown"]}, "deny"),
            ("send_message", {"to": [{"email": "friend@example.com", "id": "contact1"}]}, "deny"),
            ("send_message", {"to": [{"address": "friend@example.com", "email": f"desk@{DENY}"}]}, "deny"),
            ("reply", {"thread_id": "T1"}, "deny"),
            ("reply", {"message_id": "M1", "to": "friend@example.com"}, "deny"),
            ("reply", {"replyAll": True, "to": "friend@example.com"}, "deny"),
            ("forward", {"message_id": "M2", "to": f"desk@{DENY}"}, "deny"),
            ("forward", {"message_id": "M2"}, "deny"),
            ("forward", {"to": "friend@example.com"}, "ask"),
            ("send_message", {"to": f"friend@{DENY}.example.com"}, "ask"),
        ):
            with self.subTest(verb=verb, args=args):
                ev = {"tool_name": f"mcp__mail__{verb}", "cwd": self.repo, "tool_input": args}
                self.assertEqual(self.decision(ev), decision)

    def test_protected_paths(self):
        for rel, tool in EDIT_ALLOW:
            with self.subTest(path=rel):
                ev = {"tool_name": tool, "cwd": self.repo, "tool_input": {"file_path": os.path.join(self.repo, rel)}}
                self.assertIsNone(self.decision(ev))
        for rel, tool in EDIT_ASK:
            with self.subTest(path=rel):
                ev = {"tool_name": tool, "cwd": self.repo, "tool_input": {"file_path": os.path.join(self.repo, rel)}}
                self.assertEqual(self.decision(ev), "ask")
        read = {"tool_name": "Read", "cwd": self.repo, "tool_input": {"file_path": os.path.join(self.repo, ".env")}}
        self.assertIsNone(self.decision(read), "reads are never gated")

    def test_fails_open_on_garbage_input(self):
        r = self.run_hook(None, raw="not json")
        self.assertEqual(r.stdout, "")
        self.assertIn("fail-open", r.stderr)

    def test_log_redacts_secrets(self):
        self.run_hook(self.bash("git push origin main --token=abc123SECRET"))
        with open(os.path.join(self.tmp, ".claude", "gate-log.jsonl")) as f:
            rows = [json.loads(line) for line in f]
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["category"], "git-push-main")
        self.assertNotIn("abc123SECRET", json.dumps(rows))

    def test_speed_budget(self):
        """The hook runs on every tool call, so it must stay cheap: median under +100 ms CPU over a bare start."""
        def cpu(args, inp=""):
            a = resource.getrusage(resource.RUSAGE_CHILDREN)
            subprocess.run(args, input=inp, capture_output=True, text=True, env=self.env)
            b = resource.getrusage(resource.RUSAGE_CHILDREN)
            return (b.ru_utime + b.ru_stime - a.ru_utime - a.ru_stime) * 1000

        if os.getloadavg()[0] > 20:
            self.skipTest("machine too busy for a meaningful timing")
        bare = min(cpu([sys.executable, "-I", "-S", "-c", "pass"]) for _ in range(10))
        times = sorted(cpu([sys.executable, "-I", "-S", HOOK], json.dumps(self.bash(c))) for c in ASK[:15] + ALLOW[:15])
        median = times[len(times) // 2]
        self.assertLess(median - bare, 100, f"median {median:.0f} ms CPU vs {bare:.0f} ms bare interpreter")


class CoreUnits(unittest.TestCase):
    core = load_core()

    def test_segments_split_operators_and_strip_wrappers(self):
        segs = self.core.segments("cd app && FOO=1 sudo nohup git push origin main; echo 'a && b'")
        self.assertEqual(segs, [["cd", "app"], ["git", "push", "origin", "main"], ["echo", "a && b"]])

    def test_segments_recurse_into_sh_c(self):
        self.assertIn(["rm", "-rf", "/srv"], self.core.segments("zsh -c 'ls && rm -rf /srv'"))

    def test_segments_survive_unbalanced_quotes(self):
        self.assertTrue(self.core.segments("git push origin main 'oops"))

    def test_glob_semantics(self):
        g = self.core.glob_to_re
        self.assertTrue(g("*.p8").match("ios/keys/AuthKey.p8"))
        self.assertTrue(g("/secrets/").match("secrets/a.txt"))
        self.assertFalse(g("/secrets/").match("app/secrets/a.txt"))
        self.assertTrue(g("db/**/seed.sql").match("db/seed.sql"))
        self.assertTrue(g("db/**/seed.sql").match("db/a/b/seed.sql"))
        self.assertFalse(g("?.txt").match("ab.txt"))

    def test_redact_common_secret_shapes(self):
        # Fake values, assembled at runtime so secret scanners do not flag this file.
        fakes = ("sk-" + "ant-" + "x" * 16, "ghp" + "_" + "x" * 16, "AKIA" + "X" * 16,
                 "Bearer abc.def", "password=" + "hunter2", "https://user:" + "pw@host/db")
        for secret in fakes:
            with self.subTest(secret=secret):
                self.assertIn("[redacted]", self.core.redact(f"cmd {secret} tail"))


if __name__ == "__main__":
    unittest.main()
