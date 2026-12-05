#!/bin/bash
# PostToolUse hook: when ANY Claude session in this repo edits applications.md,
# copy status into opportunities.json and push (in the background, so the
# editing session never waits on git). Log: .backups/sync.log
input=$(cat)
path=$(printf '%s' "$input" | python3 -c 'import sys,json
try: print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))
except Exception: print("")')
case "$path" in
  *internship-watcher/applications.md|*internship-watcher/opportunities.json)
    cd "$(dirname "$0")/../.." || exit 0
    mkdir -p .backups
    ( flock -n .backups/.sync.lock python3 sync_status.py --push --quiet 2>/dev/null \
      || python3 sync_status.py --push --quiet ) >> .backups/sync.log 2>&1 &
    ;;
esac
exit 0
