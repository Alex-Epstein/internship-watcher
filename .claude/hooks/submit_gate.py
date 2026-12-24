#!/usr/bin/env python3
"""Submit gate: no application is submitted until Alex has SEEN the filled form.

Prose rules failed twice: an urgent
"SUBMIT X" order was read as the go before he had looked at the answers. This
hook makes the rule mechanical (playbook item 23, "next rung").

Three modes:
  submit_gate.py prompt   UserPromptSubmit hook: records each prompt Alex sends.
  submit_gate.py tool     PreToolUse hook on browser tools: blocks a submit click
                          unless a go was given AFTER the review was shown.
  submit_gate.py shown "<what>" --resume <pdf> [--europe]
                          Run by Claude right after showing Alex the filled form
                          (screenshot + resume + answers list). Runs presubmit.py
                          first (1 page, required resume content, Europe rules
                          from a private rules file) and REFUSES the
                          mark (exit 2) if a check fails. A form with no resume
                          field: --no-resume "<why>".

A go = a prompt sent after the latest `shown` mark that contains go / submit /
send it / yes. It is single use: one go, one submit. State lives outside the
public repo, in ~/.claude/state/submit-gate.json.
"""
import json, os, re, sys, time

# SUBMIT_GATE_STATE_DIR lets the tests run without touching the real state.
_DIR = os.environ.get("SUBMIT_GATE_STATE_DIR") or os.path.expanduser("~/.claude/state")
STATE = os.path.join(_DIR, "submit-gate.json")
LOG = os.path.join(_DIR, "submit-gate.log")
SHOWN_TTL = 6 * 3600  # a review older than 6 hours no longer counts

SUBMIT_RE = re.compile(
    r"\b(submit\w*|send(s|ing)?\s+(the\s+|my\s+)?application|apply\s+now|"
    r"finish(es)?\s+(the\s+)?application|complete(s)?\s+(the\s+)?application)\b", re.I)
JS_CLICK_RE = re.compile(r"\.click\(|requestSubmit|\.submit\(|dispatchEvent", re.I)
GO_RE = re.compile(r"\b(go|submit\w*|send\s+it|yes|yep|yup|ship\s+it|do\s+it)\b", re.I)
CLICKS = {"left_click", "double_click", "triple_click", "right_click"}


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def save(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(s, f)


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def actions(tool_name, ti):
    """Flatten a browser tool call into (kind, action, text) tuples."""
    base = tool_name.rsplit("__", 1)[-1]
    if base == "browser_batch":
        out = []
        for a in ti.get("actions") or []:
            out += actions("x__" + str(a.get("name", "")), a.get("input") or {})
        return out
    if base == "computer":
        return [("computer", ti.get("action", ""), str(ti.get("action_summary", "")))]
    if base == "javascript_tool":
        return [("js", "", str(ti.get("text", "")))]
    if base == "form_input":
        return [("form", "", str(ti.get("action_summary", "")) + " " + str(ti.get("value", "")))]
    return []


def is_submit(kind, action, text):
    if kind == "computer" and action in CLICKS:
        return bool(SUBMIT_RE.search(text))
    if kind == "js":
        return bool(SUBMIT_RE.search(text) and JS_CLICK_RE.search(text))
    if kind == "form":
        return bool(SUBMIT_RE.search(text))
    return False


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    s = load()
    now = time.time()

    if mode == "shown":
        args = sys.argv[2:]
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import presubmit
            verdict = presubmit.report(args)
            opts = presubmit.parse(args)
        except Exception as e:  # a broken checklist must not wave a submit through
            print(f"submit gate: presubmit.py could not run ({type(e).__name__}: {e}). "
                  "Fix .claude/hooks/presubmit.py; shown mark NOT recorded.")
            return 2
        what = opts["name"] or "(unnamed)"
        if verdict != 0:
            log(f"REFUSED shown for {what!r}: presubmit failed")
            print(f"submit gate: shown mark for '{what}' REFUSED by the presubmit checklist. "
                  "Fix the FAIL lines (right resume, re-filled form), show Alex again, then rerun.")
            return 2
        s["shown"] = {"t": now, "what": what, "resume": opts["resume"], "no_resume": opts["no_resume"]}
        s.pop("go", None)
        save(s)
        log(f"SHOWN {what!r} resume={opts['resume']!r}")
        print(f"submit gate: review of '{what}' marked shown; waiting for Alex's go.")
        return 0

    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0  # never block on a malformed payload

    if mode == "prompt":
        p = str(data.get("prompt", ""))
        sh = s.get("shown")
        if sh and now - sh["t"] < SHOWN_TTL and GO_RE.search(p):
            s["go"] = {"t": now, "for": sh["what"], "prompt": p[:200]}
            save(s)
            log(f"GO recorded for {sh['what']!r}: {p[:120]!r}")
        return 0

    if mode == "tool":
        tool = str(data.get("tool_name", ""))
        hits = [a for a in actions(tool, data.get("tool_input") or {}) if is_submit(*a)]
        if not hits:
            return 0
        sh, go = s.get("shown"), s.get("go")
        ok = bool(sh and go and go["t"] > sh["t"] and now - sh["t"] < SHOWN_TTL)
        if ok:
            s.pop("go", None)  # single use
            s.pop("shown", None)
            save(s)
            log(f"ALLOWED submit for {sh['what']!r}")
            return 0
        log(f"BLOCKED {tool}: {hits[0][2][:120]!r}")
        sys.stderr.write(
            "SUBMIT GATE: blocked. Alex has not given a go AFTER seeing this filled form.\n"
            "An order like 'SUBMIT X' sent before he saw the answers is NOT a go.\n"
            "Do this: screenshot the filled form, send the exact resume PDF, list every answer,\n"
            "then run: python3 \"$CLAUDE_PROJECT_DIR\"/.claude/hooks/submit_gate.py shown \"<firm + program>\" --resume <pdf> [--europe]\n"
            "(it runs the presubmit checklist first and refuses the mark if the resume fails it)\n"
            "and stop. His next message containing go / submit / yes unlocks ONE submit.\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
