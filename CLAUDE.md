# Internship Watcher

**CURRENT MODE (2026-08-07): two crons, both narrow.**
1. **Hourly role sweep — REINSTATED but narrowed to top-tier quant firms and the
   FALL 2027 cycle only.** Alex has his Summer 2027 NYC quant offer. He withdrew
   from Citadel's Fall 2027 SWE process on 2026-08-25 (their recruiter invited
   him back for Summer 2028). Driven by
   `top_firms_only` / `fall_2027_only` in `config.json → filters`; gates are
   `_is_top_firm()` (the `TOP_FIRMS` list) and `_is_fall_2027()`. Both log their
   drops (`[-N not-top-firm]`, `[-N not-fall-2027]`). Competition/program sources
   are skipped in this mode since Sunday already covers them.
   **Expect a quiet inbox** — as of 2026-08-07 zero Fall-2027 roles were open
   across 36 top-firm boards. Fall recruiting opens later in the year.
   NOTE 2026-11-05: he now graduates May 2029, so **Summer 2028** is his next
   real internship cycle — widen `fall_2027_only` when that opens (~Aug 2027).
2. **Wed + Sun 14:00 UTC opportunities digest** (see "Opportunities digest").

`_is_fall_2027()` gotcha: a title naming another cycle ("Summer 2027 …") is that
cycle no matter what the body says. Without that guard, JDs mentioning a "fall
2027 return offer" were misread as fall roles.

Originally: hourly cron that polls job boards and emails the moment a new
Summer 2027 internship opens in CS / math / quant / AI / ML / CV / defense.

## Opportunities digest — Wed + Sun (the live feature)

Cron `0 14 * * 0,3` → `DIGEST_MODE=1` → `send_weekly_digest()`. Alex's rule
(2026-09-02): **every send is the COMPLETE current list**, not a diff — he pastes
it into an AI and asks what's best, so he never has to open an older email.
Twice weekly because rolling-acceptance events (Cornell Trading Comp etc.) need
pouncing on. Sections, in order:
1. **NEW since last send** — new `opportunities.json` entries, watched pages
   that changed, discovery-feed hits.
2. **Everything currently open** — every entry in `opportunities.json` whose
   deadline/event hasn't passed, sorted by deadline, "closing ≤10d" pulled out.
   **In-person spring entries are hidden** (`filters.hide_seasons=["spring"]`,
   `_hidden_season()`): he's in Madrid Jan–May 2027. Online spring stays.
3. **Discovery feed** — new items from `ats: "rss"` sources (Google News query
   feeds, Reddit r/quant, HN) via `fetch_rss()`, keyword-gated by
   `watch_keywords`. Unverified; he/Claude promote good ones into
   `opportunities.json`. First read of a feed is a silent baseline
   (`rssfeed::<url>` marker) so a new feed can't flood.
4. **Programs & events on firm job boards** — `sweep_firm_programs()` polls
   every top-firm ATS board live each send and lists non-internship postings
   that match `PROGRAM_TITLE_RE` (intensive / invitational / insight / LINK /
   discovery / summit / challenge...). Always complete, NEW-flagged via
   `prog::<url>` keys. **Gotcha #10:** Five Rings "LINK 2027: Software
   Development Intensive Program" ($2k + travel + housing) was polled hourly
   and *dropped* — no "intern" in the title and not Fall 2027 — while the digest
   never looked at boards at all. Programs posted as job reqs fell between both
   systems. Alex found it on LinkedIn.
0. **⭐ Your top 5 right now** (2026-11-05, Alex: "I never open it; make it so I
   can't miss the good stuff"). `_rank_candidates()` unifies every visible item
   (curated opps, firm programs, Devpost, MLH) and scores: kind base (in-person
   hackathon 45–50, firm program 40–45, trading comp 45, online hackathon 15,
   fellowship 25) + travel/housing paid 20 + prize (5/10/15) + deadline urgency
   (≤7d 15, ≤14d 10, ≤30d 5) + new 8 + in-person where he'll be 10 + Spain 5
   − calendar conflict 30. **Applied** (`status: applied` in opportunities.json)
   and ineligible items are excluded. Each pick carries a generated "why". The
   **subject line is the #1 pick** ("★ <name> — closes in Nd · +4 picks · N new"),
   not a count. An "✅ Applied" line lists what he's done. Discovery (Reddit/
   news RSS) is **no longer rendered** (`filters.show_discovery` to re-enable).
4b. **"Go to this" — local events** (2026-11-05, Alex: "ANYTHING and EVERYTHING I
   might want to go to, at GT, in Atlanta and beyond"). `fetch_engage()` hits GT
   Engage's public CampusLabs search API (every registered club's events, ~600),
   `fetch_luma()` reads lu.ma city calendars (Atlanta / Madrid / NYC, events in
   `__NEXT_DATA__`). `digest_local_events()` keeps the next 45 days, requires a
   `DOMAIN_RE` hit (AI/quant/math/startups/career/outdoors/arts — generic words
   like "meetup" alone are not enough), drops `NOISE_RE` (worship, greek life,
   GBMs…), and shows in-person only if `_is_local()` matches the CITY he's in on
   that date (`whereabouts[].local` regex / `default_local`). Capped at 60, "this
   week" first. NEW-flagged via `ev::`; first run is a silent baseline. GT's
   calendar.gatech.edu has no feed (Localist API 404s) — Engage covers it.
5. **Hackathons — two structured feeds, always complete** (added 2026-10-29,
   Alex: "hackathons are LIT — hella money, amazing for resume, fun + travel"):
   - `fetch_mlh()` — MLH's season page is an Inertia app; `upcomingEvents` is
     JSON inside `<script data-page="app" type="application/json">` (NOT a
     `data-page=` attribute; `/events.rss` serves HTML). **Gotcha #12
     (2026-11-05): mlh.io now 301s to www.mlh.com, which caps the list at 24
     per response** — we silently saw 24 of ~63 for a while. `fetch_mlh` unions
     ~27 `?region=` / `?search=` queries (`MLH_QUERIES`) in parallel and dedups
     by id; a query failing is logged, all failing raises. `digest_mlh()` keeps
     AMER+EMEA.
   - `fetch_devpost()` — `devpost.com/api/hackathons?status[]=open&status[]=
     upcoming` is a real JSON API (prize, dates, location, org). `digest_
     hackathons()` keeps USD/EUR/GBP, drops high-school + India/APAC-only,
     floors from `filters.devpost_min_prize_inperson` (1000) /
     `devpost_min_prize_online` (10000). ~173 → ~37.
   Both NEW-flag via `mlh::<id>` / `dp::<id>`; in-person Jan–May hidden (Madrid).
6. Index of every watched page.

**Cron reliability (gotcha #11, 2026-10-29):** GitHub throttles top-of-hour
schedules on busy repos — only 5–8 of 24 `0 * * * *` runs were firing per day,
and the `0 14 * * 0,3` digest landed 3–5 h late (ran 17:00–19:00 UTC). Both
moved off :00 (`17 * * * *`, `30 13 * * 0,3`) and the digest has its own
concurrency group so it can't queue behind / be replaced by a 20-min sweep.
The digest DID send every Wed/Sun it ran (evidence: `prog::`/`opp::` keys in
committed `seen_jobs.json`, first on 2026-09-13) — it goes to `EMAIL_TO`, not
the Gmail connected to Claude.

`opportunities.json` is the structured source of truth (id, dates ISO, format,
season, travel, prizes, perks, eligibility). **Hand-curated** — pagewatch only
says "a page changed"; it can't extract dates. When he finds something (or a
watched page fires), add an entry. What he wants: **fun + travel + merch** —
in-person student trading comps / datathons / firm invitationals with travel
reimbursed. Not heavy quant recruiting; big tech / AI leaning.

A source is in the digest iff `_is_digest_source()`: explicit `"digest": true`
wins, else the `name:` prefix ∈ Event/Competition/Hackathon/Scholarship/
Fellowship/Abroad/Program/NatSec/Lab/GT/Conference/Grant/RSS. `Event:` = the
travel-paid in-person tier (university comps, SIG Discovery Day, IMC Launchpad,
Jane Street ETC, Citadel invitationals, aggregators openquant.co /
quantchallenges.com). Company job boards (`Quant SPA:`, `Page:`, `Firm SPA:`)
stay OUT — that's the hourly sweep.

**Not feasible (don't retry):** LinkedIn (no API, scraping blocked from
runners), Discord (needs a bot token in each server), Reddit beyond r/quant
(429s from CI), Devpost RSS (406), Meta/Citadel-students/Correlation One pages
(bot-blocked). Cornell was missed originally because none of this existed —
he found it on the Trading@GT Discord.

**Pagewatch keying (gotcha #9):** pagewatch state keys are
`pw::<url>::#<content-hash>` via `_pw_key()`. Keyed by URL alone — as it was
before 2026-08-03 — a watcher fires **exactly once, ever**, then goes silent, so
"tell me when applications open" never fires again. The dedicated prefix also
avoids colliding with job URLs that contain `#` fragments. A URL with no recorded
hash yet is baselined **silently**, so a keying change can't flood the first email.

## Multi-session protocol (2026-12-04) — READ if you edit applications.md / opportunities.json

Several Claude sessions work this repo at once (this tracker chat, the Resume
Maker chat, the Monday scout). Status lives in **applications.md** (private,
gitignored); the digest in CI can only see **opportunities.json**. Rules:
1. **Edit applications.md with targeted Edit calls only** — never rewrite the
   whole file (Write / python read-modify-write). Two sessions rewriting it =
   silent lost updates, and it has no git history.
2. When you apply / prepare / skip something, put the status in its section
   header (`— APPLIED ✅ (YYYY-MM-DD)`, `— PREPARED`, `— SKIPPED`). That header
   is what syncs.
3. The **PostToolUse hook** (`.claude/settings.json` →
   `.claude/hooks/sync_on_tracker_edit.sh`) fires on any Edit/Write to either
   file: it snapshots applications.md to `.backups/applications/`, runs
   `sync_status.py --push` (copies header status into opportunities.json —
   url match, or the opp's short name contained in the header; status only
   moves forward), validates, commits and pushes. Log: `.backups/sync.log`.
4. If you changed these files through Bash (hook won't fire), run
   `python3 sync_status.py --push` yourself.
5. Restore a clobbered tracker from `.backups/applications/<timestamp>.md`.

## Phone alerts (2026-12-04) — the channel Alex actually reads

Alex: "the emails aren't valuable, I never go through them. Text me the SECOND
something opens; apply-within-a-day is what matters." Free path: **ntfy.sh**
push (iPhone ntfy app subscribed to the topic in the `NTFY_TOPIC` repo secret).
`run_alerts()` runs at the end of every hourly sweep AND in a fast
`ALERTS_ONLY` poll (cron `7,41 * * * *`, own `alerts` concurrency group, ~1-2
min, no email). It also buzzes MLH in-person hackathons where he'll be (not
starting within 5 days unless local), Devpost in-person ≥$5k (location must be
positively US/Canada/Europe) or online ≥$25k, and GT Engage events with top
firms / hackathons / career fairs. Push a commit tagged `[ntfy-check]` to
prove the secret end to end. Original categories: new program posting on a
top-firm board, new opportunities.json entry, watched Event:/Program: page
keyword change (7-day cooldown), DUE in 3d / 1d for unapplied items, new Fall
2027 roles. Once per item via `alert::*` keys; first run per category is a
silent baseline. Quiet hours 23:00–08:00 local (Madrid in the whereabouts
window, else ET) via ntfy `Delay`. Max 6 per run, rest batched. The scout runs
every 2 days; anything it adds gets texted on the next hourly run.

## Who this is for (drives all filtering)

- Georgia Tech, B.S. Mathematics & Computer Science, **graduating May 2029** (corrected
  2026-11-05; Walleye's offer letter still says May 2028). He is an **underclassman /
  sophomore** — sophomore-only and first/second-year programs COUNT. `filters.profile`
  in config.json carries grad_year/class_year for the scout and eligibility notes.
  Consequence: **Summer 2028 internship recruiting is live for him** (opens ~Aug 2027).
- **U.S. Citizen with an active Secret security clearance** — still a major edge for
  defense/gov roles, but as of 2026-07-22 clearance roles are **no longer broken into
  their own email section** (Alex's call). `clearance_keywords` / `is_clearance()` are
  still computed for logging, they just don't drive the email layout anymore.
- **Email is ranked into 4 categories, in this exact order** (Alex's priority — he's
  locked on quant, NYC first): ① Quant in NYC ② Quant in other US locations
  ③ SWE / ML / AI (best location first) ④ everything else. Within each, NYC floats
  to the top, then other US hubs. See `build_email_html`.
- Targets: quant (dev / research / trading), SWE, ML / AI / CV, robotics, defense
  primes & defense tech, national labs, REUs / research programs.
- **Summer 2027 only. US-only** (2026-07-22): non-US roles are dropped from the email,
  TOP_PICKS, and OPEN_ROLES via `_is_us_location()` at the sweep's `relevant` stage
  (drops are logged `[-N non-US]`). Western Europe/AUS/Brazil, previously allowed, are
  now excluded. To re-enable a region, edit `NON_US_RE`.

## Layout

| File | Purpose |
|---|---|
| `.github/workflows/watch.yml` | Hourly cron + manual "Run workflow" button |
| `watcher.py` | All logic. Fetchers → filters → dedup → email |
| `config.json` | Sources + filters. **Most changes belong here, not in code.** |
| `seen_jobs.json` | State. Auto-committed each run. Never hand-edit. |
| `OPEN_ROLES.md` | Auto-generated snapshot of every role currently open, rewritten each full sweep and committed. Never hand-edit. |
| `applications.md` | **Private, gitignored** (repo is public!). Alex's application tracker: one section per role — company, status, resume used, notes. Claude edits this directly on request. Never commit it. |

**Secrets (repo → Settings → Secrets → Actions):** `SMTP_USERNAME` (a Gmail
address), `SMTP_PASSWORD` (Gmail **App Password**, not the account password),
`EMAIL_TO`. Optional: `USAJOBS_API_KEY` + `USAJOBS_EMAIL`.

## Architecture

Every entry in `config.json` → `firms[]` has an `ats` field that routes it to a
fetcher in `watcher.py`'s `FETCHERS` dict. Every fetcher returns normalized dicts:
`{id, title, company, location, url, content, ...}`.

| `ats` | What it does |
|---|---|
| `greenhouse` `lever` `ashby` `smartrecruiters` `workable` | Public ATS JSON APIs. `token` = the slug in the board URL. |
| `workday` | Undocumented-but-public CXS endpoint. Needs `host` / `tenant` / `site` — get them from the careers page's DevTools → Network → the POST to `/wday/cxs/.../jobs`. Use `search_text` to filter server-side and `max_pages` to cap. |
| `amazon` | Undocumented `amazon.jobs/en/search.json`. Covers AWS / Robotics / all. |
| `usajobs` | Federal: NASA, DOE labs, NSA, Army/Navy research, Pathways. Needs a free key. |
| `github_json` | Tracker repos publishing `listings.json` (vanshb03). |
| `github_md` | Tracker repos whose data is a markdown **table** (sndsh404, speedyapply). |
| `nuft` | Parses the NUFT quant README for board links, then polls them. |
| `autodiscover` | **The big one.** Harvests every apply URL from all trackers, decodes each company's ATS board, and polls ~211 boards **in parallel**. Self-expanding: any company a tracker adds gets polled from then on. |
| `pagewatch` | Change-detector for feed-less pages (NASA OSTEM, SULI, Lockheed, JHU APL...). Alerts when watched keywords appear/change. |

Failed sources are **skipped and logged** (`x <name> skipped`), never crash the run.
Read the Actions log to see which sources actually resolved.

## Filtering (`config.json` → `filters`)

1. `title_keywords` — must look like an internship
2. `title_require_any` — must be a CS/math domain (73 keywords)
3. `title_exclude` — PhD/Masters, off-cycle (spring/winter/fall), non-CS engineering
4. **Cycle check** — see gotcha #1 below
5. **US-only gate** (`_is_us_location`) — clearly-non-US roles are dropped after the
   relevance check; empty/ambiguous locations are kept (never silent-drop a US role)
6. `clearance_keywords` — still computed by `is_clearance()` for the run log, but no
   longer creates an email section (see "Who this is for")

## HARD-WON GOTCHAS — read before changing anything

1. **NEVER require the year in the job title.** Most companies don't put it there
   (Palantir: `"Forward Deployed Software Engineer - Internship - Intel"`). An
   earlier version required `"2027"` in the title and **silently discarded every
   such role** across all direct ATS sources for weeks.
   Current logic: if the title names *any* year, one of them must be ours; else
   check the description; **if no year appears anywhere, KEEP it** — a live intern
   posting is almost always the current cycle, since recruiting runs a year ahead.

2. **Silent drops are the most dangerous bug class.** #1 went unnoticed because a
   filtered-out role produces no log line. **If you add a filter, log what it drops.**

3. **Auto-discovery must stay parallel.** 211 boards polled sequentially takes
   *hours* (Workday paginates 20 at a time). Keep `ThreadPoolExecutor`,
   `max_pages=3`, and `budget_seconds`. A sequential version hung a run for 20+ min.

4. **`git push` must rebase first.** The `Save state` step does
   `git pull --rebase` before pushing — otherwise editing files via the GitHub web
   UI moves `main` and the run's state-commit fails with a non-fast-forward error.

5. **Community trackers go stale.** `sharunkumar` is really a *2026* repo; its few
   "2027" tags produced dead links and closed roles. It's disabled. **Verify a
   tracker's actual cycle before enabling it.**

6. **Trackers lag; boards don't.** Polling a company's board directly beats reading
   a tracker — you see the posting the hour it goes up instead of when a maintainer
   adds it. That's the whole point of `autodiscover`.

7. **Substring keyword matching floods the email with garbage.** `"intern" in
   title` matches Intern**al**, Intern**ational**, Intern**als**, Intern**et** —
   one baseline email had 100+ "Internal Audit" / "International Sales" directors.
   Same trap: `"systems"` matched "Eco**systems**". `_title_is_internship()` and
   `_has_term()` use word-boundary regexes; keep it that way for any new keyword
   gate. Filters now count every drop by reason (`DROP_COUNTS`) and print a
   summary at the end of each run — check it after any filter change.

8. **Emails show one line per role.** `_collapse_locations()` merges the same
   company+title posted in N cities into one entry ("NYC · Palo Alto +2 more").
   Display-only: every posting URL is still tracked individually in
   `seen_jobs.json`, so a role opening in a new city later still alerts.

## Pending / next upgrades

- **`SimplifyJobs/Summer2027-Internships` does not exist yet.** The moment it
  launches, add it as a `github_json` source — it's ~17k listings and by far the
  single biggest coverage upgrade available. Same for `cvrve` / `Ouckah` /
  `speedyapply` if they ship JSON feeds. (Probe:
  `https://raw.githubusercontent.com/<owner>/<repo>/dev/.github/scripts/listings.json`)
- **USAJOBS is configured but inert** until `USAJOBS_API_KEY` / `USAJOBS_EMAIL`
  secrets are set. Free key: <https://developer.usajobs.gov/apirequest/>
- **iCIMS fetcher** — several defense contractors (GD Mission Systems) use it; no
  clean public API, so they're `pagewatch` only right now.
- **Eightfold fetcher** — Netflix and others.
- **FAANG page-watchers are weak** (JS single-page apps; the static HTML doesn't
  change when a job posts). Set *native* job alerts at Google / Meta / Apple /
  Microsoft / Netflix as the real backup.
- LinkedIn / Indeed have **no public API** and scraping them gets IP-blocked from
  Actions runners. They mostly re-list ATS postings anyway, so polling the ATS
  directly is both earlier and cleaner. Don't go down this road.

## Robustness layer (2026-10-29) — how the system defends itself

- **Tests + CI.** `tests/test_core.py` (14 pure-function regressions, no
  network) and `tests/test_smoke_digest.py` (builds the real digest in DRY_RUN
  against live feeds; asserts sections, <102 KB, .ics). The `test` job runs
  both on every push touching `watcher.py` / `config.json` /
  `opportunities.json` / `tests/` / the workflow. **Red X = the next real send
  would have been broken.** Run locally: `pip install -r requirements-dev.txt
  && python -m pytest -q tests/test_core.py`; `SMOKE=1 DRY_RUN=1 python -m
  pytest -q tests/test_smoke_digest.py` for the network one.
- **Dry run.** `DIGEST_MODE=1 DRY_RUN=1 python watcher.py` renders
  `digest_preview.html` (gitignored) + `opportunities.ics`, sends nothing,
  saves no state. Use this before touching the digest.
- **Feed failure banner.** If MLH / Devpost / page-sweep / firm-programs raise,
  a red banner at the top of the email says so (`FEED_ERRORS`). Previously the
  section just vanished silently — gotcha #2 class.
- **Source health ledger.** Every poll is logged (`POLL_LOG`); consecutive
  failures persist as `health::<url>` in `seen_jobs.json`; 3+ in a row → listed
  in the email footer. Fix or drop them in config.
- **Flap guard.** `pwflap::<url>` counts consecutive hash changes; a page that
  changes every run (countdown timers) is muted at 3 and reported, instead of
  alerting twice a week forever.
- **Cross-feed dedup.** `_norm_name()` (strips years/editions/subtitles) — a
  Devpost entry that's an MLH event shows once under MLH; curated entries also
  in feeds get a tag.
- **Gmail clip guard.** >95 KB sheds `<!--sec:…-->` blocks in order: discovery
  → programs → devpost-online → health. Gmail clips at ~102 KB.
- **SMTP retry.** 3 attempts with backoff before the run fails.
- **Validation.** `validate_config()` (unknown ats, missing token/url,
  duplicate urls/tokens, bad whereabouts) and `validate_opportunities()`
  (ids, ISO dates, format). Hard-fail only on unknown ats / empty firms;
  everything else is printed. Both run in tests.
- **Calendar.** `opportunities.ics` is rewritten every digest and committed:
  every open opportunity (event + a `DEADLINE:` event) and every attendable
  MLH event. Subscribe in Google Calendar via the raw GitHub URL.

## Testing

Filters are pure functions — test them without any network:

```bash
python3 -c "
import json, watcher
f = json.load(open('config.json'))['filters']
job = {'title': 'Software Engineer Intern', 'location': 'NYC', 'content': ''}
print(watcher.is_relevant(job, f))   # should be True
"
```

Full local run (sends a real email):

```bash
pip install -r requirements.txt
SMTP_USERNAME=... SMTP_PASSWORD=... EMAIL_TO=... python watcher.py
```

Delete `seen_jobs.json` locally to force a fresh baseline. **Don't commit that
deletion** unless you want a full catch-up email.
