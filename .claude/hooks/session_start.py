#!/usr/bin/env python3
"""session_start.py: SessionStart hook. Puts the live recruiting status in
front of Claude, read from the files themselves, never from memory or a
summary ("a status is re-derived, never recalled": FXE-Tennis, 2026-10-16,
when a "still open" list named work done that same day). Ported 2026-12-24.

Prints, from live files only (all private, gitignored, read at run time):
  - applications.md sections whose header says PREPARED / not submitted
  - opportunities.json items due in the next 14 days, not applied or dismissed
  - the "Last updated" line of recruiting/APPLY-NOW.md and its age
  - the submit gate's state (a shown mark waiting for a go, an unused go)
  - unsaved lessons from any chat (lessons.py)
Under ~40 lines. stdout goes into Claude's context. Always exits 0.
WATCHER_ROOT and SUBMIT_GATE_STATE_DIR override the paths (tests).
"""
import datetime, json, os, re, sys, time

HOOKS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("WATCHER_ROOT") or os.path.dirname(os.path.dirname(HOOKS))
MAX_LINES = 40
OPEN_HDR = re.compile(r"(?i)\bNOT\s+(YET\s+)?(SUBMITTED|APPLIED)\b|\bPREPARED\b")
DONE_HDR = re.compile(r"(?i)(?<!NOT YET )(?<!NOT )\b(APPLIED|SUBMITTED)\b|\bSKIPPED\b|\bREJECTED\b|\bWITHDRAWN\b|\bOFFER\b")


def section(title, rows, limit):
    if not rows:
        return []
    out = [f"{title} ({len(rows)}):"] + ["  - " + r for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"  ... and {len(rows) - limit} more")
    return out


def prepared():
    path = os.path.join(ROOT, "applications.md")
    if not os.path.exists(path):
        return ["applications.md: not found (unknown, not empty)"]
    rows = []
    for line in open(path, encoding="utf-8", errors="replace"):
        if line.startswith("## "):
            h = line[3:].strip()
            if OPEN_HDR.search(h) and not DONE_HDR.search(OPEN_HDR.sub("", h)):
                rows.append(h[:110])
    return section("PREPARED / not submitted (applications.md headers)", rows, 8) or \
        ["PREPARED / not submitted: none (applications.md headers)"]


def due_soon(today):
    path = os.path.join(ROOT, "opportunities.json")
    try:
        items = json.load(open(path, encoding="utf-8")).get("opportunities", [])
    except Exception as e:
        return [f"opportunities.json: could not read ({type(e).__name__}), so deadlines are unknown"]
    rows = []
    for o in items:
        if (o.get("status") or "") in ("applied", "dismissed"):
            continue
        try:
            dl = datetime.date.fromisoformat(str(o.get("deadline"))[:10])
        except ValueError:
            continue
        days = (dl - today).days
        if 0 <= days <= 14:
            tag = f", {o['status']}" if o.get("status") else ""
            rows.append((days, f"{dl:%b %d} ({'TODAY' if days == 0 else f'{days}d'}{tag}): {o.get('name', o.get('id'))}"[:120]))
    rows = [r for _, r in sorted(rows)]
    return section("Deadlines in 14 days, not applied/dismissed (opportunities.json)", rows, 12) or \
        ["Deadlines in 14 days: none open (opportunities.json)"]


def apply_now(now):
    path = os.path.join(ROOT, "recruiting", "APPLY-NOW.md")
    if not os.path.exists(path):
        return ["APPLY-NOW.md: not found"]
    age = (now - os.path.getmtime(path)) / 86400
    for line in open(path, encoding="utf-8", errors="replace"):
        if "Last updated" in line:
            text = re.sub(r"[*_]", "", line).strip()
            return [f"APPLY-NOW.md ({age:.1f} days since the file changed): {text[:170]}" + ("..." if len(text) > 170 else "")]
    return [f"APPLY-NOW.md: no 'Last updated' line ({age:.1f} days since the file changed)"]


def submit_gate(now):
    d = os.environ.get("SUBMIT_GATE_STATE_DIR") or os.path.expanduser("~/.claude/state")
    try:
        s = json.load(open(os.path.join(d, "submit-gate.json")))
    except FileNotFoundError:
        return ["Submit gate: no pending shown mark"]
    except Exception:
        return ["Submit gate: state file unreadable"]
    sh, go = s.get("shown"), s.get("go")
    if not sh:
        return ["Submit gate: no pending shown mark"]
    mins = int((now - sh.get("t", 0)) / 60)
    if mins > 6 * 60:
        return [f"Submit gate: expired shown mark for '{sh.get('what')}' ({mins // 60} h old, no longer counts)"]
    if go and go.get("t", 0) > sh.get("t", 0):
        return [f"Submit gate: GO recorded for '{sh.get('what')}' ({mins} min ago), one submit unlocked and unused"]
    return [f"Submit gate: PENDING shown mark for '{sh.get('what')}' ({mins} min ago), waiting for the go"]


def lessons_report():
    import io, contextlib
    sys.path.insert(0, HOOKS)
    import lessons
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        lessons.report()
    return buf.getvalue().rstrip().splitlines()


def main():
    now = time.time()
    today = datetime.date.today()
    out = ["## Recruiting live status (re-derived from files just now; trust this over any summary)"]
    for part in (prepared, lambda: due_soon(today), lambda: apply_now(now), lambda: submit_gate(now), lessons_report):
        try:
            out += part()
        except Exception as e:
            out.append(f"(a status line failed: {type(e).__name__}: {e})")
    if len(out) > MAX_LINES:
        out = out[:MAX_LINES - 1] + [f"... {len(out) - MAX_LINES + 1} lines cut"]
    print("\n".join(out))


if __name__ == "__main__":
    try:
        sys.stdin.read() if not sys.stdin.isatty() else None
        main()
    except Exception as e:
        print(f"(session_start.py failed: {type(e).__name__}: {e})")
    sys.exit(0)
