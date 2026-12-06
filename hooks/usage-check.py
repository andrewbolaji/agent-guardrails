#!/usr/bin/env python3
"""Record a usage reading for the agent-start gate. Give only numbers you just read.

  hooks/usage-check.py --claude-week 28 --claude-5h 35 --codex-week 40

Values are percentages of each budget. A number you do not give keeps its old value;
each meter keeps its own timestamp.
"""
import argparse
import fcntl
import json
import math
import os
from tempfile import NamedTemporaryFile
import time

p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
for k in ("claude-week", "claude-5h", "codex-week"):
    p.add_argument("--" + k, type=float, metavar="PCT")
a = vars(p.parse_args())
path = os.environ.get("USAGE_STAMP", os.path.expanduser("~/.claude/usage-check.json"))
new = {k: v for k, v in a.items() if v is not None}
if not new:
    p.error("give at least one reading")
if not all(math.isfinite(value) and value >= 0 for value in new.values()):
    p.error("usage readings must be finite, nonnegative percentages")
now = time.time()

directory = os.path.dirname(path) or "."
os.makedirs(directory, exist_ok=True)
# Keep independent updates intact and let the hook see a complete stamp even during a write.
with open(path + ".lock", "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        with open(path) as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    if not isinstance(s, dict):
        s = {}
    s.pop("ts", None)
    locked_at = time.time()
    for key, value in new.items():
        # A writer can be descheduled before getting the lock. Replace invalid or future stamps.
        previous = s.get(key + "_ts")
        if type(previous) not in (int, float) or not now < previous <= locked_at:
            s[key] = value
            s[key + "_ts"] = now
    with NamedTemporaryFile(mode="w", dir=directory, delete=False) as f:
        temp = f.name
        try:
            json.dump(s, f)
            f.close()
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
print(s)
