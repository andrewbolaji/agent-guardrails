<p align="center">
  <img src="docs/img/hero.png" alt="Agent Guardrails. An agent runs a force push and the hook stops it to ask a human." width="100%">
</p>

[![CI](https://github.com/andrewbolaji/agent-guardrails/actions/workflows/ci.yml/badge.svg)](https://github.com/andrewbolaji/agent-guardrails/actions/workflows/ci.yml) ![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Hooks that make an AI coding agent stop and ask before it does something that can't be undone. For [Claude Code](https://docs.claude.com/en/docs/claude-code/hooks), with matching rules for the Codex CLI.

[Install](#install) · [Settings](#settings) · [How I work with agents](https://andrewbolaji.com/how-i-work)

## Problem

I run Claude Code and Codex side by side on several production apps, often without watching every step. A rule in a prompt is advice, and an agent 40 steps into a task can forget it. Two mistakes are expensive:

- **An action that can't be undone**, such as a force push, a dropped table or an email sent to the wrong person.
- **A budget spent too fast**, when an agent starts more agents and nobody checked what was left.

These hooks move both rules out of the prompt and into code that runs before each covered call.

## Architecture

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontSize": "16px", "primaryColor": "#1d2521", "primaryTextColor": "#f4f5f2", "primaryBorderColor": "#5b6a62", "lineColor": "#8b949e", "edgeLabelBackground": "#1d2521", "tertiaryTextColor": "#f4f5f2"}}}%%
flowchart TB
    A[Agent wants to use a tool] -->|shell, file edit<br/>or MCP tool| G[gate-irreversible.py]
    A -->|start another agent| B[gate-agent-start.py]
    G -->|safe| R([Runs])
    G -->|can't be undone| H{Human<br/>approves?}
    G -->|blocked recipient| D([Denied])
    H -->|yes| R
    H -->|no| D
    B -->|model, effort and<br/>fresh budget reading| R
    B -->|anything missing| D

    classDef step fill:#1d2521,stroke:#5b6a62,color:#f4f5f2,stroke-width:1.5px
    class A,H step
    classDef guard fill:#c4245a,stroke:#ff8fb0,color:#ffffff,stroke-width:2px
    class G,B guard
    classDef good fill:#1b5e40,stroke:#5fd39a,color:#ffffff,stroke-width:1.5px
    class R good
    classDef stop fill:#4a1f2e,stroke:#ff7fa6,color:#ffffff,stroke-width:1.5px
    class D stop
```

| Hook | Watches | What it stops |
|---|---|---|
| `gate-irreversible.py` | Shell commands, file edits and MCP tools | Pushes to main and force pushes, pull request merges, production deploys, app store submissions, `rm -r` outside scratch space, `DROP` and `TRUNCATE`, tools that send, publish, share or delete, and edits to protected files |
| `gate-agent-start.py` | Every new sub-agent | A start with no model or effort chosen, a missing or stale budget reading, or a budget over 90% without a quoted approval |
| `codex/irreversible-gate.rules` | Codex CLI commands | The same irreversible commands, as far as Codex rules can express them |

Here is a real call:

```text
$ echo '{"tool_name":"Bash","cwd":".","tool_input":{"command":"cd app && git push --force origin feat"}}' \
    | python3 -I -S hooks/gate-irreversible.py
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
 "permissionDecisionReason": "Gate (git-force-push): git push --force overwrites remote history. Approve only if you meant this."}}
```

## Key trade-offs

| Decision | Why | What it costs |
|---|---|---|
| If the hook crashes, allow the action and print a warning | A broken hook would lock you out of your own session | A bug in the hook is a gap until someone reads the warning |
| Parse the shell command instead of searching its text | `sh -c 'git push origin main'` is caught, and a commit message that mentions a push is no false alarm | More code than a text search |
| Ask when the target branch is unclear | A wrong guess could push to main | A few extra prompts after a `cd` |
| Judge MCP tools by the verb in their name | A new server is covered without a new rule | A tool with a misleading name can slip through |
| Check the budget before an agent starts | Stopping halfway wastes what was already spent | It trusts the number you give it, because it can't read the provider's meter |
| Log 80 characters, with secrets removed | Weekly counts show which rules help and which are noise | Not enough detail to replay a command |

**Known limits.** This protects a cooperative agent from its own mistakes. It is no sandbox: a process that wants to get around it can write a script that does. Pair it with limited credentials. Codex rules can't see flags or branches, so on Codex every `git push` asks, and SQL, MCP tools and protected files are not covered there.

## Verified test command

Needs Python 3.10 or newer. Nothing to install.

```bash
git clone https://github.com/andrewbolaji/agent-guardrails.git && cd agent-guardrails
python3 -m unittest discover -s tests
```

| Check | Last result, 30 December 2026 |
|---|---|
| Python tests | 31 passed |

The tests run each hook as a real process, the way Claude Code does, inside a throwaway home folder and a fake repository. One test keeps the added time under 100 ms of CPU per call. CI runs them on Linux and macOS with Python 3.10 and 3.13. The Codex rules have their own check, `sh codex/test-codex-rules.sh`, which skips itself when the Codex CLI is missing.

## Install

1. Add the hooks to `~/.claude/settings.json`, or to one project's `.claude/settings.json`. Copy from [`examples/settings.json`](examples/settings.json) and replace `/path/to/agent-guardrails`.
2. To protect files in a repo, copy [`examples/agent-protected-paths`](examples/agent-protected-paths) to its root as `.agent-protected-paths`. It uses `.gitignore` syntax.
3. For Codex, copy `codex/irreversible-gate.rules` to `~/.codex/rules/`.
4. Record a budget reading before starting agents. Each reading counts as fresh for three hours.

```bash
python3 hooks/usage-check.py --claude-week 28 --claude-5h 35 --codex-week 40
```

## Settings

| Variable | Default | Purpose |
|---|---|---|
| `GATE_LOG` | `~/.claude/gate-log.jsonl` | Where gated actions are logged |
| `GATE_DENY_DOMAINS` | none | Email domains that are always refused, separated by commas |
| `USAGE_STAMP` | `~/.claude/usage-check.json` | Latest budget reading |
| `AGENT_START_LOG` | `~/.claude/agent-starts.jsonl` | Log of allowed agent starts |
| `GATE_USAGE_CAP` | `90` | Percent of a budget that needs an explicit approval |
| `GATE_USAGE_MAX_AGE_HOURS` | `3` | How old a budget reading may be |

With `GATE_DENY_DOMAINS` set, a message is also refused when the hook can't see every recipient. That includes one that finds its recipients from a draft or thread ID, because the hook can't look those up.

`python3 hooks/gate-log-summary.py` turns the log into weekly counts.

Built by [Andrew Bolaji](https://andrewbolaji.com). MIT license.
