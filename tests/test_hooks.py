"""Tests for the Claude Code hooks in .claude/hooks (local only; no network).

Each blocking behavior is tested both ways: the bad case is refused (exit 2)
and the good case runs (exit 0). Every test points the hooks' state at a temp
folder (LESSONS_QUEUE, SUBMIT_GATE_STATE_DIR, PRESUBMIT_RULES...), so the real
lesson queue, memory and submit gate are never touched. PDFs are generated
here; no resume or other private file is read.
"""
import json, os, subprocess, sys, time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / ".claude" / "hooks"
sys.path.insert(0, str(HOOKS))
import lessons  # noqa: E402
import presubmit  # noqa: E402

SID = "test-session-1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = dict(os.environ)
    e.update({
        "LESSONS_QUEUE": str(tmp_path / "queue.jsonl"),
        "LESSONS_MEMORY_DIR": str(tmp_path / "memory"),
        "LESSONS_PERSONAL_FILE": str(tmp_path / "how-i-work.md"),
        "SUBMIT_GATE_STATE_DIR": str(tmp_path / "state"),
        "PRESUBMIT_RULES": str(tmp_path / "rules.json"),
        "CLAUDE_CODE_SESSION_ID": SID,
    })
    for k in ("LESSONS_QUEUE", "LESSONS_MEMORY_DIR", "LESSONS_PERSONAL_FILE", "PRESUBMIT_RULES"):
        monkeypatch.setenv(k, e[k])
    return e


def run(args, env, stdin=None):
    r = subprocess.run(args, input=json.dumps(stdin) if isinstance(stdin, dict) else stdin,
                       capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    return r.returncode, r.stdout + r.stderr


def gate(env, command, session=SID, cwd=str(ROOT)):
    payload = {"session_id": session, "cwd": cwd, "tool_name": "Bash", "tool_input": {"command": command}}
    return run(["bash", str(HOOKS / "gate.sh")], env, payload)


def capture(env, prompt, session=SID):
    return run([sys.executable, str(HOOKS / "lessons.py"), "capture"], env,
               {"session_id": session, "prompt": prompt})


# ---------- lesson detection ----------

@pytest.mark.parametrize("text", [
    "NEVER NEVER DO THAT AGAIN",
    "HARD RULE: tailor every resume",
    "did u forget the master rule",
    "i told you to check the form first",
    "why did u skip the linkedin field",
    "never submit without me looking",
    "always add the second school for europe programs",
    "U BETTER REMEMBER THIS MOMENT THE REST OF UR LIFE",
    "from now on put the deadline in the subject",
])
def test_lesson_detected(text):
    assert lessons.looks_like_lesson(text)


@pytest.mark.parametrize("text", [
    "does the digest always show the count?",
    "apply to the IMC and HRT programs today",
    "can you check the board for new roles",
    "looks good go",
    'he wrote "never again" in the email',
])
def test_not_a_lesson(text):
    assert not lessons.looks_like_lesson(text)


def test_capture_ignores_harness_messages(env):
    rc, out = capture(env, "<task-notification>you never saved it</task-notification>")
    assert rc == 0 and not lessons.open_items(SID)
    rc, out = capture(env, "<system-reminder>never do X</system-reminder>")
    assert rc == 0 and not lessons.open_items(SID)


def test_capture_never_blocks_on_garbage(env):
    rc, _ = run([sys.executable, str(HOOKS / "lessons.py"), "capture"], env, "not json")
    assert rc == 0


# ---------- push gate: lessons ----------

def test_push_blocked_with_pending_lesson_then_allowed_after_memory(env, tmp_path):
    rc, out = capture(env, "NEVER NEVER DO THAT AGAIN, add the second school")
    assert rc == 0 and "Unsaved correction" in out
    rc, out = gate(env, "git push origin main")
    assert rc == 2 and "never saved" in out
    rc, out = run([sys.executable, str(HOOKS / "lessons.py"), "memory", "second-school-rule",
                   "Add the second school on every Europe form", "--text", "Rule. **Why:** test."], env)
    assert rc == 0, out
    mem = tmp_path / "memory"
    assert (mem / "second-school-rule.md").read_text().startswith("---\nname: second-school-rule")
    assert "(second-school-rule.md)" in (mem / "MEMORY.md").read_text()
    rc, out = gate(env, "git push origin main")
    assert rc == 0, out


def test_push_allowed_after_none_and_other_session_not_blocked(env):
    capture(env, "i told you to stop doing that")
    assert gate(env, "git push", session="other-session")[0] == 0
    assert gate(env, "git push")[0] == 2
    rc, out = run([sys.executable, str(HOOKS / "lessons.py"), "none", "a one-off, not a rule"], env)
    assert rc == 0, out
    assert gate(env, "git push")[0] == 0


def test_saved_needs_a_file_changed_after_the_correction(env, tmp_path):
    old = tmp_path / "old.md"
    old.write_text("x")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    capture(env, "HARD RULE: check the page count")
    rc, out = run([sys.executable, str(HOOKS / "lessons.py"), "saved", str(old)], env)
    assert rc != 0 and "has not changed" in out
    old.write_text("x\nthe rule")
    rc, out = run([sys.executable, str(HOOKS / "lessons.py"), "saved", str(old)], env)
    assert rc == 0 and gate(env, "git push")[0] == 0


@pytest.mark.parametrize("command", [
    "ls -la",
    'git commit -m "remember to git push later"',
    "python3 sync_status.py --push --quiet",
    "python3 save_state.py",
    "echo 'git push' > notes.txt",
])
def test_not_a_push_never_blocked(env, command):
    capture(env, "NEVER NEVER skip the review")
    assert gate(env, command)[0] == 0


@pytest.mark.parametrize("command", [
    "git push",
    "cd /tmp && git -C " + str(ROOT) + " push origin main",
    "git add -A && git commit -m x && git push",
    "bash -c 'git push'",
])
def test_real_pushes_are_seen(env, command):
    capture(env, "NEVER NEVER skip the review")
    assert gate(env, command)[0] == 2


# ---------- push gate: hook syntax ----------

@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / ".claude" / "hooks").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    (r / ".claude" / "settings.json").write_text("{}")
    (r / ".claude" / "hooks" / "ok.sh").write_text("#!/bin/bash\necho ok\n")
    return r


@pytest.mark.parametrize("name,body,expect", [
    ("bad.sh", "#!/bin/bash\nif true; then\necho x\n", "bad.sh"),
    ("bad.py", "x = 1\ndef f(:\n    pass\n", "line 2"),
    ("heredoc.sh", "#!/bin/bash\npython3 - <<'PY'\nimport os\nprint('x'\nPY\nexit 0\n", "Python heredoc, line"),
    ("dashc.sh", "#!/bin/bash\npython3 -c 'import sys\nif True print(1)'\n", "python3 -c block"),
])
def test_push_blocked_by_broken_hook(env, repo, name, body, expect):
    assert gate(env, f"cd {repo} && git push")[0] == 0
    (repo / ".claude" / "hooks" / name).write_text(body)
    rc, out = gate(env, f"cd {repo} && git push")
    assert rc == 2 and name in out and expect in out, out
    (repo / ".claude" / "hooks" / name).unlink()
    assert gate(env, f"cd {repo} && git push")[0] == 0


def test_push_blocked_by_broken_settings(env, repo):
    (repo / ".claude" / "settings.json").write_text("{nope")
    rc, out = gate(env, f"cd {repo} && git push")
    assert rc == 2 and "settings.json" in out


def test_this_repos_hooks_all_parse():
    import push_gate
    assert push_gate.hook_problems(str(ROOT)) == []


def test_gate_fails_closed_for_push_when_gate_is_broken(env, tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "gate.sh").write_text((HOOKS / "gate.sh").read_text())
    (hooks / "push_gate.py").write_text("this is not python(\n")
    payload = {"session_id": SID, "cwd": str(ROOT), "tool_input": {"command": "git push"}}
    assert run(["bash", str(hooks / "gate.sh")], env, payload)[0] == 2
    payload["tool_input"]["command"] = "ls"
    assert run(["bash", str(hooks / "gate.sh")], env, payload)[0] == 0


# ---------- presubmit ----------

def make_pdf(path, pages):
    """A minimal valid PDF, one text line per page (pypdf can read it back)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    f"/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    Path(path).write_bytes(out.encode("latin-1"))
    return str(path)


RULES = {"max_pages": 1,
         "require": [{"pattern": "Acme Labs", "why": "current job"}],
         "europe_require": [{"pattern": "Exchange U|XU", "why": "Europe second school"}],
         "reminders": ["check the profile links"], "europe_reminders": ["second school on the form"]}


@pytest.fixture
def pdfs(tmp_path, env):
    pytest.importorskip("pypdf")
    (tmp_path / "rules.json").write_text(json.dumps(RULES))
    return {
        "good": make_pdf(tmp_path / "good.pdf", ["Jane Doe Acme Labs Intern"]),
        "good_eu": make_pdf(tmp_path / "eu.pdf", ["Jane Doe Acme Labs Exchange U Madrid"]),
        "two_pages": make_pdf(tmp_path / "two.pdf", ["Jane Doe Acme Labs", "page two"]),
        "no_job": make_pdf(tmp_path / "nojob.pdf", ["Jane Doe Intern"]),
    }


def presub(env, *args):
    return run([sys.executable, str(HOOKS / "presubmit.py"), *args], env)


def test_presubmit_pass(env, pdfs):
    rc, out = presub(env, "Firm Program", "--resume", pdfs["good"])
    assert rc == 0 and "RESULT: pass" in out and "check the profile links" in out
    assert "second school on the form" not in out


def test_presubmit_refuses_two_pages(env, pdfs):
    rc, out = presub(env, "Firm Program", "--resume", pdfs["two_pages"])
    assert rc == 2 and "2 pages" in out


def test_presubmit_refuses_missing_required_text(env, pdfs):
    rc, out = presub(env, "Firm Program", "--resume", pdfs["no_job"])
    assert rc == 2 and "Acme Labs" in out


@pytest.mark.parametrize("args", [["Firm Program", "--europe"], ["Firm Program London"],
                                  ["Firm Connect - EU/UK"], ["Firm EMEA Insight"]])
def test_presubmit_refuses_europe_without_second_school(env, pdfs, args):
    rc, out = presub(env, *args, "--resume", pdfs["good"])
    assert rc == 2 and "Europe application" in out and "second school on the form" in out


def test_presubmit_europe_pass_and_override(env, pdfs):
    assert presub(env, "Firm London", "--resume", pdfs["good_eu"])[0] == 0
    assert presub(env, "Firm London", "--resume", pdfs["good"], "--no-europe", "US cohort only")[0] == 0
    assert presub(env, "Firm London", "--resume", pdfs["good"], "--no-europe", "")[0] == 2


def test_presubmit_resume_required_unless_reason(env, pdfs, tmp_path):
    assert presub(env, "Firm Program")[0] == 2
    assert presub(env, "Firm Program", "--no-resume", "")[0] == 2
    assert presub(env, "Firm Program", "--no-resume", "form has no upload")[0] == 0
    assert presub(env, "Firm Program", "--resume", str(tmp_path / "missing.pdf"))[0] == 2


def test_presubmit_without_rules_file_warns_only(env, tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", ["anything"])
    os.environ.pop("PRESUBMIT_RULES", None)
    e = dict(env, PRESUBMIT_RULES=str(tmp_path / "nope.json"))
    rc, out = presub(e, "Firm Program", "--resume", pdf)
    assert rc == 0 and "no rules file" in out


def test_page_count_without_pypdf_raw_fallback(tmp_path):
    pdf = make_pdf(tmp_path / "three.pdf", ["a", "b", "c"])
    raw = open(pdf, "rb").read()
    import re
    assert len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", raw)) == 3


# ---------- submit gate ----------

def sg(env, mode, *args, stdin=None):
    return run([sys.executable, str(HOOKS / "submit_gate.py"), mode, *args], env, stdin)


def click(summary="Submits the application"):
    return {"tool_name": "mcp__claude-in-chrome__computer",
            "tool_input": {"action": "left_click", "action_summary": summary}}


def test_submit_gate_shown_refused_when_presubmit_fails(env, pdfs):
    rc, out = sg(env, "shown", "Firm London", "--resume", pdfs["good"])
    assert rc == 2 and "REFUSED" in out
    assert not (Path(env["SUBMIT_GATE_STATE_DIR"]) / "submit-gate.json").exists()
    sg(env, "prompt", stdin={"prompt": "go"})
    assert sg(env, "tool", stdin=click())[0] == 2


def test_submit_gate_full_flow(env, pdfs):
    assert sg(env, "tool", stdin=click())[0] == 2                      # no review yet
    rc, out = sg(env, "shown", "Firm Program", "--resume", pdfs["good"])
    assert rc == 0 and "marked shown" in out
    assert sg(env, "tool", stdin=click())[0] == 2                      # shown, no go
    sg(env, "prompt", stdin={"prompt": "looks good go"})
    assert sg(env, "tool", stdin=click())[0] == 0                      # go after shown
    assert sg(env, "tool", stdin=click())[0] == 2                      # single use
    assert sg(env, "tool", stdin=click("Opens the Filters menu"))[0] == 0  # not a submit


# ---------- session start ----------

def test_session_start_reads_live_files(env, tmp_path):
    root = tmp_path / "w"
    (root / "recruiting").mkdir(parents=True)
    (root / "applications.md").write_text(
        "# T\n## Firm A — PREPARED (2026-12-01)\n## Firm B — APPLIED ✅\n## Firm C — NOT YET APPLIED\n"
        "## Firm D — PREPARED · APPLIED ✅ (2026-12-02)\n")
    import datetime
    soon = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    (root / "opportunities.json").write_text(json.dumps({"opportunities": [
        {"id": "a", "name": "Due soon", "deadline": soon},
        {"id": "b", "name": "Done one", "deadline": soon, "status": "applied"},
        {"id": "c", "name": "Far away", "deadline": "2099-01-01"}]}))
    (root / "recruiting" / "APPLY-NOW.md").write_text("# x\n**Last updated: today**\n")
    state = Path(env["SUBMIT_GATE_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    (state / "submit-gate.json").write_text(json.dumps({"shown": {"t": time.time(), "what": "Firm A"}}))
    rc, out = run([sys.executable, str(HOOKS / "session_start.py")], dict(env, WATCHER_ROOT=str(root)),
                  {"source": "startup"})
    assert rc == 0
    assert "Firm A" in out and "Firm C" in out and "Firm B" not in out and "Firm D" not in out
    assert "Due soon" in out and "Done one" not in out and "Far away" not in out
    assert "Last updated: today" in out and "PENDING shown mark for 'Firm A'" in out
    assert len(out.strip().splitlines()) <= 40


def test_session_start_never_fails(env, tmp_path):
    rc, out = run([sys.executable, str(HOOKS / "session_start.py")],
                  dict(env, WATCHER_ROOT=str(tmp_path / "missing")), "garbage")
    assert rc == 0 and "not found" in out
