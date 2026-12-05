#!/bin/bash
# UserPromptSubmit: append every prompt Alex types, verbatim, to
# recruiting/prompt-log/YYYY-MM.md (gitignored, private). Adapted from the
# FXE-Tennis hook (2026-12-05): "your memory needs to be very robust".
# Prints nothing (stdout would be injected into context). Never blocks: exit 0.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
LOG_DIR="recruiting/prompt-log"; mkdir -p "$LOG_DIR" 2>/dev/null || exit 0
PAYLOAD=$(cat) || exit 0
export PAYLOAD
python3 - "$LOG_DIR/$(date +%Y-%m).md" <<'PY' 2>/dev/null
import json, re, sys, datetime
try:
    import os
    p = json.loads(os.environ.get("PAYLOAD", "{}")).get("prompt", "")
except Exception:
    sys.exit(0)
if not p.strip() or p.lstrip().startswith("<task-notification"):
    sys.exit(0)
red = [
    (r"\b\d{3}-\d{2}-\d{4}\b", "[SSN]"),
    (r"\b(?:\d[ -]?){13,19}\b", "[CARD/ACCT]"),
    (r"\b(sk|rk|pk)_(live|test)_[A-Za-z0-9]{8,}", "[STRIPE KEY]"),
    (r"whsec_[A-Za-z0-9]+", "[WEBHOOK SECRET]"),
    (r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "[JWT]"),
    (r"(?i)(password|passcode|pw)\s*[:=]\s*\S+", r"\1: [REDACTED]"),
]
for pat, rep in red:
    p = re.sub(pat, rep, p)
ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
with open(sys.argv[1], "a") as f:
    f.write(f"\n## {ts}\n~~~~text\n{p}\n~~~~\n")
PY
exit 0
