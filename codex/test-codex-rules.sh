#!/bin/sh
# Checks the Codex execpolicy gate in this folder. Needs `codex` on PATH; skips cleanly without it.
R="${1:-$(dirname "$0")/irreversible-gate.rules}"; fail=0
command -v codex >/dev/null 2>&1 || { echo "SKIP codex CLI not installed"; exit 0; }
t() {
  if output=$(codex execpolicy check --rules "$R" -- "$@"); then
    got=$(printf '%s\n' "$output" | python3 -c "import sys,json;print(json.load(sys.stdin).get('decision','allow'))") || got="invalid JSON"
  else
    got="Codex exit $?"
  fi
  if [ "$got" = "$want" ]; then
    echo "PASS $want $*"
  else
    echo "FAIL want=$want got=$got: $*"
    fail=1
  fi
}
want=prompt; t git push origin main; t gh pr merge 3; t vercel deploy --prod; t firebase deploy; t supabase db push
t asc review submit; t fastlane deliver; t rm -rf build; t netlify deploy --prod; t wrangler deploy
want=allow; t git status; t git diff; t ls -la; t rm file.txt; t gh pr view 3; t vercel ls
exit $fail
