#!/usr/bin/env python3
"""Record a usage reading for the agent-start gate. Give only numbers you just read.

  hooks/usage-check.py --claude-week 28 --claude-5h 35 --codex-week 40

Values are percentages of each budget. A number you do not give keeps its old value;
every call refreshes the timestamp the gate checks.
"""
import argparse, json, os, time

p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
for k in ("claude-week", "claude-5h", "codex-week"):
    p.add_argument("--" + k, type=float, metavar="PCT")
a = vars(p.parse_args())
path = os.environ.get("USAGE_STAMP", os.path.expanduser("~/.claude/usage-check.json"))
try:
    with open(path) as f:
        s = json.load(f)
except Exception:
    s = {}
new = {k: v for k, v in a.items() if v is not None}
if not new:
    p.error("give at least one reading")
s.update(new, ts=time.time())
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
with open(path, "w") as f:
    json.dump(s, f)
print(s)
