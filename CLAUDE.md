# Internship Watcher

**CURRENT MODE (2026-12-06): every cycle from Fall 2027 through Fall 2028.**
Targets: Summer 2028 internships (tier-1 quant first), a Spring 2028 big-tech
co-op, and off-cycle internships (Fall 2027, Winter/Spring 2028, Fall 2028),
kept open. Fall 2027 is wanted again (2026-12-09, revised the same day: "I'd
rather just GET something in the fall than risk not getting summer / spring"):
it pushes at tier-1 quant anywhere and at any other top firm in NYC / Chicago /
California / a hub city (`fall27_pushes`). Aim high: top firms, no Palantir,
no defense. The user graduates May 2029 (`filters.profile`).

**This repo is PUBLIC (and forked).** Read the private, gitignored
`recruiting/CLAUDE-PRIVATE-CONTEXT.md` at the start of every session: the
user's background, schedule and application history live there, not here.
Keep personal details (identity, clearance, GPA, schedule, offers, application
status prose) out of every tracked file, commit messages included.

1. **Hourly role sweep, narrowed to top firms (quant + big tech) and the target
   cycles.** Driven by `top_firms_only` + `target_cycle_only` /
   `target_cycle.terms` in `config.json → filters` (`fall_2027_only` is now
   false; the code still supports it). Gates: `_is_top_firm()` (`QUANT_FIRMS` +
   `BIG_TECH` = `TOP_FIRMS`) and `_is_target_cycle()` → `_target_cycle()`. Every
   drop is logged as `not-target-cycle:<reason>` in `DROP_COUNTS` and
   `[-N not-target-cycle]` per source; doubtful keeps are logged in
   `NOTE_COUNTS` ("Kept but doubtful"). Competition/program sources are
   skipped here since the digest covers them.
2. **Phone pushes** (the channel the user reads): one urgent (ntfy priority 5) push
   per new top-firm or big-tech role, short title like "OPEN: Citadel SWE
   Intern Fall 2028", tapping opens the posting (see "Phone alerts"). The
   same urgent set also goes to a Discord webhook (2026-12-08).
   **The email is the phone's twin (2026-12-08)**: see "Alert email" below.
3. **Wed + Sun opportunities digest** (see "Opportunities digest").

**The target-cycle gate (`_target_cycle`)**, accepted terms in
`target_cycle.terms` (fall 2027, winter 2028, spring 2028, summer 2028, fall
2028; Spring/Winter 2027 left out because those are Jan-May 2027 starts, not
a target). In order:
a. A title that names a season+year IS that term ("Summer 2027 SWE Intern"
   whose JD mentions a 2028 return offer is dropped; "Summer 2027 & 2028"
   passes). A bare year counts when its summer is a target (2028), or with
   off-cycle wording when only another season is (2027 needs "off-cycle",
   "co-op", "fall"...).
a2. **Explicit start dates in the JD (2026-12-09)** name the term when the
   title doesn't: `_start_terms()` reads start-date clauses ("internship start
   dates: May 17, 2027 - August 6, 2027", "internship period: 4 Jan 2027 - 30
   June 2027", "interns who can start in summer 2027", Amazon's "fall 2027
   (start august/september" and "winter (starts january/february 2027)").
   A date counts only within `_START_GAP` (45) characters of a start keyword
   or the previous start date, with no apply / deadline / close / open /
   review / decision / assessment / graduat word between ("the program runs
   for 10 weeks and applications close October 15, 2027" is no start date).
   Range END dates are skipped; a start month maps to a term (Jan-Feb winter or
   spring, Mar-Apr spring, May-Jul summer, Aug-Nov fall, Dec the next winter);
   full-time / return-offer start dates don't count. Skipped when the title
   names the term (rule a) or the JD's first season+year phrase is a target
   term ("Our Summer 2028 internship ..."). No start date in a target term:
   dropped (`not-target-cycle:start-date`), whatever a tracker label or the
   grad window says. Otherwise the best one (Summer 2028 first) is the term
   and the grad window can still drop the role. A fitting grad window now
   also names the JD's first season+year phrase as the term when it is a
   target, so a "Fall 2027 co-op" ranks and holds as Fall 2027. **Gotcha #17:** Pinterest's
   "Software Engineer Intern, AI Enablement (USA)" was listed as 2028: its JD
   says "On track to graduate with a Bachelor's in Computer Science or a
   related technical field by June 2028" (70 characters between "graduate" and
   "by", past `_GRAD_RE`'s 45-character limit, so not read as a grad window) and
   step d took that "2028" as the term. Its start dates are Summer 2027.
b. **The graduation window.** `_grad_windows()` parses "graduating between
   December 2027 and August 2028", "graduate by August 2028", "graduating
   Winter 2028 - Spring 2029", "class of 2029". A closed window containing May
   2029 → dated. A window ending by Aug 2028 drops the role ONLY when nothing
   about it is off-cycle (title, or the JD's first term phrase; since
   2026-12-09 a tracker's term labels no longer count: DRW's QR intern,
   "graduating between December 2027 and August 2028", stayed listed because
   a tracker also tagged it Winter / Spring 2028); any other miss is unsure →
   kept and logged. Open-ended windows ("2027 or
   later") decide nothing. Date-first wording counts too (`_GRAD_REV_RE`:
   Amazon's "with Winter 2027 graduation dates"); before 2026-12-08 that
   "Winter 2027" was read as the role's own off-cycle term. So does "degree
   conferral date between October 2027 and September 2029" (Amazon). A window
   that closes before the earliest target term starts (Sep 2027: "graduating
   Dec 2026 to Jun 2027") drops the role even with off-cycle labels. Since
   2026-12-09 up to 120 characters may sit between "graduate" and the date
   when they name a degree (bachelor, degree, BS, MS, master, PhD, diploma),
   end in a date word (by / before / in / between / from / until / through /
   of) and contain no start / begin / intern / available / join / role / work
   / team / program / apply / position / opportunity / student ("graduate or
   undergraduate students ... to join us in Summer 2028" stays a term).
c. Tracker `terms` (Simplify per-row labels; a repo's `cycle_year` fills in
   when a row's season has no year).
d. Body: the FIRST season+year phrase is the role's own term (later ones are
   usually return offers). Bare "2028" in the body → dated, but only outside a
   graduation / degree context (`_term_years()`, 2026-12-09: graduat /
   degree / class of / conferral / "expected to complete" in the 60
   characters before it, with no intern / program / available / join / team
   / role / summer / start word after that, and the year not followed by
   intern / program / cohort / season / co-op / summer); one inside is logged
   `kept:grad-context-year` and the role stays undated. "Pursuing a
   bachelor's degree and available for our 2028 internship program" is 2028.
e. No year anywhere → **kept** (gotcha #1). Off-cycle / co-op / season wording
   → `offcycle`, buzzes now. Otherwise `undated`: in OPEN_ROLES only (never
   emailed since 2026-12-08), and it only buzzes from `target_cycle.undated_alert_from`
   (2027-06-01); before then an undated top-firm intern posting is almost
   always Summer 2027.
`title_exclude` no longer drops spring/winter co-ops or internships, Winter
2027, or "3/6/12-month" (off-cycle wording). `years: ["2027", "2028"]`.

**Gotcha #13 (2026-12-06): term labels lie; check the grad window.** DRW's
"Quantitative Research Intern" is tagged Summer 2028 on Simplify, but its JD
says "graduating between December 2027 and August 2028" (the 2027 cycle for
juniors). Tracker rows have no JD, so `_verify_with_jd()` fetches the real
posting and re-runs the gate before anything is listed, emailed or pushed.
**Extended 2026-12-08** (Amazon "Software Engineering Intern" said "Graduation
Year: Winter 2027 or Spring/Summer 2028"; NVIDIA "2 Locations" was Yerevan):
every content-less role (sweep, fast poll, push candidates), dated or not, on
Greenhouse, Lever, Amazon (`search.json?base_query=<id>`), Workday (CXS
`/wday/cxs/<tenant>/<site>/job/...`, also replaces "2 Locations" with the real
list), Ashby and SmartRecruiters. Not covered: Meta (bot-blocked), Microsoft
Eightfold, Google, Two Sigma Avature, D. E. Shaw. `fetch_amazon` now puts
`basic_qualifications` in `content`. What a JD said is cached in
`seen_jobs.json` as `jd::<role key>`: `_jd_digest()` keeps only the gate's
evidence (every grad-window phrase, the first season+year phrase outside
them, the start-date phrases, bare years outside a graduation context), and
`_target_cycle` reads it exactly like the full JD (tested). Records carry
`v` (`JD_VERSION`, 2 since 2026-12-09); an older record keeps its verdict for
the run and is read again (like a record with no `deg`), and
`merge_remote_alert_state` keeps the more settled one (`_jd_rank`). Each
posting is fetched about once (re-read after 45 days, pruned after 90); a
failed re-read keeps the old verdict. Bounded per process by
`alerts.jd_check_budget_seconds` (90) and `jd_check_max_per_run` (150), 8
threads, one try per key per run (`_JD_TRIED`). A role whose JD is still
unread is `_jd_pending`: run_alerts records nothing and decides next run.
After 6 failed runs it goes ahead unread (failures count at most once per
`JD_FAIL_SPACING`, 2 h, field `ft`, since the 10-minute loop: ~12 h); an undated one is then held with
`jd: "unread"` and re-decided whenever its JD becomes readable (retried every
3 days). The JD location replaces only a vague listing location ("2
Locations", blank). Drops are logged as `not-target-cycle:jd-<why>` and
`non-US:jd-location`. The same pass drops PhD-only / Master's-only JDs
(`jd-degree:<kind>-only`, see Filtering 3b).

`_is_fall_2027()` (legacy) gotcha, same pattern as gate step a: a title naming
another cycle is that cycle no matter what the body says.

Originally: hourly cron that polls job boards and emails the moment a new
Summer 2027 internship opens in CS / math / quant / AI / ML / CV / defense.

## Opportunities digest — Wed + Sun (the live feature)

Cron `0 14 * * 0,3` → `DIGEST_MODE=1` → `send_weekly_digest()`. The user's rule
(2026-09-02): **every send is the COMPLETE current list**, not a diff. The user
pastes it into an AI and asks what's best, so no older email is ever needed.
Twice weekly because rolling-acceptance events (Cornell Trading Comp etc.) need
pouncing on. Sections, in order:
1. **NEW since last send** — new `opportunities.json` entries, watched pages
   that changed, discovery-feed hits.
2. **Everything currently open** — every entry in `opportunities.json` whose
   deadline/event hasn't passed, sorted by deadline, "closing ≤10d" pulled out.
   **In-person spring entries are hidden** (`filters.hide_seasons=["spring"]`,
   `_hidden_season()`): in-person entries outside the `filters.whereabouts`
   region for their date are hidden. Online spring stays.
3. **Discovery feed** — new items from `ats: "rss"` sources (Google News query
   feeds, Reddit r/quant, HN) via `fetch_rss()`, keyword-gated by
   `watch_keywords`. Unverified; the user or Claude promote good ones into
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
   systems. The user found it on LinkedIn.
   **Event boards (2026-12-07):** firms keep separate Greenhouse boards just for
   programs: `jshiddenevents` (Jane Street, 13 live: FTTP, INSIGHT, SEE,
   BRIDGE...), `janestreetevents`, `fiveringsevents`, `optiveruscampusevents`,
   `akunacapitalevents` (all `program_board: true`), plus mixed campus boards
   `hrtcampus` and `chicagotradingcampus` (CTC's intern reqs live there, not on
   `chicagotrading`). On a `program_board` every posting counts as a program
   (track names like "LDN BRIDGE 2027 - Sales" would fail the staff-word
   filter); the role sweep and role alerts skip those boards. A config
   `company` field sets the display name; `apply_url` is where the push opens.
   SIG's "Discovery Program" category is trusted the same way (`program` flag).
   Programs are also listed at the top of OPEN_ROLES.md.
   **Program coverage (checked 2026-12-09)**, the 3-to-7-day sophomore /
   insight programs: event or campus boards (Jane Street `jshiddenevents`,
   Five Rings, Optiver, Akuna, HRT `hrtcampus`, IMC, DRW, Bridgewater, XTX,
   Tower, Jump, Point72 boards), SIG's API (Discovery category), Two Sigma
   Avature + `Program: Two Sigma New Seekers Summit` page, Millennium's campus
   Eightfold board + `Program: Meet Millennium` page (2026 apps ran through
   February 2026), D. E. Shaw's careers JSON + campus pages, `Program: G-Research
   Spring into Quant Finance (London)` (was `Abroad:`, digest only), and
   `Event:` pages for SIG, Two Sigma, HRT, Optiver, IMC, Akuna, Point72, DRW.
   Bot-blocked (403 from scripts): citadel.com / citadelsecurities.com program
   pages and HRT's /student-opportunities; the daily Chrome check (a scheduled
   task outside this repo) and OpenQuant cover them. `janestreetevents` 404s
   (the live Jane Street events board is `jshiddenevents`).
0. **⭐ Your top 5 right now** (2026-11-05, the user: "I never open it; make it so I
   can't miss the good stuff"). `_rank_candidates()` unifies every visible item
   (curated opps, firm programs, Devpost, MLH) and scores: kind base (in-person
   hackathon 45–50, firm program 40–45, trading comp 45, online hackathon 15,
   fellowship 25) + travel/housing paid 20 + prize (5/10/15) + deadline urgency
   (≤7d 15, ≤14d 10, ≤30d 5) + new 8 + in-person where the user will be 10 + Spain 5
   − calendar conflict 30 − a firm program outside the US 30 ("outside the US
   (lower odds)", 2026-12-09). **Applied** (`status: applied` in
   opportunities.json), excluded companies (Filtering 0) and ineligible items
   are excluded. Each pick carries a generated "why". The
   **subject line is the #1 pick** ("★ <name> — closes in Nd · +4 picks · N new"),
   not a count. An "✅ Applied" line lists what's done. Discovery (Reddit/
   news RSS) is **no longer rendered** (`filters.show_discovery` to re-enable).
4b. **"Go to this": local events** (2026-11-05, the user: "ANYTHING and EVERYTHING I
   might want to go to, at GT, in Atlanta and beyond"). `fetch_engage()` hits GT
   Engage's public CampusLabs search API (every registered club's events, ~600),
   `fetch_luma()` reads lu.ma city calendars (Atlanta / Madrid / NYC, events in
   `__NEXT_DATA__`). `digest_local_events()` keeps the next 45 days, requires a
   `DOMAIN_RE` hit (AI/quant/math/startups/career/outdoors/arts — generic words
   like "meetup" alone are not enough), drops `NOISE_RE` (worship, greek life,
   GBMs…), and shows in-person only if `_is_local()` matches the CITY the user is in on
   that date (`whereabouts[].local` regex / `default_local`). Capped at 60, "this
   week" first. NEW-flagged via `ev::`; first run is a silent baseline. GT's
   calendar.gatech.edu has no feed (Localist API 404s) — Engage covers it.
5. **Hackathons — two structured feeds, always complete** (added 2026-10-29,
   the user: "hackathons are LIT... hella money, amazing for resume, fun + travel"):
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
   Both NEW-flag via `mlh::<id>` / `dp::<id>`; in-person events outside the
   `filters.whereabouts` region are hidden.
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
says "a page changed"; it can't extract dates. When the user finds something (or
a watched page fires), add an entry. What the user wants: **fun + travel + merch**:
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
the user found it on a student club Discord.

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

## What the user sees first (2026-12-08, revised 2026-12-09): one ranking everywhere

The user: "prioritize the things that just came out that I need to apply to
quickly, but also the best ones: NYC, best companies." 2026-12-09: "stick to
the top and the top of the top, aim high" (tier matters most); "I'd rather
not do Fall 2027; don't prioritize F27 unless
it's amazing like Citadel; I'd rather jump on Spring 2028"; "def do not
prioritize international roles, my chances are so much lower", yet for
programs abroad "Sydney/London would be sick... true to my rule I should
always at least apply". `alert_priority(job, is_new, company)` is the sort key
(lower first) for pushes, Discord, the alert email and OPEN_ROLES.md:
0. **abroad last** (`intl_rank()`): 1 when the location names no US place, or
   the title names a place abroad and not the US ("QT Connect 2027 - EU/UK"
   sits on a New York board; "LDN SEE", "HKG FTTP"). Roles are US-only
   already, so this ranks programs abroad after every US item.
1. **new**: in `run_alerts` every queued item is new this run; in
   OPEN_ROLES.md, first seen under `NEW_DAYS` (3) days ago. Exception: DUE
   reminders lead rank 0 (`prio` (0, -1, ...), abroad or not). A deadline is
   the most apply-now item, and a `due3`/`due1` key fires once, so it must
   never fall into the "+N more" batch behind new roles (tested).
2. **firm tier** (`firm_tier()`, on `_canonical_company()` display names):
   0 `TIER1_QUANT` (Jane Street, Citadel incl. Citadel Securities, HRT, Jump,
   Two Sigma, D. E. Shaw, SIG, Optiver, IMC, Five Rings, Tower, XTX), 1 any
   other `QUANT_FIRM_NAMES` firm, 2 `TOP_TECH` (Google/DeepMind, Meta, OpenAI,
   Anthropic, NVIDIA, Apple, Microsoft, Amazon, Stripe, Netflix, Ramp), 3 the rest.
   New curated opportunities get a tier from their name.
3. (Removed 2026-12-09 evening: "Fall 2027 last within a tier". Fall 2027
   now ranks after a 2028 term only through `cycle_rank`, the last key.)
4. **location** (`loc_rank()`): 0 NYC anywhere in the list (`NYC_RE`), 1
   Chicago / SF Bay / Seattle / Boston / London (`_LOC_HUB_RE`), 2 other.
5. **liked role types** (`role_rank()`, `_LIKED_ROLE_RE`): ML / AI engineer
   or researcher, trading systems, low latency, member of technical staff,
   forward deployed, quant, SWE / SDE first.
6. **cycle** (`cycle_rank()`): 0 Summer 2028, 1 a bare "2028", 2 Winter /
   Spring 2028, 3 Fall 2028 (or a fitting grad window with no term named),
   4 off-cycle wording with no year, 5 Fall 2027 (a co-op's "2027" too),
   6 no year.

**Fall 2027 pushes (2026-12-09, revised).** A Fall 2027 role (`fall27_rank`:
a "Fall 2027" term, a co-op's bare "2027", or before `FALL27_UNTIL` an
off-cycle role with no year whose title says Fall only) pushes when
`fall27_pushes()`: tier-1 quant anywhere, any other top firm in NYC, a
`_LOC_HUB_RE` city (Chicago, SF Bay, Seattle, Boston) or California
(`_F27_LOC_RE`), or a blank location. The rest are recorded
`held: "fall-2027", f27v: F27_RULE` and stay in OPEN_ROLES.md only. A record
held under an older rule (no or older `f27v`) is decided again once, so the
morning's tier-1-only holds pushed when the rule widened (tested).

`run_alerts` sorts on abroad-last first (an item abroad goes after every US
item, whatever its urgency), then the urgency rank (0 urgent, 1 high, 2),
then the rest of the ranking via a `prio` map keyed by alert key (pages,
hackathons, local events and trackers have no entry, `PRIO_DEFAULT`, and keep
their order). The
top `max_per_run` items get their own push; ntfy pushes go out in REVERSE
(the "+N more" batch first, the best item last) because phones list the
newest notification on top. Discord and the email read top-down and keep the
queue order; the email lists this run's items before any held from a failed
send.

**OPEN_ROLES.md** sections are unchanged (target term, off-cycle no year,
programs, no year, changed pages), but each is now ONE table in
`alert_priority` order: `| Firm | Role | Term | Location | Open since |`
(programs: `| Firm | Program | Location | Open since |`). Same-title postings
across cities still collapse to one row (never across terms); the row links
the best-ranked posting (the NYC one), lists its city first, ranks on EVERY
city (not just the 3 the cell shows) and takes the group's earliest date, so a
new city for an old role is not "new" (its push still fires).
"Open since" comes from `open_since()`: the `seen` stamp on
`alert::role::<_role_key>` (programs: `alert::prog::<url>`, stamped since
2026-12-08; older program records show "-"). No record yet means first seen
this run (the hourly sweep writes the file before `run_alerts` records new
roles), so today. A record written by a silent baseline (`baseline: true`:
the 2026-12-07 alert baseline, a newly added board) reads "by 2026-12-07"
and is never new: the role was already open then. Rows first seen 3+ days ago
say "(open Nd)" ("(open Nd+)" for baseline rows). Because the cell ages daily,
the file changes (and commits) at least once a day.

## Alert email (2026-12-08): exactly the push set

The user, 2026-12-08: "why am I getting so many BS emails... some of these said
2027 graduation dates." The hourly sweep emailed every NEW relevant role
(`build_email_html`, "N new role(s) just opened"), undated ones included, while
the phone held those back. That email is gone. `run_alerts()` now sends one
email per run (hourly sweep AND fast ALERTS_ONLY poll) with exactly that run's
queue: every role, program, opportunity, page change, hackathon, deadline and
tracker item that pushed, batched "+N more" ones included. Subject is the top
item: "[Watcher] OPEN: Stripe SWE Intern 2028 (+2 more)". Sent at any hour
(quiet hours only delay pushes and texts). Each item's `alert::` record gets
`emailed: <date>` and is never emailed again; a failed send waits in
`alert::email_pending` and goes out with the next run. The hourly sweep loads
state ~20 min before it alerts, so right before `run_alerts` it merges the
newer committed `alert::` / `alertbase::` / `alertpw::` / `jd::` records
(`merge_remote_alert_state`, Actions only): a role the fast poll already
pushed and emailed is not sent twice. The log prints a recipient count, never
the addresses (public logs). Inert without
`SMTP_USERNAME` / `SMTP_PASSWORD` / `EMAIL_TO`. `DRY_RUN=1` writes
`alert_email_preview.html` (gitignored). Undated roles are in OPEN_ROLES.md only.

## Phone alerts (2026-12-04): the channel the user actually reads

The user: "the emails aren't valuable, I never go through them. Text me the SECOND
something opens; apply-within-a-day is what matters." Free path: **ntfy.sh**
push (iPhone ntfy app subscribed to the topic in the `NTFY_TOPIC` repo secret).
`run_alerts()` runs at the end of every hourly sweep AND in a fast
`ALERTS_ONLY` poll (since 2026-12-12 a self-chaining loop polling every ~10
min, see "Alerts loop" below; ~1-2 min per poll). It also buzzes MLH in-person hackathons where the user will be (not
starting within 5 days unless local), Devpost in-person ≥$5k (location must be
positively US/Canada/Europe) or online ≥$25k, and GT Engage events with top
firms / hackathons / career fairs. Push a commit tagged `[ntfy-check]` to
prove the secret end to end. Original categories: new program posting on a
top-firm board, new opportunities.json entry, watched Event:/Program: page
keyword change (7-day cooldown), DUE in 3d / 1d for unapplied items.

**Loud channel: Discord webhook (2026-12-08, primary).** Verizon killed
email-to-text (below), and the user lives on Discord. Every urgent (rank-0) alert,
the same set ntfy sends at priority urgent, is POSTed to the `DISCORD_WEBHOOK`
secret (a webhook in a private one-person server; the channel's notifications
are set to All Messages) as `{"content": "**OPEN: Citadel SWE Intern Fall
2028**\nSoftware Engineer Intern · New York, NY\n<url>"}` (`discord_payload()`;
line 2 is a queue item's 7th field, `Title · Location`, for roles and
programs, else its body). `allowed_mentions` is empty, so nothing in a posting
title can ping, and title markdown is escaped. Urgent overflow past
`alerts.max_per_run` goes as ONE "+N more" message linking OPEN_ROLES.md
(`discord_batch_payload()`). **Quiet hours: sent anyway**, unlike ntfy and
SMS: Discord follows the phone's own Do Not Disturb / Sleep Focus, and the
messages wait at the top of the channel for the morning, so there is no hold
queue. Both paths (hourly sweep, fast poll) send; dedup is the `alert::` keys,
since run_alerts only queues items it has never recorded. The webhook URL is
a credential (anyone with it can post): it is never printed, request errors
are logged by exception type only (a requests error message contains the
URL), and a value that isn't a discord.com webhook URL is refused. 429s
(after `retry_after`) and 5xx are retried, 3 tries; any error is caught
(type logged only) so a Discord outage never costs the state save. A message
that still fails is not retried later (ntfy and the email still carry it).
Inert without the secret; `DRY_RUN` prints the message. The `[ntfy-check]` step sends "TEST: Discord
alerts work". Setup: private server, channel, Edit Channel → Integrations →
Webhooks → New Webhook → Copy Webhook URL → repo secret `DISCORD_WEBHOOK`.

**SMS (2026-12-07; dead for Verizon since 2026-12-08).** Verizon decommissioned
email-to-text: the test text to `@vtext.com` bounced "550 5.1.1 Blocked.
Decommission of Email to Text Vtext/VZWPix", and `vzwpix.com` is gone too.
`sms_gateway_dead()` makes `send_sms()` / `_sms_alerts()` skip an `SMS_TO` on
either domain (one log line per run, "Verizon email-to-text is decommissioned;
SMS skipped", no address; nothing is held), so Gmail stops collecting a
bounce every run. The code stays for other carriers' gateways. Original
design: urgent (rank-0) alerts, the same ones ntfy sends at
priority urgent, also go out as a plain text through Verizon's email-to-SMS
gateway: `send_sms()` mails `sms_text()` (short title + link, at most 160
ASCII characters; a long link becomes `_short_url()`, e.g. a Greenhouse job by
id) to the `SMS_TO` secret (10-digit number + `@vtext.com`) through the
existing SMTP secrets. The number lives only in that secret (public repo, and
public Actions logs: it is never printed). Quiet hours 23:00-08:00 local
(`_local_now`): texts wait in `alert::sms_pending`; the first run after 08:00
sends them as one batched text (`sms_batch_text`). Inert without `SMS_TO`;
DRY_RUN prints. The `[ntfy-check]` step also sends a test text.
**Pushover (optional, parked):** urgent alerts also go to Pushover emergency
priority via `_pushover_emergency()` (repeats every 60 s until acknowledged)
when the `PUSHOVER_TOKEN` + `PUSHOVER_USER` secrets are set ($5 iOS app).
Skipped in quiet hours. SMS, then Discord, replaced it as the main loud channel.

**Role pushes (2026-12-06):** ntfy priority 5 (`urgent`) with tags, a short
title from `_short_alert_title()` ("OPEN: Citadel SWE Intern Fall 2028";
programs say "PROGRAM OPEN: ..."), the full title and location in the body,
and `Click=<posting url>`. The first pushes went unnoticed, so the
DISCOVERY-PLAN setup turns on Time Sensitive + a custom sound. One per role, keyed `alert::role::<_role_key(url)>`: Greenhouse and Amazon
links key by job id (`greenhouse:<id>`, `amazon:<id>`), so the board link, the
firm's `?gh_jid=` careers link and a tracker's link share one key; other URLs
drop the query and `/apply`, but keep a job-id query param when the path has
no id. **Gotcha #14 (2026-12-07):** the old key dropped every query string, so
all of Jump's (`jumptrading.com/hr/job?gh_jid=`), HRT's and Squarepoint's
roles shared ONE key and only the first could ever buzz.
`_role_key_legacy()` keeps the old key for a one-run migration per path
(`alertbase::rolekey2::<path>`): roles known under the old key are re-keyed
silently. Only
top firms (quant sorted first, then big tech). The hourly sweep passes its
gated roles; the fast poll runs `alerts_role_check()` itself: every top-firm
board (greenhouse/lever/ashby/workable/smartrecruiters/workday/amazon/google/
apple) plus `alert_source: true` feeds (Simplify, OpenQuant), sharing one
cached poll with the programs sweep (`_poll_boards`, 150 s budget). Each path
has its own silent baseline marker (`alertbase::role::sweep` / `::fast`)
because they see different source sets. Undated roles before June 2027 are
recorded `held` and never buzz; JD-check failures are recorded `dropped`.
**Tracker probe:** `alerts.tracker_probes` repos (Simplify / vanshb03 /
speedyapply / NUFT / zapply / notify-careers / Boardsweep / jobbie / sndsh404
2028 names; Ouckah and cvrve have no tracker repos as of 2026-12-07) are checked via the GitHub API
(`GITHUB_TOKEN` in Actions) each alert run; the first 200 pushes "NEW 2028
TRACKER LIVE" once. Then add that repo as a source.
**Silent-miss audit (2026-12-26).** Ways a real opening could stay quiet, now closed (one test each):
- *Reused link.* `alert::` keys are permanent, so a posting URL reopened for the next cycle never pushed. Records now
  carry `last` (last day seen) and `terms`: a role or program back after `REOPEN_GAP_DAYS` (28) away, or a role that
  newly names a target term, is decided again. First run of the term rule is silent (`alertbase::terms::<path>`).
- *Tier-1 quant with no year* pushes now ("no year posted, so check which summer it is"); other firms still wait for
  `undated_alert_from`.
- *Recorded but never delivered.* A push ntfy refused was still marked done. It waits in `alert::push_pending` and is
  resent next run.
- *Blind firm.* `check_blind_firms()`: no board of a firm loading for 6 polls (tier-1, OpenQuant) or 24 (others) pushes
  "can't see <firm>", weekly after that, then "BACK UP" (`alert::blind::<firm>`). Says nothing if every board failed.
- *Dead watcher.* `send_heartbeat()`: one quiet push a day after 9am local; its absence is the alarm. Sundays also Discord.
- *Page change inside the cooldown* keeps the old fingerprint, so it still fires later (2 days tier-1, 7 others).
- *Program names.* `discover` joined `PROGRAM_TITLE_RE`; `title_require_any` gained STEP, Explore, Propel, STAR, Meta
  University and first/second-year wording. A posting the tracker marks applied / dismissed never pushes (`_settled_keys`).

**Loud vs quiet (2026-12-30): "clogged up, I'm going to stop looking" + "I'd rather know absolutely everything".**
- 40 of the 49 alerts in two weeks were scouted hackathons, events and off-target jobs, all sent as urgent.
- *Loud* = its own buzz: roles, firm programs, DUE reminders and new entries that `_opp_is_loud()` says yes to, pages of
  top firms (tier < 3), GT events by a tier-1 quant firm, blind firms.
- *Quiet* = one line in the 9am heartbeat push ("Watcher is alive, 4 smaller things new") and one email with the links:
  hackathons, other events and pages, quiet entries. Kept as `alert::quiet::<key>`, one record per item (a list would lose
  items when two runs save at once), marked `sent` only after ntfy accepts the push. Nothing is dropped.
- **Judged by reading, not by name.** Every `opportunities.json` entry carries `alert` ("loud" / "quiet") and `alert_why`,
  written by whoever read the page (the scheduled tasks and curators). `validate_opportunities` refuses an entry without
  it. The name rules in `_opp_is_loud` are only the fallback: they read "Virtual" as the Virtus lookalike and hid a SIG
  event. Wide filters gather, a reader sorts. `alert_why` is public: about the opportunity only.
- **The loud bar (tightened 2026-12-31):** eligible and open now or about to be; trading, quant, SWE or ML; and a top quant
  firm, AI lab, big tech or a famous name with cooler work. Strict for summer roles, looser for fall / off-cycle. Banks,
  small trading competitions and hackathons are quiet. The full wording lives in the scheduled tasks' prompts.
- GitHub Models (free AI inside Actions) was retired 2026-07-30, so the reading happens in the scheduled tasks. Doing it
  in the hourly run would need a paid API key as a repo secret.

**Alerts loop (2026-12-12).** GitHub fired 31 of ~504 scheduled slots in a
week (~6%, `recruiting/SOURCE-AUDIT-2026-12-10.md`), so the twice-hourly cron
polled 2-4 times a day. The poll now runs as a self-chaining loop: job
`alerts-loop` (a `workflow_dispatch` with `mode=alerts, chain=1`, run name
"Alerts loop", concurrency group `alerts`, `timeout-minutes: 350`) runs one
poll every hour (`POLL_EVERY_SECONDS` 3600; was 600 until 2026-12-13, Alex: "hourly, as long as I know within a couple hrs") and starts none after
`LAST_START_MINUTES` (320; a poll is at most 17 min, so it ends inside the
step's 340). Each poll does `git fetch` + `git reset --hard origin/main`
(fresh state and config; skipped when the previous save failed, so unsaved
records ride along to the next save), runs the unchanged `python watcher.py`
with `ALERTS_ONLY=1` (`timeout 720`), then `save_state.py` commits and
pushes; a failed or hung poll or save is logged and the loop goes on. The
loop is inline YAML on purpose: a script in the repo would be rewritten under
the running shell by that reset. At the end (`if: !cancelled()`, and only if
the loop step ran at least 30 min, so a setup failure can't start a dispatch
storm) it lists "Alerts loop" runs by status (in_progress / queued / pending /
waiting / requested) through the API and dispatches its successor with
`GITHUB_TOKEN` (`actions: write`; GitHub's documented exception: such
dispatches DO start runs) unless one is already queued; a failed check
dispatches anyway. The `alerts` group allows one running + one pending run
(a newer pending cancels the older), so two loops never poll at once and a
duplicate dies at its predecessor's check. Gap between loops ~1-2 min every
~5.5 h. **Backstop:** the `7,41 * * * *` schedule (and any `mode=alerts`
dispatch without `chain`, e.g. the Run workflow button) runs job
`alerts-kick` in group `alerts-kick`: it exits in seconds if a loop is in
progress or queued, else dispatches one; if it cannot dispatch it runs a
single poll itself. **Stop the chain:** cancel the running "Alerts loop" run
and set repo variable `ALERTS_LOOP=off` (then the backstop only runs single
polls). **cron-job.org is now optional** belt-and-suspenders: dispatching
`mode: alerts` every 10 min just runs the kick, which restarts a broken
chain within 10 min (setup in `recruiting/DISCOVERY-PLAN.md`). Confirm the
chain is alive: `https://api.github.com/repos/Alex-Epstein/internship-watcher/actions/runs?event=workflow_dispatch`
shows an "Alerts loop" run `in_progress`.
**State saves (`save_state.py`, 2026-12-12):** the loop commits every ~10 min
while a sweep holds its checkout ~20 min, so every run (sweep, digest, loop
poll) saves through a key-level three-way merge of `seen_jobs.json` (base =
merge-base of HEAD and origin/main, ours = its file, theirs = origin/main): a
key only one side changed takes that side, both changed takes ours, a change
beats a deletion, `jd::` keeps the higher `_jd_rank`. For `alert::` /
`alertbase::` / `alertpw::` keys the base is the snapshot
`merge_remote_alert_state` imported (sha in `.git/alert-merge-base`), so a
record the sweep only copied never reverts a newer one the loop pushed. An
unreadable or invalid remote file, or a merge that would drop >10% of the
keys, aborts the save (never a `{}` state). Renders
(OPEN_ROLES.md, TOP_PICKS.md, opportunities.ics) are ours only if the run
changed them. 5 push attempts, then the next run saves again. Tested
(`test_merge_state_*`). A sweep and a loop poll deciding the same new item
within the same ~2 minutes can still both push it (one duplicate, never a
miss).
Once per item via `alert::*` keys; first run per category is a silent
baseline. **Per-board baseline (2026-12-07):** a board added later is ALSO
silent on its first successful poll (`alertbase::boards::prog` /
`::role` list the baselined board ids; `_fresh_boards()`), so a new board's
existing postings never flood the phone. Only a successful poll by the path
that processed the board's items marks it (roles: the sweep loop's
`_SWEEP_OK` or the fast poll's `_BOARD_OK`). "Has an item in state" counts as
known only on the one migration run, and a role another known board also
reports (merged in `_board`/`_boards` through dedup) still buzzes. **Programs
abroad (2026-12-09)** (London, Dublin, Amsterdam, Hong Kong, Sydney...) push,
go to Discord and are emailed like US ones (until then Hong Kong / Sydney ones
were held `region`), but rank after every US item (`intl_rank`), so when the
run hits `max_per_run` they are the ones batched into "+N more". Never dropped
(tested). Internship ROLES abroad are still dropped by the US-only gate.
**Monthly board probe:** `probe_greenhouse_boards()` (fast alert run, state key
`probe::gh_boards`) tries `<quant firm><events|campus|campusevents|hiddenevents|
talentcommunity>` Greenhouse tokens and prints `+ probe:` lines for boards that
exist but aren't in config. Add good ones by hand.
The batched "+N more" push links to OPEN_ROLES.md. Quiet hours 23:00–08:00 local (Madrid time while the
current `filters.whereabouts` label says Madrid, else ET) via ntfy `Delay`. Max 6 per run, rest batched. The scout runs
every 2 days; anything it adds gets texted on the next hourly run.

## Who this is for (drives all filtering)

- `filters.profile` in config.json carries grad_year (2029) and class_year
  (sophomore) for the gates, the scout and eligibility notes: sophomore-only and
  first/second-year programs COUNT, and **Summer 2028 internship recruiting is
  live** (opens ~Aug 2027). Everything else about the user is in the private
  context file (see the top of this file).
- Clearance roles are **not broken into their own email section** (since
  2026-07-22). `clearance_keywords` / `is_clearance()` are still computed for
  logging only.
- **Role email (2026-12-08)**: no longer a ranked list of every new role
  (`build_email_html` and its 4 categories were removed). It carries exactly the
  push set, quant firms first; see "Alert email".
- Targets: quant (dev / research / trading), SWE, ML / AI / CV, robotics,
  national labs, REUs / research programs. **No Palantir and no defense
  (2026-12-09)**: "Morally and on my resume, I don't want to do Palantir, and
  I almost definitely don't want defense." See Filtering 0.
  **Fall 2027 is wanted again at big names** (revised 2026-12-09) and
  **programs abroad rank last** (see "What the user sees first"). Allocation:
  about 70% top quant, nearly as much for top big tech (Ramp, Stripe), the rest anything else (2026-12-09).
  **2026-12-08:** anything technical, off-cycle especially; NOT investment or
  finance-business roles, no PhD-only or Master's-only roles (Filtering 1a, 3b).
- **Fall 2027 through Fall 2028 only (see CURRENT MODE). US-only** (2026-07-22): non-US roles are dropped from the email,
  TOP_PICKS, and OPEN_ROLES via `_is_us_location()` at the sweep's `relevant` stage
  (drops are logged `[-N non-US]`). Western Europe/AUS/Brazil, previously allowed, are
  now excluded. To re-enable a region, edit `NON_US_RE`.

## Layout

| File | Purpose |
|---|---|
| `.github/workflows/watch.yml` | Hourly cron + manual "Run workflow" button |
| `watcher.py` | All logic. Fetchers → filters → dedup → email |
| `save_state.py` | Commits + pushes run state with a key-level merge of `seen_jobs.json` (see "Alerts loop") |
| `config.json` | Sources + filters. **Most changes belong here, not in code.** |
| `seen_jobs.json` | State. Auto-committed each run. Never hand-edit. |
| `OPEN_ROLES.md` | Auto-generated tables of gated roles (top firms + big tech, target cycle, US), then programs, then roles with no year, then watched pages that changed in the last 7 days. Rows in `alert_priority` order with an "Open since" column (see "What the user sees first"). Written by the hourly sweep AND the fast alert poll (only after a complete role check; only when the content changed). See gotcha #15. Never hand-edit. |
| `NEW_AT_TOP_FIRMS.md` | Auto-generated: every posting first seen in the last 7 days on a top-firm board, whatever the gates did, with the watcher's verdict. Read by the `new-postings-judge` scheduled task. See gotcha #18. Never hand-edit. |
| `applications.md` | **Private, gitignored** (repo is public!). The user's application tracker: one section per role: company, status, resume used, notes. Claude edits this directly on request. Never commit it. |

**Secrets (repo → Settings → Secrets → Actions):** `SMTP_USERNAME` (a Gmail
address), `SMTP_PASSWORD` (Gmail **App Password**, not the account password),
`EMAIL_TO`. Optional: `USAJOBS_API_KEY` + `USAJOBS_EMAIL`, `NTFY_TOPIC`,
`DISCORD_WEBHOOK` (the loud channel, see "Phone alerts"), `SMS_TO` (inert for
Verizon), `PUSHOVER_TOKEN` + `PUSHOVER_USER`.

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
| `github_md` | Tracker repos whose data is a markdown **table** (sndsh404, speedyapply, quant-scraper, sifterfinance...). Columns come from each table's header (Company/Organization/Firm, Role/Position, Location, Season/Term). Options: `cycle_year`, `start_at`/`stop_at` (line regexes bounding the parsed part), `skip_rows`, `mark_intern` (internship-only section), `heading_terms` ("## Summer 2028 ..." labels its rows). A link repeated later in the file keeps its first row. |
| `eightfold` `avature` `deshaw` `icims` `pinpoint` `oracle_hcm` | Careers sites with no Greenhouse/Lever/Ashby board (2026-12-07): Millennium, Netflix, Microsoft; Two Sigma; D. E. Shaw; GTS; Wolverine; Uber. |
| `nuft` | Parses the NUFT quant README for board links, then polls them. |
| `autodiscover` | **The big one.** Harvests every apply URL from all trackers, decodes each company's ATS board, and polls ~211 boards **in parallel**. Self-expanding: any company a tracker adds gets polled from then on. |
| `pagewatch` | Change-detector for feed-less pages (NASA OSTEM, SULI, Lockheed, JHU APL...). Alerts when watched keywords appear/change. `watch_counts: true` hashes keyword counts instead, for list pages that already contain every keyword (QuantVault insight-programs list). |
| `sig` | SIG's careers-site JSON API (`careers.sig.com/api/jobs`, ~272 postings, 3 pages of 100). `_sig_job()` normalizes; the "June 2028 Start" tag becomes `terms` for the cycle gate; Discovery-category postings get `program: true`. URL `careers.sig.com/jobs/<id>?lang=en-us` (matches Simplify's). |

Failed sources are **skipped and logged** (`x <name> skipped`), never crash the run.
Read the Actions log to see which sources actually resolved.

## Filtering (`config.json` → `filters`)

0. **`exclude_companies` (2026-12-09)**: no Palantir, no defense. A dict of
   display name → aliases (Palantir, Anduril, Lockheed Martin, Northrop
   Grumman, RTX / Raytheon, General Dynamics, BAE Systems, L3Harris, Leidos,
   Booz Allen, SAIC, Shield AI, Saronic, Epirus, Huntington Ingalls, CACI,
   ManTech, Peraton, Sierra Nevada Corp, Rebellion Defense, Vannevar Labs,
   Castelion, MITRE, Johns Hopkins APL, MIT Lincoln Laboratory).
   `_excluded_company()`: aliases match whole words ("Mosaic" is not SAIC);
   longer than 5 characters they also match the START of the compacted name
   (board tokens like `andurilindustries`; a prefix, so "HumanTech" is not
   ManTech). An alias starting with `^` matches only at the start of the name
   (`^rtx`: the company RTX, not "NVIDIA RTX AI Hackathon"). Applied in the
   hourly sweep loop and the fast poll before the top-firm check
   (`_excluded_job`), in `is_relevant` when the job has a company, in
   `open_roles_roles`, `sweep_firm_programs` (programs), new-opportunity /
   deadline / hackathon / GT Engage pushes and the digest's top picks.
   Pagewatch items (`bypass_filters`) skip it; their defense pages are off. Logged
   `excluded-company:<name>` (first live run: General Dynamics 35, L3Harris
   31, Palantir 26, all from Simplify). Palantir and Anduril left
   `BIG_TECH_NAMES` / `TOP_TECH`; Palantir left the GT Engage and local-event
   regexes. Their config sources (RTX, Northrop, Anduril, Palantir, Shield AI,
   the Lockheed / L3Harris / Leidos / Booz Allen / GDMS pages, Lincoln Lab,
   JHU APL, MITRE, NREIP, NSIN, CIA, DoD SMART / Cyber Service Academy,
   Lockheed scholarship, MITRE eCTF) are `enabled: false` with a dated note.
   Left on: USAJOBS (generic), Sandia / JPL / NASA (labs), GTRI (GT careers),
   NSA Codebreaker (a competition), SpaceX, Scale AI.
1. `title_keywords` — must look like an internship
1a. **Investment / finance-business titles (2026-12-08)**: the user: "I'm down for
   ANYTHING technical: SWE, big tech, engineering, ML, CV, quant dev, quant
   research, quant trading... keep all of them open, especially off-cycle.
   NOT investments. No PhD." `title_exclude_business` (investment associate /
   analyst / banking / banker, private equity, equity research, wealth, sales,
   capital markets, hedge fund associate) drops a title, whole word with plural
   allowed (`_business_title()`), logged `business:<term>`, unless the title
   also has a `title_business_keep` word (software, swe, developer, data
   engineer / scien, machine learning, ml, ai, quant, quantitative,
   systematic, algorithm), as `title_domain_keep` does for hardware: "Software
   Engineer Intern, Sales Technology", "Quant Capital Markets Intern",
   "Systematic Equity Research Intern" are technical and stay. A tech word
   right before "sales" names the product ("Software Sales Intern",
   `_TECH_SALES_RE`) and still drops; so does "Sales Engineer Intern".
   Bridgewater's "2028 Investment Associate Intern" had been let in on purpose
   (`investment associate` was in `title_require_any`; removed). `sales` moved
   here from `title_exclude`, whose substring match also dropped "Salesforce
   Developer Intern" (gotcha #7). Quant research / trader / developer,
   research engineer and ML / CV / AI titles all pass (tested).
1b. **Non-CS titles (2026-12-08)**: `title_exclude_domain` (asic, fpga, chip,
   hardware, electrical, mechanical, vehicle design, flight science, thermal,
   battery, data center...) drops a title unless it also has a
   `title_domain_keep` word (software, developer, swe, machine learning, ai,
   ml, data scien, quant, trading, compiler, backend, infrastructure,
   platform, sre, algorithm, nlp...). `_non_cs_title()`,
   word-boundary (terms of 5 chars or fewer are whole words, so "quant" is not
   "quantum"). Logged `non-cs-domain:<word>`. "ASIC Engineer Intern" and
   Amazon's "Applied Scientist Intern, Prime Air Flight Sciences, Vehicle
   Design" got through before because `asic` was a domain word and "Modeling"
   matched `model`. `asic` / `fpga` / `hardware` are out of `title_require_any`.
   FPGA drops on purpose (RTL work); delete it from the list to get HFT FPGA
   internships back.
1c. **Technical roles pass (2026-12-08)**: the user: "anything technical: SWE,
   big tech, ML, CV, quant dev, quant research, quant trading... researcher /
   scientist roles are fine if they only need a bachelor's". Every title in
   `TECHNICAL_TITLES` (tests/test_core.py, one test per title) passes every
   gate at Jane Street, Citadel Securities, Google and OpenAI in a target
   cycle: Data Scientist / Engineer, Quantitative Analyst, Quantitative /
   Trading / Desk Strategist, Strats, Applied Scientist, Research Engineer /
   Scientist, ML Engineer, AI Engineer, SRE / Infrastructure / Platform /
   Security Engineering, Trading Systems / Execution / Low-latency Developer,
   Technology Analyst, Forward Deployed Engineer, Production Engineer, Member
   of Technical Staff, Quant Developer / Researcher. Gaps closed:
   `title_require_any` gained `strats`, `desk strat`, `technology analyst`,
   `tech analyst`, `forward deployed`, `low latency` / `low-latency`,
   `production engineer`, `technical staff`; `title_keywords` gained
   `summer analyst` ("Summer Analyst - Strats"). A bare "Strats Analyst" or
   "Forward Deployed Engineer" with no intern word is full-time and drops.
   **Bare `strategist` is deliberately NOT a domain word**: it let Growth /
   Ads / Portfolio / Client / Account / Deployment Strategist interns through
   (review 2026-12-08); `NON_TECHNICAL_TITLES` pins those drops, each logged.
   `hr technology analyst` is in `title_exclude_business` because `technology
   analyst` became a domain phrase. Left out on purpose: `systematic` (would
   admit "Systematic COO Intern"), `performance engineer` (Waymo's hardware
   "Sensor Performance Engineer"). Scientist roles rely on the PhD-only JD
   check (3b). In the recorded 2026-12-08 fast poll this newly passed only
   Coinbase "Forward Deployed Engineer Intern" (two postings, not yet a target
   cycle).
2. `title_require_any`: must be a CS/math domain
3. `title_exclude` (substring): PhD / Ph.D / Doctoral / Doctorate / Postdoc /
   Masters titles, non-CS engineering, staff levels.
3b. **PhD-only / Master's-only JDs (2026-12-08)**: Amazon's "Robotics Applied
   Scientist II Intern" passes every title gate; its JD wants "current PhD
   students" who "are enrolled in a PhD". `_degree_only()` reads the JD the
   gates already have (no extra fetch): the board's own description, or the
   posting `_verify_with_jd` fetched, whose verdict is cached as `deg` on the
   `jd::` record ("phd", "masters" or ""). A record from before the check
   (`_jd_pre_degree`: no `deg`) keeps its cycle verdict for the run and is read
   once more for the degree; a transient error leaves it unsettled (never
   "not PhD-only" unread), a gone posting settles with `deg: ""`.
   `merge_remote_alert_state` prefers a committed record that has `deg`.
   "currently enrolled in / pursuing a PhD", "PhD students /
   candidates", "doctoral candidates", and the Master's equivalents drop the
   role, logged `jd-degree:<kind>-only` (run_alerts records
   `dropped: phd-only`), unless the JD also takes undergraduates (Bachelor's,
   undergraduate, BS/MS/PhD, B.A. or Ph.D., sophomores, "juniors, seniors",
   college students, penultimate-year, class of 20xx, all degree levels).
   "Who hold a Bachelor's" is a credential, not an opening ("a bachelor's in
   progress" is one). A PhD line that points elsewhere or isn't a requirement
   ("should apply to ... instead", "not eligible", "may apply", "welcome")
   doesn't count. Up to two words may sit before the degree ("enrolled in a
   full-time PhD program", "in a graduate (MS/PhD) program"). Biased to keep: a
   stray "undergraduate" anywhere in the JD rescues it.
   First live run: 13 drops, all real (Amazon AS / Research Science, Point72
   QR "MS or PhD candidates", Pinterest UX Quant Research, Sierra, NVIDIA
   research, Amazon SDE "enrolled in a master's degree").
   **Widened 2026-12-09:** Voleon's "Research Intern" got through with
   "Current graduate student in a quantitative discipline, expecting to attain
   a Ph.D. degree in December 2027, or anytime in 2028". Enrollment verbs now
   include "expecting / expected to attain / receive / complete / earn /
   obtain / finish", "currently completing / earning...", "graduate with", and
   "current graduate student ... Ph.D." in one sentence counts (tested).
4. **Cycle check** — see gotcha #1 below
5. **US-only gate** (`_is_us_location`) — clearly-non-US roles are dropped after the
   relevance check; empty/ambiguous locations are kept (never silent-drop a US role).
   A state code counts as US only in capitals after a comma or space and not
   followed by another capitalized word (2026-12-09: WorldQuant "Beijing OR
   Shanghai" passed as Oregon).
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

4. **State pushes must merge with a moved `main`.** Editing files via the GitHub
   web UI (or another run's state commit) moves `main`, and a plain push fails
   non-fast-forward. Since 2026-12-12 `save_state.py` fetches, merges
   `seen_jobs.json` by key and retries; a text `git pull --rebase` of that 1 MB
   JSON conflicts and left the old step mid-rebase.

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

15. **OPEN_ROLES.md showed junk (2026-12-07).** The file the "+N more" push
   opens listed pagewatch "Page changed - check Quant SPA: AQR..." notices as
   roles under "## Quant SPA: ..." headings, plus Summer-2027 "2027" interns.
   Causes: only the hourly sweep wrote it and GitHub fires that a few times a
   day, so the 01:58 UTC file came from code that predated the target-cycle
   gate; and the writer grouped by config source name and treated pagewatch
   items as roles. Now `open_roles_roles()` re-checks every row (no pagewatch,
   top firm by `_canonical_company()`, target-cycle gate, dedup by role key),
   `render_open_roles()` groups by firm display name (no config prefixes), and
   the fast alert poll rewrites the file too. Changed pages get their own
   section from `changed` stamps (`_mark_page_changes`); a first fingerprint is
   a baseline, not a change. Preview with `DRY_RUN=1 OPEN_ROLES_PATH=<scratch
   file>`; a plain DRY_RUN never writes it.
16. **Company aliases match other companies.** "sig" matched SIG SAUER,
   "apple" Apple Bank, "cohere" Cohere Health and Coherent, "sierra" Sierra
   Space, "headlands" Headlands Research, "virtu" Virtus, "cruise" Windstar
   Cruises (alias dropped). `_NOT_TOP_COMPACT` excludes them; add to it when a
   tracker shows a new one.

18. **Keyword gates miss oddly named programs (2026-12-13).** "Explore HRT"
   (Greenhouse `wehrtyou` 8447676), a rolling, travel-paid sophomore program,
   was polled every run for 2 days and dropped (`no-intern-word`): no
   internship word and no `PROGRAM_TITLE_RE` word (explore / preview / sneak
   peek / early engagement were added in 68fe299). No regex foresees every
   name, so two layers now back the gates:
   - **`NEW_AT_TOP_FIRMS.md`** (committed, public posting data only): every
     posting first seen in the last 7 days on a top-firm board the watcher
     polls (`_new_top_board`: firm boards in `ROLE_ATS`, not trackers or
     OpenQuant), split into "Not pushed: judge these" and "Already pushed",
     each with its verdict (`posting_action`: the `alert::prog::` /
     `alert::role::` record, else a quiet replay of the role gates,
     `_gate_verdict`, e.g. `dropped: no-intern-word`). Written after
     run_alerts by the hourly sweep and every alerts-loop poll, only when the
     content (not the stamp) changed; in `save_state.RENDERS`. Over 400 rows,
     obvious senior / staff / manager titles with no student word are left
     out (counted); over 800, the oldest. A board that failed this run keeps
     its rows from the previous file. Preview: `DRY_RUN=1 ALERTS_ONLY=1
     NEW_AT_TOP_PATH=<scratch file> python watcher.py`.
     First-seen state: one `seen7::<board id>` record per board (8-hex hashes
     of `_role_key` in `base`, `{hash: date}` in `new` for 8 days;
     `update_seen7`). A board's first poll, and any poll where over half the
     postings (and over 50) are unknown at once, are silent except postings
     the board itself dates in the window (`posted`: Greenhouse
     first_published, Ashby publishedAt, Lever createdAt). Only full-list
     APIs are compacted; paged search boards (Workday, Amazon, SIG...) never
     are, so a sliding window can't make old postings new. `save_state.py`
     merges two runs' `seen7::` records by union (earlier date wins).
   - **The judge**: scheduled Claude task `new-postings-judge` (local
     scheduled-tasks, 3x a day) fetches the raw file from GitHub, reads every
     not-pushed row with judgment (opening the posting when the title is
     ambiguous), and for a real student opportunity adds an
     `opportunities.json` entry (commit "Judge: <name>", which makes the
     watcher push it) and sends a desktop push. Its log and state live in
     `recruiting/` (private).

19. **A many-page board fails when one page fails (2026-12-27).** Workday and
   Microsoft answer 429 to GitHub's shared addresses most of the time. From
   Dec 13 to 27 Arrowstreet and Peak6 (1 request each) failed in about 80% of
   400 saves, NVIDIA (13 pages, all needed) in 399: one refusal dropped every
   page, in the sweep and the fast poll alike. `_polite()` waits and retries a
   429 (3, 8, 20 s or `Retry-After`, at most `RETRY_DEADLINE` seconds per
   board), then still fails loudly. Second route: a private script on the
   laptop reads the boards marked `alert::blind::` a few times a day, since
   they load fine from a home address. The blind-firm alert found this one
   day after it was added; before it, "NVIDIA skipped" was only a log line.

## Pending / next upgrades

- **Simplify is wired in (2026-12-06):** `SimplifyJobs/Summer2027-Internships`
  `listings.json` is a `github_json` source (`alert_source: true`) and an
  autodiscover input. Its per-row `terms` already carry Summer/Spring/Winter
  2028. When the `*2028*` tracker repos appear (the tracker probe pushes), add
  them the same way. (Probe:
  `https://raw.githubusercontent.com/<owner>/<repo>/dev/.github/scripts/listings.json`)
- **Autodiscover in narrowed mode polls only top-firm boards** (`top_only`,
  set by `main()` when `top_firms_only`): Simplify adds ~1000 boards and the
  company of an autodiscovered job is its board token anyway.
- **New fetchers (2026-12-06):** `google_careers` (server-rendered results,
  `aria-label="Learn more about <title>"`), `apple_jobs`
  (`__staticRouterHydrationData` JSON), `openquant` (`__NEXT_DATA__`, the only
  automated path to Citadel roles; only page 1 renders without JS). Also added:
  Bridgewater Greenhouse `bridgewater89`, Old Mission moved to Ashby
  `old-mission-capital`, Plaid moved to Ashby `plaid`, dead Greenhouse
  `oldmissioncapital` / `optiver` disabled.
- **SIG is built (2026-12-07):** `ats: "sig"` reads careers.sig.com's own
  JSON API, since `careers-sig.icims.com` serves an AWS WAF page.
- **Built 2026-12-07 (coverage pass, `recruiting/SOURCE-COVERAGE.md`):**
  `eightfold` (Millennium campus microsite, Netflix; Microsoft via `api: pcsx`,
  which 429s bursts, so it pages slowly and is often skipped), `avature` (Two
  Sigma), `deshaw` (D. E. Shaw's careers page embeds its jobs as JSON),
  `icims` (GTS; sends a Mac user agent because iCIMS 405s the default one),
  `pinpoint` (Wolverine), `oracle_hcm` (Uber). Still not feasible: Meta,
  Citadel site (Cloudflare), Tesla (Akamai), Cursor (Ashby API 404).
  **Probing etiquette:** a burst of a few thousand 404 token probes got this
  machine's IP WAF-blocked by Greenhouse (CloudFront 403) for about 20 min, and
  Workable throttles after a few dozen. Pace probes (a few per second) and stop
  on the first 403/429.
- **USAJOBS is configured but inert** until `USAJOBS_API_KEY` / `USAJOBS_EMAIL`
  secrets are set. Free key: <https://developer.usajobs.gov/apirequest/>
- **iCIMS fetcher** exists now; GD Mission Systems could move to it.
- **FAANG page-watchers are weak** (JS single-page apps; the static HTML doesn't
  change when a job posts). Set *native* job alerts at Google / Meta / Apple /
  Microsoft / Netflix as the real backup.
- LinkedIn / Indeed have **no public API** and scraping them gets IP-blocked from
  Actions runners. They mostly re-list ATS postings anyway, so polling the ATS
  directly is both earlier and cleaner. Don't go down this road.

## Robustness layer (2026-10-29) — how the system defends itself

- **Tests + CI.** `tests/test_core.py` (211 tests, pure functions, no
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
- **Gmail clip guard (`_fit_gmail`, 2026-12-26).** Gmail clips at ~102 KB. Over 98 KB it first compacts styling,
  then cuts notes → perks → eligibility on rows that are neither new nor closing within 10 days, and only then sheds
  `<!--sec:…-->` blocks (discovery → devpost-online → health → local → programs). Every item is always listed.
- **SMTP retry.** 3 attempts with backoff before the run fails.
- **Validation.** `validate_config()` (unknown ats, missing token/url,
  duplicate urls/tokens, bad whereabouts) and `validate_opportunities()`
  (ids, ISO dates, format). Hard-fail only on unknown ats / empty firms;
  everything else is printed. Both run in tests.
- **Calendar.** `opportunities.ics` is rewritten every digest and committed:
  every open opportunity (event + a `DEADLINE:` event) and every attendable
  MLH event. Subscribe in Google Calendar via the raw GitHub URL.

## Claude Code hooks (`.claude/hooks`, 2026-12-24, ported from FXE-Tennis)

Local only (they run in Claude Code on this laptop, not in Actions). Tests:
`python3 -m pytest -q tests/test_hooks.py` (temp state, generated PDFs).
A hook never blocks the person: every failure path exits 0, except these
deliberate refusals.

- `lessons.py capture` (UserPromptSubmit): spots a correction or standing
  rule in the prompt ("never", "HARD RULE", "did u forget", shouting...) and
  queues it inside `.git/watcher-lessons/` (never pushed). Close it in the
  same turn: `lessons.py memory <slug> "<line>" --text ...` (writes the
  auto-memory file and its MEMORY.md line), `personal`, `saved <path>` or
  `none "<why>"`.
- `gate.sh` -> `push_gate.py` (PreToolUse on Bash): refuses a `git push`
  while this session has an unsaved lesson, or while any hook fails to parse
  (`bash -n`, Python compile, the Python inside `.sh` heredocs and
  `python3 -c` blocks, settings.json). It only sees Claude's own Bash
  commands, so script pushes (the tracker sync hook, `sync_status.py
  --push`, `save_state.py`, CI) are never held: a lost status sync costs more
  than a lesson saved a minute later. A crashed gate refuses pushes only.
- `submit_gate.py shown "<firm + program>" --resume <pdf> [--europe]` runs
  `presubmit.py` first and refuses the shown mark (so no submit unlocks) if
  the PDF is not exactly one page or lacks required content. The required
  content, the Europe rules and the form reminders are personal, so they
  live in the gitignored `resumes/presubmit.json`, read at run time.
- `session_start.py` (SessionStart): prints the live status from the files
  (PREPARED / not submitted headers, deadlines in 14 days, APPLY-NOW's
  "Last updated", the submit gate's pending mark, unsaved lessons).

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
