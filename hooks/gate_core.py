#!/usr/bin/env python3
"""Irreversible-action gate for AI coding agents (entry point: gate-irreversible.py).

A Claude Code PreToolUse hook that asks a human before actions that cannot be undone:
pushing to main or force-pushing, merging PRs, production deploys, app store submissions,
recursive deletes, destructive SQL, outbound MCP actions (send, publish, delete) and edits
to files listed in a repo's `.agent-protected-paths`.

Run as: python3 -I -S gate-irreversible.py   (JSON event on stdin)

Output: a `permissionDecision` of "ask" (or "deny" for recipients in GATE_DENY_DOMAINS),
plus one redacted line appended to the escalation log. Read-only commands pass silently.
Fails open: any crash prints a warning to stderr and exits 0, so a bug here can never
brick a session.

Configuration (environment variables, all optional):
  GATE_LOG           escalation log path (default ~/.claude/gate-log.jsonl)
  GATE_DENY_DOMAINS  comma-separated recipient domains an agent may never contact
                     through an MCP send/reply/forward tool (default: none). An unknown recipient is denied when configured.
"""
import json, os, sys, time

re = shlex = None  # imported lazily: most calls exit before needing them (keeps the hook fast)

HOME = os.path.expanduser("~")
LOG = os.environ.get("GATE_LOG", os.path.join(HOME, ".claude", "gate-log.jsonl"))
DENY_DOMAINS = tuple(d.strip().lower() for d in os.environ.get("GATE_DENY_DOMAINS", "").split(",") if d.strip())
SAFE_RM_DIRS = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")
REGENERABLE = {"node_modules", ".next", "dist", "build", ".turbo", ".cache", "DerivedData",
               "coverage", "__pycache__", ".gradle", ".dart_tool", "Pods"}
WRAPPERS = {"sudo", "env", "nohup", "time", "command", "exec", "nice", "caffeinate", "xargs"}
READ_WORDS = {"get", "list", "read", "search", "query", "fetch", "describe", "find", "check",
              "show", "count", "status", "download", "export"}
RISKY_WORDS = {"send", "publish", "post", "delete", "forward", "reply", "share", "trash", "tweet", "unshare"}
SQL_PROGRAMS = {"psql", "supabase", "mysql", "sqlite3", "sqlcmd", "pg_restore", "turso", "wrangler", "prisma"}
SQL_RISK_SRC = r"\b(drop\s+(table|database|schema|view|index|function|column|policy)|truncate)\b"
SECRET_SRC = (r"(sk-[A-Za-z0-9_-]{10,}|gh[pousr]_[A-Za-z0-9]{10,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{12,}"
              r"|eyJ[A-Za-z0-9_-]{10,}|(?i:bearer)\s+\S+|[A-Za-z0-9+/_=-]{32,}"
              r"|(?i:(token|key|secret|password|passwd|pwd|auth)[A-Za-z_]*)=\S+|://[^/\s:@]+:[^/\s@]+@)")
# Cheap substring pre-filter: a Bash command containing none of these cannot match a rule,
# so the hook returns before importing re/shlex or tokenizing anything.
BASH_HINTS = ("git", "gh", "vercel", "firebase", "supabase", "netlify", "wrangler", "asc", "eas", "fastlane",
              "deliver", "supply", "rm", "psql", "mysql", "sqlite3", "sqlcmd", "pg_restore", "turso", "prisma",
              "deploy-supabase")


def load_re():
    global re, shlex
    if re is None:
        import re as _re, shlex as _shlex
        re, shlex = _re, _shlex


def redact(s):
    load_re()
    return re.compile(SECRET_SRC, re.I).sub("[redacted]", s)


def log(event, category, tool, detail, decision):
    """Append one redacted line per gated action. Records that the gate asked, not the answer."""
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "project": event.get("cwd", ""),
               "mode": event.get("permission_mode", ""), "category": category, "tool": tool,
               "detail": redact(detail)[:80], "decision": decision}
        with open(LOG, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception as e:  # logging must never block the gate
        print(f"gate-irreversible: log failed: {e}", file=sys.stderr)


def current_branch(cwd):
    """Read the branch from .git/HEAD without spawning git (worktrees use a .git file)."""
    if not cwd or not os.path.isdir(cwd):
        return ""
    d = os.path.realpath(cwd)
    while True:
        g = os.path.join(d, ".git")
        if os.path.exists(g):
            try:
                if os.path.isfile(g):
                    with open(g) as f:
                        line = f.read().strip()
                    if not line.startswith("gitdir:"):
                        return ""
                    g = os.path.join(d, line.removeprefix("gitdir:").strip())
                with open(os.path.join(g, "HEAD")) as f:
                    head = f.read().strip()
                prefix = "ref: refs/heads/"
                return head[len(prefix):] if head.startswith(prefix) else ""
            except Exception:
                return ""
        p = os.path.dirname(d)
        if p == d:
            return ""
        d = p


def segments(cmd):
    """Split a shell command into token lists on operators outside quotes.

    Strips env assignments and wrappers (sudo, env, nohup...) and recurses into `sh -c '...'`,
    so `cd x && FOO=1 nohup bash -c 'git push origin main'` still yields ["git", "push", ...].
    """
    load_re()
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:  # unbalanced quotes: fall back to a plain split rather than giving up
        toks = cmd.split()
    segs, cur = [], []
    for t in toks:
        if t and set(t) <= set(";&|()"):
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    out = []
    for s in segs:
        while s and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", s[0]) or s[0] in WRAPPERS):
            s = s[1:]
        if not s:
            continue
        out.append(s)
        if os.path.basename(s[0]) in ("bash", "sh", "zsh") and "-c" in s:
            i = s.index("-c")
            if i + 1 < len(s):
                out.extend(segments(s[i + 1]))
    return out


def git_rule(s, cwd):
    i = 1
    explicit_git_dir = bool(os.environ.get("GIT_DIR"))
    while i < len(s):
        if s[i] == "-C" and i + 1 < len(s):
            path = s[i + 1]
            if path:
                if any(c in path for c in "$`~*?[") or not (cwd or os.path.isabs(path)):
                    cwd = ""
                else:
                    target = os.path.join(cwd, path)
                    cwd = os.path.realpath(target) if os.path.isdir(target) else ""
            i += 2
        elif s[i] in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env"):
            explicit_git_dir |= s[i] == "--git-dir"
            i += 2
        elif s[i].startswith("--git-dir="):
            explicit_git_dir = True
            i += 1
        elif s[i].startswith("-"):
            i += 1
        else:
            break
    if i >= len(s) or s[i] != "push":
        return None
    args = s[i + 1:]
    flags = [a for a in args if a.startswith("-")]
    pos = [a for a in args if not a.startswith("-")]
    forced = any(a in ("--force", "-f") or (a.startswith("-") and not a.startswith("--") and "f" in a[1:])
                 for a in flags) or any(a.startswith("+") for a in pos)
    if forced:
        return ("git-force-push", "git push --force overwrites remote history")
    if "--delete" in flags or "--mirror" in flags:
        return ("git-push-delete", "git push --delete/--mirror removes remote refs")
    refs = pos[1:] if len(pos) > 1 else []
    main = ("main", "master")
    if any(r.split(":")[-1].replace("refs/heads/", "") in main for r in refs):
        return ("git-push-main", "git push to main/master")
    if not refs or "HEAD" in refs:
        branch = "" if explicit_git_dir else current_branch(cwd)
        if not branch:
            return ("git-push-unknown", "git push target branch could not be established")
        if branch in main:
            return ("git-push-main", "git push from main/master")
    return None


def rm_rule(s, cwd):
    flags = [a for a in s[1:] if a.startswith("-") and a != "--"]
    recursive = any(a == "--recursive" or (not a.startswith("--") and ("r" in a or "R" in a)) for a in flags)
    if not recursive:
        return None
    for p in (a for a in s[1:] if not a.startswith("-")):
        if "$" in p or "`" in p:
            return ("rm-recursive", f"rm -r on an unresolved path: {p}")
        full = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(p)))
        if full.startswith(SAFE_RM_DIRS) or "/scratchpad/" in full + "/" or "/scratch/" in full + "/" \
                or "/.scratch" in full.lower():
            continue
        if os.path.basename(full) in REGENERABLE:
            continue
        return ("rm-recursive", f"rm -r outside /tmp and scratch dirs: {p}")
    return None


def sql_rule(s):
    prog = os.path.basename(s[0])
    if prog not in SQL_PROGRAMS:
        return None
    text = " ".join(s)
    for a in s:  # peek into .sql files passed as arguments
        if a.endswith(".sql") and os.path.isfile(a) and os.path.getsize(a) < 300000:
            try:
                text += " " + open(a, errors="ignore").read()
            except Exception:
                pass
    if re.search(SQL_RISK_SRC, text, re.I):
        return ("sql-destructive", "DROP/TRUNCATE in a database command")
    if prog == "supabase" and "db" in s and "reset" in s and "--linked" in s:
        return ("sql-destructive", "supabase db reset --linked wipes the remote database")
    return None


def command_rule(s, cwd):
    prog = os.path.basename(s[0])
    rest = s[1:]
    low = [a.lower() for a in rest]
    if prog == "git":
        return git_rule(s, cwd)
    if prog == "gh":
        if low[:2] == ["pr", "merge"]:
            return ("gh-pr-merge", "gh pr merge cannot be undone cleanly")
        if low[:2] in (["repo", "delete"], ["release", "create"]):
            return ("gh-" + "-".join(low[:2]), "gh " + " ".join(low[:2]))
    if prog == "vercel" and ("--prod" in rest or "promote" in low):
        return ("deploy", "vercel production deploy or promote")
    if prog == "firebase" and "deploy" in low:
        return ("deploy", "firebase deploy")
    if prog == "supabase" and (low[:2] in (["db", "push"], ["functions", "deploy"])
                               or (low[:2] == ["migration", "up"] and "--linked" in rest)):
        return ("deploy", "supabase db push / functions deploy / linked migration")
    if prog == "deploy-supabase.sh":
        return ("deploy", "scripts/deploy-supabase.sh")
    if prog == "netlify" and "deploy" in low and ("--prod" in rest or "-p" in rest or "--prodifunlocked" in low):
        return ("deploy", "netlify production deploy")
    if prog == "wrangler" and low[:1] in (["deploy"], ["publish"]):
        return ("deploy", "wrangler deploy")
    if prog == "asc" and ("submit" in low or "publish" in low):
        return ("store-submit", "App Store Connect submission")
    if prog == "eas" and ("submit" in low or "--auto-submit" in low):
        return ("store-submit", "eas submit")
    if prog == "fastlane" and any(a in ("deliver", "supply", "upload_to_app_store", "upload_to_play_store") for a in low):
        return ("store-submit", "fastlane deliver/supply")
    if prog in ("deliver", "supply"):
        return ("store-submit", f"fastlane {prog}")
    if prog == "rm":
        return rm_rule(s, cwd)
    return sql_rule(s)


RECIPIENT_FIELDS = {"to", "cc", "bcc", "recipient", "recipients",
                    "torecipients", "ccrecipients", "bccrecipients"}
MESSAGE_VERBS = {"send", "reply", "forward"}
RECIPIENT_REFERENCES = {"draft", "draftid", "inreplyto", "replyall", "threadid",
                        "messageid", "conversationid", "recipientid", "contactid"}


def recipient_domains(tin):
    """Return domains from an explicit envelope, or None if the provider may resolve recipients."""
    from email.policy import default

    domains = set()
    for key, values in tin.items():
        field = re.sub(r"[_-]", "", key.lower())
        # A message or draft reference can add recipients beyond the fields in the hook event.
        if values and (field in RECIPIENT_REFERENCES or re.search(r"(?:^|[_-])ids?$|(?:Id|Ids|ID|IDs)$", key)):
            return None
        if field not in RECIPIENT_FIELDS:
            continue
        if values is None or values == "":
            continue
        values = values if isinstance(values, list) else [values]
        expanded = []
        for value in values:
            # A recipient object can carry both keys; check every address it names.
            if isinstance(value, dict) and set(value) <= {"address", "email", "name"}:
                found = [value[k] for k in ("address", "email") if value.get(k)]
                expanded.extend(found or [None])
            else:
                expanded.append(value)
        for value in expanded:
            if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
                return None
            try:
                header = default.header_factory("To", value)
                if header.defects or not header.addresses:
                    return None
                for address in header.addresses:
                    if not address.username or not re.fullmatch(r"[a-z0-9.-]+", address.domain, re.I):
                        return None
                    domains.add(address.domain.lower().rstrip("."))
            except (ValueError, IndexError, RecursionError):
                return None
    return domains or None


def mcp_rule(tool, tin):
    """Judge an MCP tool by the verbs in its name: read verbs pass, send/publish/delete verbs ask."""
    load_re()
    tail = tool.split("__")[-1].lower()
    words = [w for w in re.split(r"[_\-\s]+", tail) if w]
    if not words or words[0] in READ_WORDS:
        return None
    hit = [w for w in words if w in RISKY_WORDS]
    if not hit:
        return None
    if DENY_DOMAINS and MESSAGE_VERBS.intersection(words):
        domains = recipient_domains(tin)
        if domains is None:
            return ("unknown-recipient", "Recipient domains could not be verified. The owner must send this personally.", "deny")
        for denied in DENY_DOMAINS:
            if any(domain == denied or domain.endswith("." + denied) for domain in domains):
                return ("denied-recipient", f"{denied} is on the deny list. The owner must send this personally.", "deny")
    return ("mcp-" + hit[0], f"{tool} sends, publishes or deletes outside this machine", "ask")


def glob_to_re(pat):
    """Translate one gitignore-style glob (`**`, `*`, `?`, leading `/`, trailing `/`) to a regex."""
    load_re()
    anchored = pat.startswith("/")
    pat = pat.lstrip("/")
    dir_only = pat.endswith("/")
    pat = pat.rstrip("/")
    out, i = "", 0
    while i < len(pat):
        c = pat[i]
        if pat[i:i + 3] == "**/":
            out += "(?:.*/)?"
            i += 3
            continue
        if pat[i:i + 2] == "**":
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)
        i += 1
    head = "" if anchored or "/" in pat else "(?:.*/)?"
    return re.compile("^" + head + out + ("/.*$" if dir_only else "(?:/.*)?$"))


def protected_rule(path):
    """Walk up from the edited file to the nearest .agent-protected-paths (stopping at the repo root).

    Later lines win, and `!pattern` exempts, as in .gitignore.
    """
    d = os.path.dirname(os.path.abspath(path))
    while True:
        f = os.path.join(d, ".agent-protected-paths")
        if os.path.isfile(f):
            rel = os.path.relpath(os.path.abspath(path), d)
            hit = None
            for line in open(f, errors="ignore"):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                neg = line.startswith("!")
                pat = line[1:] if neg else line
                if glob_to_re(pat).match(rel):
                    hit = None if neg else pat
            return ("protected-path", f"{rel} matches {hit} in .agent-protected-paths") if hit else None
        if os.path.exists(os.path.join(d, ".git")):
            return None
        p = os.path.dirname(d)
        if p == d:
            return None
        d = p


def decide(event):
    """Return (category, reason, decision, detail) for a gated action, or None to allow silently."""
    tool = event.get("tool_name", "")
    tin = event.get("tool_input") or {}
    cwd = event.get("cwd", "")
    if tool == "Bash":
        cmd = tin.get("command", "")
        if not any(h in cmd for h in BASH_HINTS):
            return None
        git_cwd = cwd
        for s in segments(cmd):
            if os.path.basename(s[0]) in ("cd", "pushd", "popd"):
                # Shell operators and subshells can make the directory change conditional.
                git_cwd = ""
            r = command_rule(s, git_cwd if os.path.basename(s[0]) == "git" else cwd)
            if r:
                return r[0], r[1], "ask", " ".join(s)
    elif tool.startswith("mcp__"):
        r = mcp_rule(tool, tin)
        if r:
            return r[0], r[1], r[2], tool
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        p = tin.get("file_path") or tin.get("notebook_path")
        r = p and protected_rule(p)
        if r:
            return r[0], r[1], "ask", os.path.basename(p)
    return None


def main():
    event = json.load(sys.stdin)
    d = decide(event)
    if not d:
        return
    cat, why, decision, detail = d
    log(event, cat, event.get("tool_name", ""), detail, decision)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
          "permissionDecisionReason": f"Gate ({cat}): {why}. Approve only if you meant this."}}))
