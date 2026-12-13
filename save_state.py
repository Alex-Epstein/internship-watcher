"""Commit and push this run's state files without clobbering another run's.

Used by every Actions run that saves state (hourly sweep, digest, and each
iteration of the self-chaining alerts loop). Several runs now write
seen_jobs.json at once: the alerts loop commits every ~10 min while a sweep
spends ~20 min between its checkout and its save. A text-level `git pull
--rebase` on a 1 MB JSON file conflicts (and left the old Save state step
mid-rebase), so this does a key-level three-way merge instead:

  base   = seen_jobs.json at the commit this run started from (HEAD)
  ours   = the file this run wrote
  theirs = seen_jobs.json on origin/main now

A key only we changed takes ours, a key only they changed takes theirs, and a
key both changed takes ours (this run finished later), except that a change
beats a deletion (a pending queue another run refilled survives our clear),
a jd:: record keeps the more settled verdict (watcher._jd_rank) and a seen7::
board record (NEW_AT_TOP_FIRMS.md first-seen dates) is the union of both. For
alert::/alertbase::/alertpw:: keys the base is the origin/main snapshot that
watcher.merge_remote_alert_state imported mid-run (sha in .git/alert-merge-base),
so a record the sweep only copied from the remote never overrides a newer one
the loop wrote after that import. The base is the merge-base of HEAD and
origin/main, so a loop poll whose previous save failed (its local commit or
file kept) still counts those unpushed changes as ours. The
other state files (OPEN_ROLES.md, TOP_PICKS.md, opportunities.ics,
NEW_AT_TOP_FIRMS.md) are whole
renders: ours if this run changed them, else theirs.

Usage (Actions): python save_state.py   -> exit 0 pushed or nothing to push,
1 gave up after retries (the next run saves again). Never prints secrets.
"""
import json
import os
import random
import subprocess
import sys
import time

SEEN = "seen_jobs.json"
RENDERS = ("OPEN_ROLES.md", "TOP_PICKS.md", "opportunities.ics", "NEW_AT_TOP_FIRMS.md")
MISSING = object()
ATTEMPTS = 5
ALERT_PREFIXES = ("alert::", "alertbase::", "alertpw::")
SEEN7_PREFIX = "seen7::"   # per-board first-seen records (NEW_AT_TOP_FIRMS.md): both changed -> union
ALERT_BASE_FILE = os.path.join(".git", "alert-merge-base")
MIN_KEEP = 0.9     # refuse a merge that would drop >10% of the committed keys


class StateError(Exception):
    pass


def _jd_rank(rec):
    try:
        import watcher
        return watcher._jd_rank(rec)
    except Exception:  # noqa: BLE001 -- a broken watcher.py must not block the save
        return 0


def merge_seen7(a, b):
    """Union of two runs' first-seen records for one board (pure): a posting
    either run knew stays known, with the earlier first-seen date, so it is
    never listed as new twice. (watcher.update_seen7 writes these.)"""
    base = set((a.get("base") or "").split()) | set((b.get("base") or "").split())
    new = {}
    for rec in (a, b):
        for h, d in (rec.get("new") or {}).items():
            if h not in base and (h not in new or d < new[h]):
                new[h] = d
    return {"base": " ".join(sorted(base)), "new": new,
            "n": max(int(a.get("n") or 0), int(b.get("n") or 0)),
            "at": max(a.get("at") or "", b.get("at") or "")}


def merge_state(base, ours, theirs, jd_rank=_jd_rank, alert_base=None):
    """Key-level three-way merge of two seen_jobs.json dicts (pure).
    `alert_base`, when given, is the base for alert-record keys instead."""
    out = {}
    keys = dict.fromkeys(list(theirs) + list(ours) + list(base))
    for k in keys:
        kb = alert_base if alert_base is not None and k.startswith(ALERT_PREFIXES) else base
        b, o, t = kb.get(k, MISSING), ours.get(k, MISSING), theirs.get(k, MISSING)
        if o == b or o == t:
            v = t
        elif t == b:
            v = o
        elif o is MISSING:      # we deleted, they changed: keep their change
            v = t
        elif t is MISSING:      # they deleted, we changed: keep ours
            v = o
        elif k.startswith("jd::") and jd_rank(t) > jd_rank(o):
            v = t
        elif k.startswith(SEEN7_PREFIX) and isinstance(o, dict) and isinstance(t, dict):
            v = merge_seen7(o, t)
        else:
            v = o
        if v is not MISSING:
            out[k] = v
    return out


def _git(*args, check=True, timeout=120):
    return subprocess.run(["git", *args], check=check, timeout=timeout,
                          capture_output=True, text=True)


def _show(ref, path):
    """File content at ref; None only if the file doesn't exist there.
    Any other failure raises (an unreadable remote must never read as {})."""
    r = _git("show", f"{ref}:{path}", check=False)
    if r.returncode == 0:
        return r.stdout
    if _git("cat-file", "-e", f"{ref}^{{commit}}", check=False).returncode != 0:
        raise StateError(f"commit {ref[:12]} unreadable")
    if _git("ls-tree", "--name-only", ref, path, check=False).stdout.strip():
        raise StateError(f"{path} at {ref[:12]} unreadable")
    return None


def _load(text, what):
    """Parse a state file. Missing file -> {}; invalid JSON -> StateError."""
    if text is None:
        return {}
    try:
        d = json.loads(text)
    except ValueError:
        raise StateError(f"{what} is not valid JSON") from None
    if not isinstance(d, dict):
        raise StateError(f"{what} is not a JSON object")
    return d


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _alert_base():
    """The remote snapshot merge_remote_alert_state imported, if any."""
    sha = (_read(ALERT_BASE_FILE) or "").strip()
    if not sha:
        return None
    try:
        return _load(_show(sha, SEEN), "imported alert state")
    except (StateError, subprocess.SubprocessError, OSError):
        return None


def save():
    ours_text = _read(SEEN)
    if ours_text is None:
        print("No state file written; nothing to save.")
        return 0
    try:
        ours = _load(ours_text, "this run's seen_jobs.json")
    except StateError as e:
        print(f"::warning::{e}; not saving it.")
        return 1
    if not ours:
        print("::warning::this run's seen_jobs.json is empty; not saving it.")
        return 1
    alert_base = _alert_base()
    base_ref = base = None
    renders = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            _git("fetch", "-q", "origin", "main")
            theirs_ref = _git("rev-parse", "origin/main").stdout.strip()
            if base_ref is None:
                # Where this run's state forked from origin: HEAD normally, the
                # last pushed ancestor when an earlier save's commit never landed.
                base_ref = _git("merge-base", "HEAD", theirs_ref).stdout.strip()
                base = _load(_show(base_ref, SEEN), f"seen_jobs.json at {base_ref[:12]}")
                renders = {}
                for p in RENDERS:   # renders this run changed since it forked
                    mine = _read(p)
                    if mine is not None and mine != _show(base_ref, p):
                        renders[p] = mine
            theirs = base if theirs_ref == base_ref else _load(_show(theirs_ref, SEEN), "origin/main seen_jobs.json")
            merged = merge_state(base, ours, theirs, alert_base=alert_base)
            if len(theirs) > 100 and len(merged) < MIN_KEEP * len(theirs):
                raise StateError(f"merge would shrink state from {len(theirs)} to {len(merged)} keys")
            _git("reset", "-q", "--hard", theirs_ref)
            with open(SEEN, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2, ensure_ascii=False)
            for p, text in renders.items():
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text)
            _git("add", SEEN, *renders)
            if _git("diff", "--cached", "--quiet", check=False).returncode == 0:
                print("No state changes to push.")
                _clear_alert_base()
                return 0
            _git("-c", "user.name=github-actions[bot]",
                 "-c", "user.email=github-actions[bot]@users.noreply.github.com",
                 "commit", "-q", "-m", "Update seen jobs [skip ci]")
            push = _git("push", "-q", "origin", "HEAD:main", check=False)
            if push.returncode == 0:
                note = "" if theirs_ref == base_ref else " (merged with a newer committed state)"
                print(f"State pushed{note}: {len(merged)} keys.")
                _clear_alert_base()
                return 0
            print(f"Push attempt {attempt} rejected (remote moved); merging again.")
            # Our merged commit is the new "ours"; what we merged against is the base.
            base_ref, base, ours = theirs_ref, theirs, merged
            alert_base = None   # the snapshot is stale now; base covers every key
        except StateError as e:
            # Never write a state built from an unreadable file; keep ours on disk.
            print(f"::warning::State not saved: {e}.")
            return 1
        except (subprocess.SubprocessError, OSError) as e:
            print(f"Save attempt {attempt} failed: {type(e).__name__}")
        time.sleep(3 + random.random() * 7)
    print("::warning::Could not push state this run; the next run saves again.")
    return 1


def _clear_alert_base():
    try:
        os.remove(ALERT_BASE_FILE)
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(save())
