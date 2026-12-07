#!/bin/bash
# UserPromptSubmit: append Alex's prompt, verbatim + redacted, to docs/prompt-log/YYYY-MM.md.
# The log is GITIGNORED (public repo). Prints nothing to stdout (it would be injected
# into context). Every failure path exits 0 so logging can never block a turn.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
PAYLOAD=$(cat) || exit 0
export PAYLOAD
python3 - <<'PY' >/dev/null 2>&1
import json, os, sys
sys.path.insert(0, ".claude/hooks")
from prompt_log_lib import redact, is_noise, log_path, branch, stamp
try:
    p = json.loads(os.environ.get("PAYLOAD", "{}")).get("prompt", "")
except Exception:
    p = None
if p is not None and p.strip() and is_noise(p):
    sys.exit(0)
body = redact(p) if p and p.strip() else "_(hook could not read the prompt payload)_"
with open(log_path(), "a") as f:
    f.write(f"\n---\n\n## {stamp()} · `{branch()}`\n\n~~~~text\n{body}\n~~~~\n")
PY
exit 0
