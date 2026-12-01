#!/usr/bin/env python3
"""Weekly counts of gated actions per category from the escalation log.

Run: python3 -I -S hooks/gate-log-summary.py [LOG]   (default: $GATE_LOG or ~/.claude/gate-log.jsonl)
Use it in a weekly review: a category that asks often is either a real risk hot spot or a rule
that is too broad and is training people to click "approve" without reading.
"""
import collections, datetime, json, os, sys

path = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("GATE_LOG", os.path.expanduser("~/.claude/gate-log.jsonl"))
if not os.path.exists(path):
    print(f"no log at {path}")
    sys.exit(0)
counts = collections.Counter()
with open(path) as f:
    for line in f:
        if not line.strip():
            continue
        r = json.loads(line)
        y, w, _ = datetime.datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%S%z").isocalendar()
        counts[(f"{y}-W{w:02d}", r["category"])] += 1
for (week, cat), n in sorted(counts.items()):
    print(f"{week}  {cat:<18} {n}")
