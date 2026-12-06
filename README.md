# agent-guardrails

[![CI](https://github.com/andrewbolaji/agent-guardrails/actions/workflows/ci.yml/badge.svg)](https://github.com/andrewbolaji/agent-guardrails/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Guardrails for AI coding agents that run with real permissions. Two small hooks for
[Claude Code](https://docs.claude.com/en/docs/claude-code/hooks), plus matching rules for the Codex CLI,
that make an agent stop and ask a human before it does something that cannot be undone, and stop it
from spending a model budget without a recent reading of how much is left.

I run Claude Code and Codex side by side on several production apps (Flutter, React, Supabase, Firebase),
often in autonomous modes. Instructions in a prompt are advice; an agent that is 40 steps into a task
can forget them. These hooks move the rules that must always hold out of prose and into code that runs
on every tool call.

## What it does

| Hook | Runs on | Decision | Catches |
|---|---|---|---|
| `gate-irreversible.py` | every Bash, Edit/Write and MCP tool call | `ask` (or `deny`) | push to main or force push, `gh pr merge`, production deploys (Vercel, Firebase, Supabase, Netlify, Cloudflare), App Store and Play submissions, `rm -r` outside scratch space, `DROP`/`TRUNCATE`, MCP tools that send, publish, share or delete, edits to files in `.agent-protected-paths` |
| `gate-agent-start.py` | every sub-agent start (Agent, Task, Workflow, `codex exec`) | `deny` until fixed | no model chosen, no effort level chosen, a missing or stale reading for any required meter, budget over 90% without a quoted human approval |
| `codex/irreversible-gate.rules` | Codex CLI commands | `prompt` | the same irreversible commands, within the limits of Codex prefix rules |

Everything else passes silently, so the human only sees the prompts that matter.

```text
$ echo '{"tool_name":"Bash","cwd":".","tool_input":{"command":"cd app && git push --force origin feat"}}' \
    | python3 -I -S hooks/gate-irreversible.py
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
 "permissionDecisionReason": "Gate (git-force-push): git push --force overwrites remote history. Approve only if you meant this."}}
```

## Design decisions

- **Parse the shell, do not grep it.** Commands are tokenized with `shlex`, split on `&&`, `;`, `|` and
  subshells, stripped of wrappers (`sudo`, `env`, `nohup`, `FOO=1`) and followed into `bash -c '...'`.
  So `cd x && nohup sh -c 'git push origin main'` is caught, while `git commit -m "git push origin main"`
  is not a false alarm.
- **Branch-aware git rules.** A bare `git push` asks from `main` or `master` and when the target branch
  cannot be established. The hook follows Git's `-C` options in order and reads the target's `.git/HEAD`
  (worktrees included) without spawning Git. A preceding shell directory change leaves the target
  uncertain unless Git gets an absolute directory.
- **Fail open, loudly.** A hook that crashes on every call would lock the human out of their own
  session. Any exception prints a warning to stderr and allows the action. Tests cover this path.
- **Fast enough to run on every call.** Most calls are decided by a substring pre-filter before `re`
  or `shlex` is imported, and the entry point is a stub so the logic loads from cached bytecode. A test
  holds the median cost under 100 ms of CPU over a bare interpreter start.
- **MCP tools judged by verb.** Tool names such as `gmail__send_message` or `drive__share_file` are split
  into words; read verbs pass, send/publish/share/delete verbs ask. New MCP servers are covered without
  a rule per tool. With `GATE_DENY_DOMAINS` configured, sends, replies and forwards are denied for listed
  domains and their subdomains. They are also denied when the hook cannot read a complete set of
  explicit recipient addresses, including `to`, `cc` and `bcc`. A tool call that resolves recipients
  from a draft, message or thread ID is denied even if it also supplies an address. The hook has no
  access to provider-side recipient lookups. Explicit permitted addresses still require human approval.
- **Per-repo protected paths.** A `.agent-protected-paths` file uses `.gitignore` syntax (`**`, anchors,
  `!` exemptions, last match wins) so each project lists its own migrations, keys and security rules.
- **An audit trail without secrets.** Each gated action appends one JSON line (time, project, category,
  permission mode, 80-character detail) after redacting API keys, tokens, JWTs, bearer headers and
  credentials in URLs. `gate-log-summary.py` turns it into weekly counts, which shows whether a rule is
  catching real risk or is so noisy that people approve without reading.
- **Budget rules enforced at the start, not the end.** The agent-start gate refuses to launch a
  covered sub-agent start when any required meter lacks a fresh reading (both Claude meters for
  Claude starts, the Codex weekly meter for Codex launches). Calls that set the model and effort
  must name both. Over the cap, quote the human's approval in the call.

## Install

Requires Python 3.10 or newer. No third-party packages.

```sh
git clone https://github.com/andrewbolaji/agent-guardrails.git
```

Add the hooks to `~/.claude/settings.json` (or a project's `.claude/settings.json`); see
[`examples/settings.json`](examples/settings.json) and replace `/path/to/agent-guardrails`.
Optionally copy [`examples/agent-protected-paths`](examples/agent-protected-paths) to a repo root as
`.agent-protected-paths`.

For Codex, copy `codex/irreversible-gate.rules` to `~/.codex/rules/`.

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GATE_LOG` | `~/.claude/gate-log.jsonl` | escalation log |
| `GATE_DENY_DOMAINS` | none | comma-separated recipient domains that are always denied |
| `USAGE_STAMP` | `~/.claude/usage-check.json` | latest usage reading |
| `AGENT_START_LOG` | `~/.claude/agent-starts.jsonl` | log of allowed agent starts |
| `GATE_USAGE_CAP` | `90` | percent of a budget that needs explicit approval |
| `GATE_USAGE_MAX_AGE_HOURS` | `3` | how old a usage reading may be |

Record a usage reading (percent used on each budget) before starting agents:

```sh
python3 hooks/usage-check.py --claude-week 28 --claude-5h 35 --codex-week 40
```

Each reading is fresh for three hours by default. Supplying one meter updates only that meter's
timestamp. Refresh any older readings saved with a single shared timestamp.

## Tests

```sh
python3 -m unittest discover -s tests -v   # Python tests and end-to-end hook checks
sh codex/test-codex-rules.sh                # Codex rules, skipped if the codex CLI is absent
```

The tests run each hook as a real subprocess with a JSON event on stdin, exactly as Claude Code does,
inside a throwaway `HOME` and a fake repository. They cover allowed and gated commands, MCP verbs, the
deny list, protected paths, branch detection, fail-open behavior, secret redaction, the speed budget and
the budget gate's model, effort, staleness and cap rules. CI runs them on Linux and macOS with Python
3.10 and 3.13, plus a gitleaks secret scan.

## Known limits

- These are guardrails for a cooperative agent, not a sandbox. A determined process can write a script
  that does what a blocked command would; pair the hooks with least-privilege credentials.
- The budget gate trusts the usage numbers it is given. It cannot read a provider's meter.
- Codex prefix rules cannot see flags or branches, so on Codex every `git push` prompts, and SQL text,
  MCP tools and protected-path edits are not covered there.

## License

MIT. See [LICENSE](LICENSE).
