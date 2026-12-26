"""Print the file a tool call edited, from the hook's JSON on stdin.
In its own file since 2026-12-26: Python inside shell quotes breaks silently
when someone types an apostrophe in it (FXE, 2026-10-04 and 2026-12-06)."""
import json
import sys

try:
    print((json.load(sys.stdin).get("tool_input") or {}).get("file_path") or "")
except Exception as e:
    print(f"edited_path.py: {e}", file=sys.stderr)
    print("")
