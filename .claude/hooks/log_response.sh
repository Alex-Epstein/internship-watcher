#!/bin/bash
# Stop: append Claude's final reply text for the turn (text blocks only, no tool calls
# or thinking) under the prompt in docs/prompt-log/YYYY-MM.md. Gitignored. Silent; exit 0.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
PAYLOAD=$(cat) || exit 0
export PAYLOAD
python3 - <<'PY' >/dev/null 2>&1
import json, os, sys, datetime
sys.path.insert(0, ".claude/hooks")
from prompt_log_lib import redact, log_path
d = json.loads(os.environ.get("PAYLOAD", "{}"))
if d.get("stop_hook_active"):
    sys.exit(0)
last = None
with open(d["transcript_path"]) as f:
    for line in f:
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("type") != "assistant":
            continue
        c = (e.get("message") or {}).get("content") or []
        txt = "\n\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text").strip()
        if txt:
            last = txt
if last:
    t = datetime.datetime.now().astimezone().strftime("%H:%M:%S %Z")
    with open(log_path(), "a") as f:
        f.write(f"\n### Claude replied · {t}\n\n~~~~text\n{redact(last)}\n~~~~\n")
PY
exit 0
