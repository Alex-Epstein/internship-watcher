#!/bin/bash
# gate.sh: PreToolUse hook on Bash. All the rules live in push_gate.py; this
# wrapper only decides what happens when that file cannot run.
#   exit 0 from push_gate.py: the command runs.
#   exit 2: refused, its message goes to Claude.
#   anything else (python3 missing, push_gate.py broken by an edit): a
#   command that looks like a git push is refused, so a broken gate cannot
#   wave a push through; every other command runs (a hook never blocks work
#   it is not about).
input=$(cat)
hooks=$(cd "$(dirname "$0")" && pwd)
out=$(printf '%s' "$input" | python3 "$hooks/push_gate.py" 2>&1)
rc=$?
[ "$rc" -eq 0 ] && exit 0
if [ "$rc" -eq 2 ]; then
  printf '%s\n' "$out" >&2
  exit 2
fi
case "$input" in
  *git*push*)
    echo "gate: .claude/hooks/push_gate.py could not run (exit $rc), so this push cannot be checked. Fix it first:" >&2
    printf '%s\n' "$out" | tail -4 >&2
    exit 2 ;;
esac
exit 0
