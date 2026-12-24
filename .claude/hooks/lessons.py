#!/usr/bin/env python3
"""lessons.py: a correction is saved in the turn it is given, or the push waits.

Ported from the FXE-Tennis repo's scripts/lessons.py (2026-12-24). There, a
prose rule ("save corrections to memory") was followed only when the model
thought of it; here the same rule broke on the highest-stakes work: a rule
already written down was missed on an application, and the person had to
repeat it in capitals. A mechanism, not a discipline.

  capture   UserPromptSubmit hook. Spots a correction or a standing rule in
            the person's own words, queues it, and tells Claude how to close
            it. Prints nothing when there is nothing open.
  gate SID  called by push_gate.py: exit 2 while session SID has one open.
  report    called by session_start.py: open ones from any session.
  list      every open one, with ids.

Closing one (what Claude runs, in the same turn):
  memory <slug> "<one line>" (--body FILE | --text "...")
            writes <memory dir>/<slug>.md and its MEMORY.md index line
  personal "<rule, why, date>"
            one line in ~/.claude/rules/how-i-work.md (every project)
  saved <path>     already written elsewhere (CLAUDE.md, a memory file...);
                   the file must have changed after the correction came in
  none "<why>"     not a lesson (a one-off instruction, a false alarm)
  Add --for ID when more than one is open.

Private by design: the queue holds the person's words, so it lives inside
.git (never pushed, shared by every worktree), and the memory dir is outside
the repo. Nothing personal is in this file; the repo is public.

Env overrides (tests): LESSONS_QUEUE, LESSONS_MEMORY_DIR, LESSONS_PERSONAL_FILE.
"""
import json, os, re, subprocess, sys, time

ME = os.path.abspath(__file__)
REPO = os.path.dirname(os.path.dirname(os.path.dirname(ME)))

# Read one sentence at a time. A quoted line is somebody else's. WEAK words
# are ordinary in a question ("does it always show the count?"); the rest are
# corrections however they are put.
WEAK = re.compile(r"(?i)\b(always|never|every ?time|next time|in (the )?future|from now)\b")
CORRECTION = re.compile(r"""(?ix)\b(
    from\ now\ on | going\ forward | hard\ rule | master\ rule | new\ rule | (?-i:RULE)\b
  | never\W+never | remember\ (this|that|to) | (write|put|save)\ (this|that|it)\ (down|in)
  | stop\ (\w+ing|the) | (do\ ?n[o'’]?t|dont)\ (ever|do\ that|ask|assume|say|make|forget)
  | i\ (already\ )?told\ (you|u) | (you|u)\ (keep|forgot|missed|skipped|better)
  | (you|u)\ need\ to\ (stop|always|remember)
  | did\ (you|u)\ (not\ |even\ |really\ |just\ )?(forget|miss|skip|read|check|look)
  | i\ keep\ (asking|telling|having) | having\ to\ (prod|remind|repeat|ask\ again)
  | how\ many\ times | (you|u)\ should(n['’]?t|\ not|\ always|\ never|\ have|['’]?ve)
  | (that['’]?s|thats|ur|you['’]?re|you\ were)\ (wrong|not\ (right|what))
  | not\ what\ i | make\ sure\ (you|u) | (instead\ of|before)\ (you\ |u\ )?(assum|guess)\w*
  | why\ (did|didn['’]?t|didnt|would|wd|tf)\ (you|u) | why\ (are|r)\ (you|u)\ (still|always)
)""")
# Shouting: several capitalised words in one sentence. Acronyms are not shouting.
ACRONYMS = set("""SWE SDE NYC USA PDF ATS GPA API CLI MCP LLM JSON HTML URL CEO CTO ETA ASAP FYI EOD
IMC HRT SIG DRW CTC AQR XTX AMS LDN EMEA NVIDIA AWS GCP SQL CSS IOS OK OKAY QT QR ML AI CS CV GT UC
SAT ACT TBD PST EST CET UTC LOL LMAO OMG BTW IDK IMO TLDR PR CI MIT UCLA NASA RA TA JD OA""".split())


def shouting(sentence):
    words = re.findall(r"[A-Za-z']+", sentence)
    caps = [w for w in words if len(w) >= 3 and w.isupper() and w not in ACRONYMS]
    return len(caps) >= 3 and len(caps) * 2 >= len([w for w in words if len(w) >= 3])


def looks_like_lesson(text):
    text = re.sub(r"[\"“][^\"”\n]*[\"”]", '""', text)
    for part in re.finditer(r"[^.!?\n]+[.!?]*", text):
        said = part.group(0)
        m = CORRECTION.search(said) or (None if said.rstrip().endswith("?") else WEAK.search(said))
        if m or shouting(said):
            end = part.start() + (m.end() if m else len(said))
            return " ".join(text[max(0, part.start() - 80):end + 180].split())
    return None


NOT_A_PERSON = ("<scheduled-task", "<task-notification", "<cross-session-message",
                "[SYSTEM NOTIFICATION", "Another Claude session sent a message")


def own_words(prompt):
    """What the person typed: no harness notes, no pasted material."""
    t = re.sub(r"<system-reminder>.*?</system-reminder>", "", prompt or "", flags=re.S)
    t = re.sub(r"<pasted_content\b.*?</pasted_content[^>]*>", " ", t, flags=re.S)
    return t.strip()


def git_common_dir():
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       cwd=REPO, capture_output=True, text=True, timeout=5)
    return r.stdout.strip() if r.returncode == 0 else ""


def queue_file():
    if os.environ.get("LESSONS_QUEUE"):
        path = os.environ["LESSONS_QUEUE"]
    else:
        common = git_common_dir() or os.path.join(os.path.expanduser("~/.claude/state"), "no-git")
        path = os.path.join(common, "watcher-lessons", "queue.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def memory_dir():
    """Claude Code's auto-memory folder for this project's main checkout."""
    if os.environ.get("LESSONS_MEMORY_DIR"):
        return os.environ["LESSONS_MEMORY_DIR"]
    common = git_common_dir()
    main = os.path.dirname(common) if common.endswith("/.git") else REPO
    return os.path.join(os.path.expanduser("~/.claude/projects"), re.sub(r"[^A-Za-z0-9]", "-", main), "memory")


def add(event):
    with open(queue_file(), "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")


def open_items(session=None):
    items = {}
    try:
        lines = open(queue_file(), encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "open":
            items[e["id"]] = e
        else:
            items.pop(e.get("id"), None)
    return [e for e in items.values() if session is None or e.get("session") == session]


def describe(e):
    return f'#{e["id"]} ({time.strftime("%Y-%m-%d %H:%M", time.localtime(e["at"]))}): "{e["text"][:300]}"'


HOW = f"""Close each one before the final reply, in this same turn, with ONE of:
  python3 "{ME}" memory <slug> "<one line>" --text "<rule. **Why:** ... **How to apply:** ...>"
  python3 "{ME}" personal "<rule, and why, dated>"   (how he likes Claude to work, every project)
  python3 "{ME}" saved <path>                        (already written there this turn)
  python3 "{ME}" none "<why it is not a lesson>"
Add --for ID when several are open. git push is refused while this session has one open.
In the reply, say in one line what was saved and where."""


def capture():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return
    raw = d.get("prompt", "") or ""
    text = own_words(raw)
    session = d.get("session_id", "")
    if text and not text.startswith(NOT_A_PERSON):
        snippet = looks_like_lesson(text)
        if snippet:
            add({"event": "open", "id": time.time_ns() // 1_000_000 % 10_000_000,
                 "at": int(time.time()), "session": session, "text": snippet})
        # How-i-work rule (2026-12-23): long messages get every ask listed.
        if len(text) > 1500:
            print(f"Long message ({len(text)} characters). Before working, list every ask in it, the ones "
                  "typed between or inside pasted blocks too. Before the final reply, check the list: answer "
                  "each one, or say plainly that it is not done.")
    mine = open_items(session)
    if mine:
        print("Unsaved correction or standing rule from this chat (.claude/hooks/lessons.py):")
        for e in mine[-5:]:
            print("  " + describe(e))
        print(HOW)


def gate(session):
    mine = open_items(session)
    if mine:
        print("gate: this session has a correction that was never saved to memory:", file=sys.stderr)
        for e in mine[-5:]:
            print("  " + describe(e), file=sys.stderr)
        print(HOW, file=sys.stderr)
        return 2
    return 0


def report():
    old = open_items()
    if old:
        print(f"UNSAVED LESSONS ({len(old)}), from any chat. Read the prompt log around each time, then close it:")
        for e in old[-5:]:
            print("  " + describe(e)[:220])
        print(f"  close with: python3 .claude/hooks/lessons.py memory|personal|saved|none ... --for ID")


def take_for(args, must=True):
    ids = []
    while "--for" in args:
        i = args.index("--for")
        ids.append(int(args[i + 1].lstrip("#")))
        del args[i:i + 2]
    everyone = open_items()
    if ids:
        missing = set(ids) - {e["id"] for e in everyone}
        if missing:
            sys.exit(f"lessons: not open: {sorted(missing)}")
        return ids
    mine = open_items(os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    if len(mine) > 1:
        sys.exit("lessons: several are open, name them with --for ID:\n  " + "\n  ".join(map(describe, mine)))
    if must and not mine:
        sys.exit("lessons: none are open for this chat, so nothing was closed. To close one from another "
                 "chat, name it with --for ID:\n  " + "\n  ".join(map(describe, everyone)))
    return [e["id"] for e in mine]


def close(ids, how, ref):
    for i in ids:
        add({"event": "close", "id": i, "at": int(time.time()), "how": how, "ref": ref})
    print(f"lessons: {how}: {ref}" + (f" (closed {', '.join('#%d' % i for i in ids)})" if ids else ""))


def pop_opt(args, name):
    if name in args:
        i = args.index(name)
        val = args[i + 1]
        del args[i:i + 2]
        return val
    return None


def memory(args):
    ids = take_for(args, must=False)
    replace = "--replace" in args
    if replace:
        args.remove("--replace")
    body_file, body_text = pop_opt(args, "--body"), pop_opt(args, "--text")
    kind = pop_opt(args, "--type") or "feedback"
    if not (body_file or body_text) or len(args) != 2:
        sys.exit('lessons: memory <slug> "<one line>" (--body FILE | --text "...") [--type feedback|project|user]')
    body = (open(body_file, encoding="utf-8").read() if body_file else body_text).strip()
    slug, line = args
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,60}", slug):
        sys.exit("lessons: slug is lower-case words joined by dashes")
    folder = memory_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, slug + ".md")
    if os.path.exists(path) and not replace:
        sys.exit(f"lessons: {path} exists. Read it, merge the two, and pass --replace.")
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    meta = f"metadata:\n  type: {kind}\n" + (f"  originSessionId: {session}\n" if session else "")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\nname: {slug}\ndescription: {json.dumps(line, ensure_ascii=False)}\n{meta}---\n\n{body}\n")
    index = os.path.join(folder, "MEMORY.md")
    have = open(index, encoding="utf-8").read() if os.path.exists(index) else "# Memory Index\n"
    if f"({slug}.md)" not in have:
        with open(index, "w", encoding="utf-8") as f:
            f.write(have.rstrip("\n") + f"\n- [{slug.replace('-', ' ').capitalize()}]({slug}.md) — {line}\n")
    close(ids, "memory", path)


def personal(args):
    ids = take_for(args, must=False)
    path = os.environ.get("LESSONS_PERSONAL_FILE") or os.path.expanduser("~/.claude/rules/how-i-work.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write("# How I like Claude to work (this laptop, every project)\n\n")
        f.write(f"- {args[0].strip()}\n")
    close(ids, "personal", path)


def saved(args):
    ids = take_for(args)
    path = os.path.expanduser(args[0])
    if not os.path.exists(path):
        sys.exit(f"lessons: {args[0]} does not exist")
    when = min((e["at"] for e in open_items() if e["id"] in ids), default=0)
    if os.path.getmtime(path) < when - 5:
        sys.exit(f"lessons: {args[0]} has not changed since the correction came in, so it was not saved there. "
                 f"If the rule was already written before, close with: none \"already in {args[0]}\"")
    close(ids, "saved", args[0])


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "capture":
        try:
            capture()
        except Exception as e:  # a capture hook never blocks the person
            print(f"lessons.py capture failed ({type(e).__name__}: {e}); this message was not checked for a correction.")
        return 0
    if cmd == "gate":
        return gate(args[0] if args else "")
    if cmd == "report":
        report()
    elif cmd == "list":
        for e in open_items():
            print(describe(e))
    elif cmd == "memory":
        memory(args)
    elif cmd == "personal" and args:
        personal(args)
    elif cmd == "saved" and args:
        saved(args)
    elif cmd == "none" and args:
        close(take_for(args), "none", args[0])
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
