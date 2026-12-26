#!/usr/bin/env python3
"""
Keep the digest in lockstep with the application tracker.

applications.md (private, gitignored, edited by every Claude session) is where
status lives. The digest runs in CI and can only see opportunities.json. This
script copies status across: an applications.md section headed
"... — APPLIED ✅ (2026-12-04)" marks the matching opportunity applied, so the
Wed/Sun email stops recommending it.

Matching (most specific wins, never fuzzy in the risky direction; see
best_match()):
  0. the section body says "opp: <opportunity id>" (explicit link), or
  1. the opportunity's url (or apply_url) appears in the section, or
  2. the opportunity's normalized name is CONTAINED in the section header's
     normalized text (so "Five Rings — APPLIED" can't swallow "Five Rings QT
     Connect"), with a minimum key length.
Status only moves forward (none < prepared < applied); "dismissed" sticks.

Also snapshots applications.md to .backups/applications/ (last 60 kept) every
run, because it is untracked and two sessions write it.

Usage: python3 sync_status.py [--push] [--quiet]
"""
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
APPS = os.path.join(ROOT, "applications.md")
OPPS = os.path.join(ROOT, "opportunities.json")
BK = os.path.join(ROOT, ".backups", "applications")
QUIET = "--quiet" in sys.argv
RANK = {"": 0, None: 0, "prepared": 1, "applied": 2}


def say(*a):
    if not QUIET:
        print(*a)


def norm(t):
    # Cut at a dash or "(" only. Cutting at ":" and "," too (before 2026-12-14)
    # shortened "Optiver FutureFocus: Quants" to "optiverfuturefocus", which
    # matched the "Optiver FutureFocus: Tech" header and marked a program he
    # never applied to as applied (same for IMC Launchpad Quant vs SWE and
    # Citadel Securities Trading Invitational vs Spark).
    t = re.split(r"\s+[—–]\s+|\s+-\s+|\(", (t or "").lower(), maxsplit=1)[0]
    t = re.sub(r"\b(20\d\d|'?\d\d|v?\d+(\.\d+)?)\b", " ", t)
    t = re.sub(r"\b(the|a|an|of|at|and|program|programme|track|sophomore|discovery|2027)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def header_status(h):
    """Status from the part of a header AFTER the first " — " only, so a role
    title can't set it ("Ramp Applied Scientist Intern — LATER" is not
    applied), and with negations removed ("NOT YET APPLIED", "not submitted").
    Before 2026-12-24 both read as APPLIED; nothing was mislabeled yet."""
    parts = re.split(r"\s+[—–]\s+", h or "", maxsplit=1)
    u = (parts[1] if len(parts) > 1 else "").upper()
    u = re.sub(r"\bNOT\s+(YET\s+)?(APPLIED|SUBMITTED|SUBMIT\w*)\b", " ", u)
    if re.search(r"SKIPPED|DECLINED|WITHDRAWN|REJECTED|NOT ELIGIBLE", u):
        return "dismissed"
    if re.search(r"\b(APPLIED|SUBMITTED|OFFER|ACCEPTED|IN PROCESS|INTERVIEW)", u):
        return "applied"
    if "PREPARED" in u or "IN PROGRESS" in u:
        return "prepared"
    return None


def sections(md):
    out, cur = [], None
    for line in md.splitlines():
        if line.startswith("## "):
            cur = {"header": line[3:].strip(), "body": ""}
            out.append(cur)
        elif cur is not None:
            cur["body"] += line + "\n"
    return out


OPP_LINK_RE = re.compile(r"\bopp:\s*([a-z0-9][a-z0-9-]+)", re.I)


def _bare_name(name):
    """The name without a leading "Firm: " label: "DRW: Discover DRW (London)"
    -> "Discover DRW (London)". Tracker headers rarely repeat that label."""
    m = re.match(r"\s*([^:]{2,25}):\s+(.+)", name or "")
    return m.group(2) if m else ""


def best_match(o, secs):
    """(status, header) of the most advanced tracker section about opportunity
    `o`, or None. A section is about `o` when (most specific first):
      0. its body names the id explicitly ("opp: drw-discover-london-2027"),
      1. the url / apply_url is in its first 25 lines (not a 🎯 roundup), or
      2. the normalized name is contained in the normalized header, or
      3. the name minus a "Firm: " label EQUALS the normalized header (equality,
         not containment: "Discover DRW" must not swallow "Discover DRW:
         Trading, Chicago"). Added 2026-12-24: "DRW: Discover DRW (London)" never
         matched "Discover DRW - London ... APPLIED", so the digest kept
         listing it as open."""
    key = norm(o.get("name"))
    bare = norm(_bare_name(o.get("name")))
    urls = [u.lower().split("?")[0].rstrip("/") for u in (o.get("url"), o.get("apply_url")) if u]
    best = None
    for s in secs:
        hn = norm(s["header"])
        linked = o.get("id", "").lower() in {m.lower() for m in OPP_LINK_RE.findall(s["body"])}
        by_name = (len(key) >= 8 and key in hn) or (len(bare) >= 8 and bare == hn)
        by_url = False
        if urls and not (linked or by_name):
            # url match only counts from a section ABOUT this opportunity, not a
            # roundup list: require the url within the first 25 lines of body
            first = "\n".join((s["header"] + "\n" + s["body"]).lower().splitlines()[:25])
            by_url = any(u in first for u in urls) and not s["header"].startswith("🎯")
        if linked or by_name or by_url:
            st = header_status(s["header"])
            if best is None or RANK.get(st, 3) > RANK.get(best[0], 3):
                best = (st, s["header"])
    return best


def backup():
    os.makedirs(BK, exist_ok=True)
    if not os.path.exists(APPS):
        return
    snaps = sorted(glob.glob(os.path.join(BK, "*.md")))
    cur = open(APPS, encoding="utf-8").read()
    if snaps and open(snaps[-1], encoding="utf-8").read() == cur:
        return
    shutil.copy2(APPS, os.path.join(BK, dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".md"))
    for old in snaps[:-59]:
        os.remove(old)


def main():
    backup()
    if not os.path.exists(APPS):
        say("no applications.md; nothing to sync"); return 0
    secs = [s for s in sections(open(APPS, encoding="utf-8").read()) if header_status(s["header"])]
    data = json.load(open(OPPS, encoding="utf-8"))
    changed = []
    for o in data["opportunities"]:
        best = best_match(o, secs)
        if not best:
            continue
        st, hdr = best
        old = o.get("status")
        if old == "dismissed" or (st != "dismissed" and RANK.get(st, 0) <= RANK.get(old, 0)):
            continue
        o["status"] = st
        m = re.search(r"\((20\d\d-\d\d-\d\d)", hdr)
        if st == "applied" and m and not o.get("applied_on"):
            o["applied_on"] = m.group(1)
        # The tracker header stays out of opportunities.json and the commit
        # message: this repo is public, and the digest needs only `status`.
        o.pop("tracker_header", None)
        changed.append(f"{o['id']}: {old or '-'} -> {st}")
        say(f"  matched tracker section: {hdr[:70]}")
    if changed:
        with open(OPPS, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        for c in changed:
            print("sync:", c)
    pending = subprocess.run(["git", "diff", "--quiet", "--", "opportunities.json"], cwd=ROOT).returncode != 0
    if not changed and not pending:
        # A commit whose push failed last time leaves the files in step but main
        # ahead; until 2026-12-26 that read as "pushed" and stayed on the laptop.
        ahead = subprocess.run(["git", "rev-list", "--count", "origin/main..HEAD", "--", "opportunities.json"],
                               cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if ahead in ("", "0"):
            say("sync: in step (tracker == opportunities.json == pushed)"); return 0
        if "--push" not in sys.argv:
            say(f"sync: {ahead} commit(s) not pushed yet"); return 0
        for c in (["git", "pull", "--rebase", "--autostash", "-q", "origin", "main"], ["git", "push", "-q", "origin", "main"]):
            r = subprocess.run(c, cwd=ROOT, capture_output=True, text=True)
            if r.returncode:
                print("sync: git step failed (will retry next sync):", " ".join(c[:2]), r.stderr.strip()[:160]); return 0
        print("sync: pushed a commit left over from an earlier sync"); return 0
    if "--push" in sys.argv:
        sys.path.insert(0, ROOT)
        try:
            import watcher
            probs = watcher.validate_opportunities(json.load(open(OPPS, encoding="utf-8"))["opportunities"])
        except Exception as e:  # noqa: BLE001
            probs = [f"could not validate: {e}"]
        if probs:
            print("sync: NOT pushing, opportunities.json invalid:", "; ".join(probs[:5])); return 1
        if not changed:
            changed = ["opportunities.json edited by a session (validated)"]
        msg = "Sync status from applications.md\n\n" + "\n".join(changed) + "\n\nCo-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
        cmds = [["git", "add", "opportunities.json"], ["git", "commit", "-q", "-m", msg],
                ["git", "pull", "--rebase", "--autostash", "-q", "origin", "main"], ["git", "push", "-q", "origin", "main"]]
        for c in cmds:
            r = subprocess.run(c, cwd=ROOT, capture_output=True, text=True)
            if r.returncode:
                print("sync: git step failed (will retry next sync):", " ".join(c[:2]), r.stderr.strip()[:160]); break
        else:
            print("sync: pushed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
