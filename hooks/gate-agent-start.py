#!/usr/bin/env python3
"""Agent-start budget gate: no sub-agent starts without a model, an effort level and a recent usage reading.

Why: a token policy written in prose ("pick a model and effort on purpose; stop near the cap")
did not stop a burst of background runs from starting at high effort and spending most of a
weekly budget in two days. A rule that must always hold belongs in code, so this hook enforces it.

Covers the Claude Code Agent, Task and Workflow tools, and Bash commands that run `codex ... exec`.
Record usage first:  hooks/usage-check.py --claude-week 28 --claude-5h 35 --codex-week 40
The numbers are entered by the agent from its usage tool; this gate cannot read the meter itself.
Every allowed start is logged as one JSON line, which makes spend reviewable later.
Fails open on a crash so a bug here cannot brick a session.

Configuration (environment variables, all optional):
  USAGE_STAMP       usage reading written by usage-check.py (default ~/.claude/usage-check.json)
  AGENT_START_LOG   log of allowed starts (default ~/.claude/agent-starts.jsonl)
  GATE_USAGE_CAP    percent of a budget at which starts need explicit approval (default 90)
  GATE_USAGE_MAX_AGE_HOURS  how old a usage reading may be (default 3)
"""
import json, math, os, re, sys, time

HOME = os.path.expanduser("~")
STAMP = os.environ.get("USAGE_STAMP", f"{HOME}/.claude/usage-check.json")
LOG = os.environ.get("AGENT_START_LOG", f"{HOME}/.claude/agent-starts.jsonl")
MAX_AGE = float(os.environ.get("GATE_USAGE_MAX_AGE_HOURS", "3")) * 3600
CAP = float(os.environ.get("GATE_USAGE_CAP", "90"))
APPROVAL_TOKEN = "AGENT_START_OK="
EXEMPT_SUBAGENTS = ("web-fetch", "statusline-setup")  # cheap helpers that need no budget check
# `codex exec` as a command, with any options between; not a mention inside quotes or a path.
CODEX = re.compile(r"(?:^|[;&|(]\s*|\b(?:nohup|nice(?:\s+-n\s*\d+)?|env|exec|time)\s+|\w+=\S*\s+)"
                   r"codex\s+(?:-\S+\s+(?:[^\s-]\S*\s+)?)*exec\b")


def check(tool, inp, now=None):
    """Return (problems, record). record is None when the call is not an agent start."""
    if now is None:
        now = time.time()
    problems, rec, kind = [], {}, None
    if tool in ("Agent", "Task"):
        sub = inp.get("subagent_type") or "general-purpose"
        if sub in EXEMPT_SUBAGENTS:
            return [], None
        kind = "claude"
        rec = {"model": inp.get("model"), "effort": inp.get("effort"), "what": inp.get("description"), "type": sub}
        if sub != "fork":  # a fork inherits its parent's model and effort
            for field in ("model", "effort"):
                if not inp.get(field):
                    problems.append(f"set {field} on the Agent call")
    elif tool == "Workflow":
        kind = "claude"
        rec = {"model": "workflow", "what": (inp.get("name") or inp.get("description") or "")[:80]}
    elif tool == "Bash":
        cmd = inp.get("command") or ""
        if not CODEX.search(cmd):
            return [], None
        kind = "codex"
        m = re.search(r"(?:-m|--model)[ =](\S+)", cmd)
        e = re.search(r"model_reasoning_effort=[\"']?(\w+)", cmd)
        rec = {"model": m and m.group(1), "effort": e and e.group(1), "what": (inp.get("description") or "")[:80]}
        if not m:
            problems.append("set -m MODEL on codex exec")
        if not e:
            problems.append("set -c model_reasoning_effort=... on codex exec")
    if kind is None:
        return [], None
    try:
        with open(STAMP) as f:
            s = json.load(f)
    except Exception:
        s = {}
    if not isinstance(s, dict):
        s = {}
    keys = ("claude_week", "claude_5h") if kind == "claude" else ("codex_week",)

    def valid_number(value):
        return type(value) in (int, float) and 0 <= value < math.inf

    missing = [k for k in keys if not valid_number(s.get(k))]
    stale = [k for k in keys if k not in missing and
             (not valid_number(s.get(k + "_ts")) or not 0 <= now - s[k + "_ts"] <= MAX_AGE)]
    if missing:
        problems.append("usage reading is missing or invalid for " + ", ".join(missing))
    if stale:
        problems.append("no recent usage reading for " + ", ".join(stale))
    if missing or stale:
        problems.append("read usage, then run hooks/usage-check.py")
    over = [f"{k} {s[k]:g}%" for k in keys if k not in missing and s[k] >= CAP]
    if over and APPROVAL_TOKEN not in (inp.get("command") or "") + (inp.get("prompt") or ""):
        problems.append(f"over {CAP:g}% ({', '.join(over)}): ask the owner, then quote their yes as {APPROVAL_TOKEN}...")
    rec.update(kind=kind, ts=int(now), usage={k: s.get(k) for k in keys})
    return problems, rec


def main():
    d = json.load(sys.stdin)
    problems, rec = check(d.get("tool_name", ""), d.get("tool_input") or {})
    if problems:
        why = ("Agent start blocked: " + "; ".join(problems) +
               ". Pick the smallest model and effort that fits the job.")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
    elif rec:
        os.makedirs(os.path.dirname(LOG) or ".", exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"gate-agent-start: crashed, allowing (fail-open): {e!r}", file=sys.stderr)
    sys.exit(0)
