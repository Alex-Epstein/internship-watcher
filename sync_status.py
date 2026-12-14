#!/usr/bin/env python3
"""
Keep the digest in lockstep with the application tracker.

applications.md (private, gitignored, edited by every Claude session) is where
status lives. The digest runs in CI and can only see opportunities.json. This
script copies status across: an applications.md section headed
"... — APPLIED ✅ (2026-12-04)" marks the matching opportunity applied, so the
Wed/Sun email stops recommending it.

Matching (most specific wins, never fuzzy in the risky direction):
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
    u = h.upper()
    if re.search(r"SKIPPED|DECLINED|WITHDRAWN|REJECTED|NOT ELIGIBLE", u):
        return "dismissed"
    if re.search(r"APPLIED|SUBMITTED|OFFER|ACCEPTED|IN PROCESS|INTERVIEW", u):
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
        key = norm(o.get("name"))
        urls = [u.lower().split("?")[0].rstrip("/") for u in (o.get("url"), o.get("apply_url")) if u]
        best = None
        for s in secs:
            text = (s["header"] + "\n" + s["body"]).lower()
            by_url = any(u and u in text for u in urls)
            by_name = len(key) >= 8 and key in norm(s["header"])
            # url match only counts from a section ABOUT this opportunity, not a
            # roundup list: require the url within the first 25 lines of body
            if by_url and not by_name:
                first = "\n".join((s["header"] + "\n" + s["body"]).lower().splitlines()[:25])
                by_url = any(u in first for u in urls) and not s["header"].startswith("🎯")
            if by_url or by_name:
                st = header_status(s["header"])
                if best is None or RANK.get(st, 3) > RANK.get(best[0], 3):
                    best = (st, s["header"])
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
        say("sync: in step (tracker == opportunities.json == pushed)"); return 0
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
        msg = "Sync status from applications.md\n\n" + "\n".join(changed) + "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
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
