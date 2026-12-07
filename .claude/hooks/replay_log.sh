#!/bin/bash
# SessionStart: after a compaction or resume, print Alex's last 3 prompts verbatim and
# the start of the last reply from docs/prompt-log, so the summary can be checked
# against the source. stdout here IS meant for context. Exit 0 always.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
PAYLOAD=$(cat) || exit 0
export PAYLOAD
python3 - <<'PY' 2>/dev/null
import glob, json, os, re
try:
    src = json.loads(os.environ.get("PAYLOAD", "{}")).get("source", "")
except Exception:
    src = ""
if src not in ("compact", "resume"):
    raise SystemExit
files = sorted(glob.glob("docs/prompt-log/*.md"))
if not files:
    raise SystemExit
text = "".join(open(f).read() for f in files[-2:])
prompts = [(h, b) for h, b in re.findall(r"^## ([^\n]+)\n\n~~~~text\n(.*?)\n~~~~", text, re.S | re.M)
           if not b.lstrip().startswith("<task-notification")]
replies = re.findall(r"^### Claude replied · ([^\n]+)\n\n~~~~text\n(.*?)\n~~~~", text, re.S | re.M)
out = ["PROMPT LOG REPLAY (docs/prompt-log): Alex's last prompts, verbatim."]
for h, b in prompts[-3:]:
    out.append(f"\n## {h}\n" + "\n".join(b.splitlines()[:60]))
if replies:
    h, b = replies[-1]
    out.append(f"\n### Last reply ({h}), first 25 lines\n" + "\n".join(b.splitlines()[:25]))
out.append("\nThe compaction summary is a paraphrase; this log is the source. If they disagree, the log wins.")
print("\n".join(out))
PY
exit 0
