#!/usr/bin/env python3
"""Entry point for the Claude Code PreToolUse gate. Run: python3 -I -S gate-irreversible.py
Thin stub so the logic in gate_core.py is loaded from a cached .pyc (keeps the hook fast).
Fails open: any crash warns on stderr and exits 0 so a bug here can never brick a session."""
import os, sys

try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gate_core
    gate_core.main()
except Exception as e:
    print(f"gate-irreversible: crashed, allowing (fail-open): {e!r}", file=sys.stderr)
sys.exit(0)
