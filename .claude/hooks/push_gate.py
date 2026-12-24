#!/usr/bin/env python3
"""push_gate.py: PreToolUse(Bash) gate, run through gate.sh. Refuses (exit 2)
a `git push` typed in Claude's Bash tool when:

  1. this session has a correction that was never saved to memory
     (lessons.py; ported from FXE-Tennis gate.sh, 2026-12-24). Only for a
     push to THIS repo (same .git), so a push to another repo from here is
     not held for a lesson about this one.
  2. a hook in the pushed repo's .claude/hooks does not parse: `bash -n` on
     every .sh, a compile of every .py, of the Python inside each .sh heredoc
     (`python3 - <<'PY'`) and each `python3 -c '...'`, which `bash -n` cannot
     see, and .claude/settings.json must be valid JSON. A broken hook fails
     silently on every prompt (FXE lost its prompt log this way twice).

What it never sees, on purpose: pushes made by scripts. The tracker sync
(sync_on_tracker_edit.sh -> sync_status.py --push), save_state.py and CI all
push from their own processes, and a PreToolUse hook only sees Claude's own
Bash tool calls. A hand-run `python3 sync_status.py --push` is not a
`git push` either, so the tracker sync is never held for a lesson: losing a
status sync costs more than a lesson saved a minute later.

Not ported from FXE: refusing a push with uncommitted tracked files. Here
CI renders (opportunities.ics) and parallel sessions' work sit in the tree
all the time, so it would refuse nearly every push.

Every failure path exits 0, except the refusals above; gate.sh turns a crash
of this file into a refusal for pushes only.
"""
import json, os, re, subprocess, sys

HOOKS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HOOKS)
import shell_text  # noqa: E402

PUSH = re.compile(r"(^|&&|\|\||;|\||\n|\()\s*(?:[A-Za-z_]+=\S*\s+)*git(?:\s+-[Cc]\s+\S+)*\s+push\b")
HEREDOC = re.compile(r"python3?\b[^\n]*<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n")
DASH_C = re.compile(r"python3?\s+-c\s+'([^']*)'")


def git(root, *a):
    r = subprocess.run(["git", "-C", root, *a], capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else ""


def compile_error(src, label, offset=0):
    try:
        compile(src, label, "exec")
        return None
    except SyntaxError as e:
        return f"line {(e.lineno or 0) + offset}: {e.msg}"


def hook_problems(root):
    """[(relative path, what is wrong)] for every hook that does not parse."""
    bad = []
    folder = os.path.join(root, ".claude", "hooks")
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    for name in names:
        path = os.path.join(folder, name)
        rel = os.path.relpath(path, root)
        if name.endswith(".py"):
            err = compile_error(open(path, encoding="utf-8", errors="replace").read(), path)
            if err:
                bad.append((rel, err))
        elif name.endswith(".sh"):
            r = subprocess.run(["bash", "-n", path], capture_output=True, text=True, timeout=10)
            if r.returncode:
                bad.append((rel, r.stderr.strip().splitlines()[0] if r.stderr.strip() else "bash -n failed"))
                continue
            text = open(path, encoding="utf-8", errors="replace").read()
            for m in HEREDOC.finditer(text):
                start = text.count("\n", 0, m.end())  # lines before the body
                end = re.compile(r"^" + re.escape(m.group(1)) + r"$", re.M).search(text, m.end())
                body = text[m.end():end.start() if end else len(text)]
                err = compile_error(body, path, start)
                if err:
                    bad.append((rel, f"Python heredoc, {err}"))
            for m in DASH_C.finditer(text):
                err = compile_error(m.group(1), path, text.count("\n", 0, m.start(1)))
                if err:
                    bad.append((rel, f"python3 -c block, {err}"))
    settings = os.path.join(root, ".claude", "settings.json")
    if os.path.exists(settings):
        try:
            json.load(open(settings, encoding="utf-8"))
        except ValueError as e:
            bad.append((".claude/settings.json", f"not valid JSON ({e})"))
    return bad


def main():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    cmd = (d.get("tool_input") or {}).get("command", "") or ""
    if "push" not in cmd:
        return 0
    if not PUSH.search(shell_text.bare(cmd)):
        return 0
    here = shell_text.folder(cmd, "git push", d.get("cwd", "")) or d.get("cwd", "") or os.getcwd()
    root = git(here, "rev-parse", "--show-toplevel")
    if not root:
        return 0
    ours = git(HOOKS, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if ours and git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") == ours:
        import lessons
        if lessons.gate(d.get("session_id", "")) == 2:
            return 2
    bad = hook_problems(root)
    if bad:
        print("gate: a hook does not parse, so it fails on every run. Fix it before pushing:", file=sys.stderr)
        for rel, err in bad[:5]:
            print(f"  {rel}: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
