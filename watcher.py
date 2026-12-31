#!/usr/bin/env python3
"""
Internship watcher
==================
Polls Greenhouse + Lever + Workday job boards for a configurable list of firms,
remembers every relevant posting it has already seen, and emails you the moment
a NEW relevant internship appears.

- First run  -> emails a "baseline" of everything currently open, then remembers it.
- Later runs -> email ONLY postings that weren't there last time.

Config lives in config.json. State lives in seen_jobs.json (created/updated by the
GitHub Action). Email goes over SMTP using credentials in environment variables.
"""

import json
import os
import re
import smtplib
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape

import requests

CONFIG_FILE = "config.json"
SEEN_FILE = "seen_jobs.json"
TIMEOUT = 15
# A browser-like User-Agent reduces the chance Workday's bot filter blocks us.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/json",
}
_HTML_HEADERS = dict(HEADERS, Accept="text/html,application/xhtml+xml,*/*;q=0.8")


# ----------------------------- small helpers ------------------------------- #
def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ----------------------------- board fetchers ------------------------------ #
# Each fetcher takes the firm dict from config and returns a list of normalized
# jobs: {id, title, location, url, content(lowercased)}.

def fetch_greenhouse(firm):
    token = firm["token"]
    # `content: false` for huge boards (SpaceX: 3,300 postings, 38 MB with JDs)
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs" + ("?content=true" if firm.get("content", True) else "")
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        out.append({
            "id": str(j.get("id")),
            "title": j.get("title", "") or "",
            "location": (j.get("location") or {}).get("name", "") or "",
            "url": j.get("absolute_url", "") or "",
            "content": (j.get("content", "") or "").lower(),
            "metadata": " | ".join(str(x.get("value")) for x in (j.get("metadata") or []) if x.get("value")),
            "department": " | ".join(d.get("name","") for d in (j.get("departments") or [])),
            "posted": (j.get("first_published") or "")[:10],   # seeds NEW_AT_TOP_FIRMS on a board's first poll
        })
    return out


def _ms_date(ms):
    """Epoch milliseconds (Lever createdAt) -> 'YYYY-MM-DD', '' if absent."""
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(int(ms) / 1000)) if ms else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def fetch_lever(firm):
    token = firm["token"]
    url = f"https://api.lever.co/v0/postings/{token}?mode=json"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json():
        cats = j.get("categories", {}) or {}
        out.append({
            "id": str(j.get("id", "")),
            "title": j.get("text", "") or "",
            "location": cats.get("location", "") or "",
            "url": j.get("hostedUrl", "") or "",
            "content": (j.get("descriptionPlain", "") or "").lower(),
            "posted": _ms_date(j.get("createdAt")),
        })
    return out


RETRY_WAITS = (3, 8, 20)   # seconds before tries 2, 3 and 4 after a 429
RETRY_DEADLINE = 75        # no wait may end later than this after a board's first request


def _polite(send, started):
    """Send one request; on a 429 wait (Retry-After when given) and try again.
    2026-12-27: Workday and Microsoft refuse GitHub's shared addresses most of
    the time, and one refusal threw the whole board away, so NVIDIA (13 pages)
    had loaded in 1 of 400 saves. Bounded per board, so a sweep stays short."""
    for wait in RETRY_WAITS + (None,):
        r = send()
        if getattr(r, "status_code", 200) != 429 or wait is None:
            break
        try:
            wait = max(wait, float(r.headers.get("Retry-After") or 0))
        except (TypeError, ValueError):
            pass   # an HTTP-date: use our own wait
        if time.time() - started + wait > RETRY_DEADLINE:
            break
        time.sleep(wait)
    r.raise_for_status()
    return r


def fetch_workday(firm):
    """
    Poll a Workday tenant's public CXS feed.
    Required config fields: host, tenant, site. Optional: locale (default en-US).
    Find these in DevTools: the careers page POSTs to
    https://{host}/wday/cxs/{tenant}/{site}/jobs
    where host = {tenant}.wd{N}.myworkdayjobs.com
    `applied_facets` ({"workerSubType": ["<id>"]}) filters server-side; with an
    empty search_text the results come newest first (a search_text sorts by
    relevance, so a page cap can miss a new posting: NVIDIA, audit 2026-12-10).
    """
    host = firm["host"]
    tenant = firm["tenant"]
    site = firm["site"]
    locale = firm.get("locale", "en-US")
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    # myworkdaysite.com tenants (Snap) serve postings under /recruiting/<tenant>/<site>
    base = firm.get("link_base") or f"https://{host}/{locale}/{site}"

    out, started = [], time.time()
    offset, limit = 0, 20
    total = None
    max_pages = int(firm.get("max_pages", 25))
    for _ in range(max_pages):
        r = _polite(lambda: requests.post(
            api,
            json={"appliedFacets": firm.get("applied_facets") or {}, "limit": limit, "offset": offset,
                  "searchText": firm.get("search_text", "")},
            headers=HEADERS,
            timeout=TIMEOUT,
        ), started)
        data = r.json()
        postings = data.get("jobPostings", []) or []
        if total is None:
            total = data.get("total", 0)
        for p in postings:
            path = p.get("externalPath", "") or ""
            link = f"{base}{path}" if path else base
            out.append({
                "id": path or (p.get("title", "") or ""),
                "title": p.get("title", "") or "",
                "location": p.get("locationsText", "") or "",
                "url": link,
                "content": "",  # listing has no description; year must be in title
            })
        offset += limit
        if not postings or (total is not None and offset >= total):
            break
    return out


def fetch_github_json(firm):
    """
    Poll a community internship-tracker repo that publishes a machine-readable
    listings.json (the Simplify / Pitt CSC / vanshb03 family format). One source
    can cover hundreds of companies.
    Config fields: url (raw listings.json). Optional: cycle_year (e.g. "2027",
    injected so repo-scoped listings pass the year filter even when the title has
    no year), seasons (e.g. ["Summer"] to drop Winter/Fall entries).
    """
    url = firm["url"]
    cycle_year = str(firm.get("cycle_year", ""))
    seasons = [s.lower() for s in firm.get("seasons", [])]
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json():
        if not isinstance(j, dict):
            continue
        if j.get("active") is False or j.get("is_visible") is False:
            continue
        title = (j.get("title") or "").strip()
        company = (j.get("company_name") or j.get("company") or "").strip()
        locs = j.get("locations") or j.get("location") or []
        location = ", ".join(str(x) for x in locs) if isinstance(locs, list) else str(locs)
        link = j.get("url") or j.get("application_link") or ""
        jid = str(j.get("id") or link or f"{company}|{title}")
        terms = j.get("terms") or []
        season_text = ((" ".join(terms) if isinstance(terms, list) else str(terms))
                       + " " + str(j.get("season") or "")).lower()
        if seasons and not any(s in season_text for s in seasons):
            _drop("tracker-season-filter", f"{company}: {title}")   # gotcha #2: never silent
            continue
        out.append({
            "id": jid,
            "title": title,
            "company": company,
            "location": location,
            "url": link,
            "content": "",
            "sponsorship": (j.get("sponsorship") or ""),
            "year_text": f"{title} {season_text} {cycle_year}",
            # Per-row term labels for the 2028 cycle gate. A repo-scoped
            # cycle_year fills in when the row's season names no year
            # (vanshb03 'Summer' in a Summer2027 repo = Summer 2027).
            "terms": season_text.strip() if _ANY_YEAR_RE.search(season_text)
                     else f"{season_text} {cycle_year}".strip(),
        })
    return out


def fetch_nuft(firm):
    """
    Meta-source: read the NUFT quant-internships README (markdown), extract every
    firm's Greenhouse/Lever/Workday board link, and poll each one. As NUFT adds
    apply links when firms open roles, this picks them up automatically.
    Note: firms whose only NUFT link is a plain marketing site (Jane Street, DE
    Shaw, SIG, etc.) can't be polled until a real board link appears for them.
    """
    r = requests.get(firm["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    text = r.text
    # split into firm sections by markdown headers
    sections, name, buf = [], None, []
    for ln in text.splitlines():
        h = re.match(r"^#{1,4}\s+(.*\S)\s*$", ln)
        if h:
            if name:
                sections.append((name, "\n".join(buf)))
            name = re.sub(r"[#*`]", "", h.group(1)).strip()
            buf = []
        else:
            buf.append(ln)
    if name:
        sections.append((name, "\n".join(buf)))

    skip = {"table of contents", "contributing", "license", "resources", "faq"}
    boards, seen = [], set()
    for sect_name, body in sections:
        if sect_name.lower() in skip:
            continue
        for u in re.findall(r"\((https?://[^)]+)\)", body):
            c = _classify_board_url(u)
            if not c:
                continue
            key = (c["ats"], c.get("token") or c.get("host"))
            if key in seen:
                continue
            seen.add(key)
            c["name"] = sect_name
            boards.append(c)

    out = []
    for b in boards:
        sub = FETCHERS.get(b["ats"])
        if not sub:
            continue
        try:
            jobs = sub(b)
        except Exception as e:  # noqa: BLE001 -- skip a bad board, keep going
            print(f"    NUFT/{b['name']} ({b['ats']}) skipped: {e}")
            continue
        for j in jobs:
            j["company"] = b["name"]
            out.append(j)
    print(f"    NUFT: discovered {len(boards)} pollable boards")
    return out


# Pagewatch state keys embed the page's content hash so a CHANGED page counts
# as new. A dedicated prefix + separator keeps this from colliding with real
# job URLs, which legitimately contain "#" fragments.
PW_PREFIX = "pw::"
PW_SEP = "::#"


def _pw_key(url, digest):
    return f"{PW_PREFIX}{url}{PW_SEP}{digest}"


def _pw_url(key):
    return key[len(PW_PREFIX):].rsplit(PW_SEP, 1)[0]


def fetch_rss(firm):
    """
    Generic RSS/Atom reader for DISCOVERY feeds (Google News queries, Reddit,
    HN...). Each item becomes a bypass-filters record keyed by its link. If
    `watch_keywords` is set, an item must mention one of them (title/summary),
    which keeps a news feed from flooding the digest with unrelated stories.
    """
    import hashlib
    import xml.etree.ElementTree as ET
    r = requests.get(firm["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = root.findall(".//item") or root.findall(".//a:entry", ns)
    kws = [k.lower() for k in firm.get("watch_keywords", [])]
    out = []
    for it in items:
        def _t(tag):
            e = it.find(tag) if not tag.startswith("a:") else it.find(tag, ns)
            return (e.text or "").strip() if e is not None and e.text else ""
        title = _t("title") or _t("a:title")
        link = _t("link")
        if not link:
            le = it.find("a:link", ns)
            link = (le.get("href") if le is not None else "") or ""
        summary = re.sub(r"<[^>]+>", " ", _t("description") or _t("a:summary") or _t("a:content"))
        hay = f"{title} {summary}".lower()
        if kws and not any(k in hay for k in kws):
            continue
        if not (title and link):
            continue
        out.append({
            "id": hashlib.sha256(link.encode("utf-8")).hexdigest()[:16],
            "title": title[:200],
            "location": "",
            "url": link,
            "content": summary[:600],
            "company": firm.get("name", "RSS"),
            "bypass_filters": True,
            "rss": True,
        })
    return out[:60]


# Hackathon location/season helpers --------------------------------------------
_DP_MONTH = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_HS_RE = re.compile(r"high.?school|highschool|\bhs\b|k-?12|middle school|grades? \d", re.I)
_NON_TARGET_LOC_RE = re.compile(
    r"india|jaipur|bhopal|coimbatore|chennai|bangalore|hyderabad|mumbai|delhi|pune|"
    r"singapore|malaysia|indonesia|philippines|vietnam|pakistan|bangladesh|nigeria|"
    r"kenya|dubai|saudi|egypt|turkey|china|japan|korea|taiwan|australia|new zealand|"
    r"brazil|mexico|argentina|chile|colombia|zimbabwe|harare|south africa|ghana|accra|lagos|nairobi|uganda|"
    r"rwanda|tanzania|zambia|morocco|tunisia|qatar|doha|kuwait|bahrain|oman|sri lanka|nepal|kathmandu", re.I)


# Where the user physically is, by date (filters.whereabouts). An IN-PERSON event
# is shown only if it's in the region the user is in on its start date; online always.
EU_LOC_RE = re.compile(
    r"\b(spain|españa|madrid|barcelona|valencia|sevilla|seville|bilbao|lleida|zaragoza|"
    r"m[aá]laga|granada|salamanca|portugal|lisbon|lisboa|porto|france|paris|lyon|"
    r"germany|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|switzerland|zurich|"
    r"zürich|geneva|lausanne|st\.? gallen|austria|vienna|wien|italy|milan|milano|rome|"
    r"roma|turin|torino|netherlands|amsterdam|rotterdam|delft|eindhoven|belgium|brussels|"
    r"leuven|ireland|dublin|uk|united kingdom|england|london|cambridge, uk|oxford|"
    r"manchester|edinburgh|scotland|sweden|stockholm|gothenburg|lund|denmark|copenhagen|"
    r"norway|oslo|finland|helsinki|turku|espoo|poland|warsaw|krak[oó]w|czech|prague|"
    r"hungary|budapest|greece|athens|romania|bucharest|estonia|tallinn|latvia|riga|"
    r"lithuania|vilnius|luxembourg|europe|emea)\b", re.I)
SPAIN_RE = re.compile(r"\b(spain|españa|madrid|barcelona|valencia|sevilla|seville|bilbao|lleida|zaragoza|m[aá]laga|granada|salamanca)\b", re.I)
_US_HINT_RE = re.compile(
    r"\b(usa|u\.s\.|united states|new york|nyc|manhattan|brooklyn|boston|cambridge, ma|"
    r"atlanta|georgia tech|chicago|austin|dallas|houston|seattle|san francisco|bay area|"
    r"palo alto|berkeley|los angeles|san diego|miami|philadelphia|pittsburgh|princeton|"
    r"ithaca|new haven|ann arbor|urbana|champaign|madison|minneapolis|denver|boulder|"
    r"phoenix|tempe|salt lake|portland|washington,? d\.?c\.?|arlington|baltimore|"
    r"durham|chapel hill|raleigh|charlotte|nashville|columbus|troy, n|richardson|"
    r"canada|toronto|waterloo|vancouver|montreal|ottawa|calgary|hamilton, on|mississauga|"
    r"[A-Z][a-z]+,\s?(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|ON|BC|QC|AB))\b")


def _loc_region(loc, mlh_region=None, online=False):
    """'online' | 'europe' | 'us' (US+Canada) | 'other'."""
    if online:
        return "online"
    if mlh_region:
        return {"AMER": "us", "EMEA": "europe"}.get(mlh_region, "other")
    s = loc or ""
    if not s.strip() or s.strip().lower().startswith("online"):
        return "online"
    if _NON_TARGET_LOC_RE.search(s):
        return "other"
    if EU_LOC_RE.search(s):
        return "europe"
    if _US_HINT_RE.search(s):
        return "us"
    return "us"   # unlabelled English-looking venue names ("Heafey Hall") are overwhelmingly US


def _alex_region(filters, day):
    """Region Alex is in on `day` (datetime.date) per filters.whereabouts."""
    import datetime as _dt
    for w in filters.get("whereabouts", []):
        try:
            a, b = _dt.date.fromisoformat(w["from"]), _dt.date.fromisoformat(w["to"])
        except (KeyError, ValueError):
            continue
        if a <= day <= b:
            return w.get("region", "us"), w.get("label", "")
    return filters.get("default_region", "us"), "Atlanta"


def _event_visible(filters, region, start_iso):
    """True if an event in `region` starting on `start_iso` (YYYY-MM-DD) is
    somewhere Alex will physically be. Online always; 'other' never;
    unknown date -> assume now."""
    import datetime as _dt
    if region == "online":
        return True, ""
    if region == "other":
        return False, "outside US/Europe"
    try:
        day = _dt.date.fromisoformat((start_iso or "")[:10])
    except ValueError:
        day = _dt.date.today()
    where, label = _alex_region(filters, day)
    return (region == where), (f"you'll be in {label}" if region != where else "")


def _dp_prize(h):
    """(currency, int amount) from Devpost's prize_amount html."""
    raw = h.get("prize_amount") or ""
    m = re.search(r"data-currency-value>([\d,]+)", raw)
    cur = raw.strip()[:1] if raw.strip() else ""
    return cur, (int(m.group(1).replace(",", "")) if m else 0)


def _dp_start_iso(h):
    d = h.get("dates") or h.get("submission_period_dates") or ""
    m = re.match(r"\s*([A-Za-z]{3})\s+(\d{1,2})", d); y = re.search(r"(20\d\d)", d)
    if not (m and y):
        return ""
    return f"{y.group(1)}-{_DP_MONTH.get(m.group(1).lower(), 1):02d}-{int(m.group(2)):02d}"


def _dp_start_month(h):
    m = re.match(r"\s*([A-Za-z]{3})", h.get("submission_period_dates") or "")
    return _DP_MONTH.get(m.group(1).lower()) if m else None


def fetch_devpost(firm):
    """Devpost's public hackathon JSON (open + upcoming). Returns bypass-filter
    records with location / prize / dates pre-extracted. Filtering (prize floor,
    in-person vs online, no high-school, no India-only) happens in the digest so
    the floor is tunable from config: filters.devpost_min_prize_online /
    filters.devpost_min_prize_inperson."""
    out = []
    for page in range(1, 8):
        r = requests.get(
            "https://devpost.com/api/hackathons",
            params={"status[]": ["open", "upcoming"], "order_by": "deadline",
                    "per_page": 40, "page": page},
            headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        hs = r.json().get("hackathons", [])
        for h in hs:
            cur, amt = _dp_prize(h)
            loc = (h.get("displayed_location") or {}).get("location", "") or ""
            out.append({
                "id": str(h.get("id")),
                "title": h.get("title", "") or "",
                "location": loc,
                "url": h.get("url", "") or "",
                "content": "",
                "company": h.get("organization_name", "") or "Devpost",
                "bypass_filters": True,
                "devpost": True,
                "prize_cur": cur, "prize": amt,
                "dates": h.get("submission_period_dates", "") or "",
                "start_month": _dp_start_month(h),
                "online": loc.strip().lower().startswith("online") or not loc.strip(),
                "invite_only": bool(h.get("invite_only")),
                "themes": ", ".join(t.get("name", "") for t in (h.get("themes") or [])[:4]),
            })
        if len(hs) < 40:
            break
    return out


MLH_BASE = "https://www.mlh.com/seasons/2027/events"
# mlh.io now 301s to www.mlh.com, which caps the embedded upcomingEvents list at
# 24 per query (2026-11-05: 24 of ~63). Each region/search query returns a
# different 24, so we union a fixed spread of queries. Keep the token list
# broad: single vowels + common name fragments recover ~90% of the season.
MLH_QUERIES = ["?region=AMER", "?region=EMEA", "?region=APAC"] + [
    f"?search={t}" for t in ("a", "e", "i", "o", "u", "y", "hack", "hacks", "thon", "2026", "2027", "uni",
                             "state", "tech", "ai", "data", "ca", "ny", "tx", "on", "uk", "fest", "code", "x")]


def _mlh_page(query):
    url = MLH_BASE + query
    r = None
    for attempt in (1, 2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=40); r.raise_for_status(); break
        except requests.RequestException:
            if attempt == 2:
                raise
    m = re.search(r'<script[^>]*data-page="app"[^>]*type="application/json"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError("MLH: embedded data-page JSON not found (page layout changed?)")
    return json.loads(m.group(1)).get("props", {}).get("upcomingEvents", [])


def fetch_mlh(firm=None):
    """Major League Hacking season schedule, unioned across many queries (see
    MLH_QUERIES) because the site caps each response at 24 events. Returns
    normalized records (id, name, dates, city, region, format, site)."""
    seen, errors = {}, 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for res in pool.map(lambda q: (q, _safe(_mlh_page, q)), MLH_QUERIES):
            q, evs = res
            if evs is None:
                errors += 1; continue
            for e in evs:
                seen.setdefault(e.get("id") or e.get("slug"), e)
    if not seen:
        raise RuntimeError(f"MLH: all {len(MLH_QUERIES)} queries failed")
    if errors:
        print(f"  ! mlh: {errors}/{len(MLH_QUERIES)} queries failed; union has {len(seen)} events")
    out = []
    for e in seen.values():
        starts = (e.get("startsAt") or "")[:10]
        out.append({
            "id": str(e.get("id") or e.get("slug")),
            "title": e.get("name", "") or "",
            "location": e.get("location", "") or "",
            "url": e.get("websiteUrl") or ("https://www.mlh.com" + (e.get("url") or "")),
            "mlh_url": "https://www.mlh.com" + (e.get("url") or ""),
            "content": "",
            "company": "MLH",
            "bypass_filters": True,
            "mlh": True,
            "dates": e.get("dateRange", "") or "",
            "starts": starts,
            "start_month": int(starts[5:7]) if len(starts) >= 7 else None,
            "region": e.get("region", "") or "",
            "fmt": (e.get("formatType") or "").lower(),   # physical / digital / hybrid
            "online": (e.get("formatType") or "").lower() == "digital",
        })
    return out


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        print(f"  x {fn.__name__}{a}: {str(e)[:80]}")
        return None


def digest_mlh(filters):
    """MLH events the user can actually get to: AMER + EMEA, physical/hybrid/digital.
    In-person events outside the filters.whereabouts region are hidden; online kept."""
    try:
        evs = fetch_mlh()
    except Exception as e:  # noqa: BLE001
        print(f"  x mlh skipped: {e}")
        FEED_ERRORS.append(("MLH", str(e)[:140]))
        return []
    keep = []
    for e in evs:
        if e["region"] not in ("AMER", "EMEA"):
            continue
        if _NON_TARGET_LOC_RE.search(e["location"]) or _HS_RE.search(e["title"]):
            continue
        reg = _loc_region(e["location"], mlh_region=e["region"], online=e["online"])
        e["spain"] = bool(SPAIN_RE.search(e["location"]))
        ok, why = _event_visible(filters, reg, e["starts"])
        if not ok:
            e["hidden_spring"] = True; e["hide_why"] = why
        keep.append(e)
    keep.sort(key=lambda e: (e["online"], e["starts"]))
    print(f"MLH: {len(evs)} upcoming -> {len(keep)} in AMER/EMEA ({sum(1 for e in keep if not e['online'])} in-person).")
    return keep


# ---------------- local events: GT Engage + Luma (Atlanta / Madrid / NYC) ----------------
# A local event must hit a DOMAIN word; generic words (meetup/talk/panel) alone
# let in fiber-arts meetups and club onboardings.
DOMAIN_RE = re.compile(
    r"\b(ai|a\.i\.|ml|machine learning|deep learning|llm|agents?|genai|hackathon|hack day|hack night|datathon|"
    r"quant|trading|trader|capital markets|markets?|finance|fintech|investing|investment|"
    r"startup|founder|venture|vc\b|pitch|demo day|entrepreneur|create-x|atdc|invent|"
    r"math|mathematic|putnam|statistic|probability|algorithm|competitive programming|coding|software|computing|cs\b|"
    r"career fair|info session|information session|tech talk|recruit|hiring|company visit|"
    r"google|nvidia|openai|anthropic|microsoft|amazon|meta\b|apple|citadel|jane street|two sigma|optiver|imc\b|sig\b|jump trading|hrt\b|de shaw|point72|"
    r"climb|bouldering|gymnastics|hike|hiking|kayak|ski|backpack|orgt|symphony|orchestra|museum|festival|comedy)\b", re.I)
INTEREST_RE = re.compile(
    r"\b(ai|a\.i\.|ml|machine learning|llm|agent|hack|hackathon|datathon|quant|trading|trader|markets?|finance|fintech|"
    r"startup|founder|venture|vc|pitch|demo day|entrepreneur|create-x|atdc|invent|"
    r"math|mathematic|putnam|statistic|probability|algorithm|coding|programming|software|engineer|cs\b|computing|"
    r"research|seminar|colloquium|lecture|talk|panel|fireside|workshop|career fair|info session|tech talk|recruit|"
    r"networking|mixer|summit|conference|symposium|meetup|google|nvidia|openai|anthropic|microsoft|amazon|meta|"
    r"citadel|jane street|two sigma|optiver|imc|sig\b|jump|hrt|de shaw|point72|"
    r"climb|bouldering|gymnastics|hike|hiking|kayak|ski|trip|outdoor|orgt|concert|symphony|museum|festival|comedy|film)\b", re.I)
NOISE_RE = re.compile(
    r"\b(bible|church|worship|prayer|fellowship dinner|sorority|fraternity|rush|greek|yoga|zumba|meditation|"
    r"sustainability pledge|voter|senate meeting|gbm\b|general body|tabling|bake sale|fundrais|donation drive|"
    r"intramural|pickup|study hall|office hours|exam review|tutoring)\b", re.I)


def fetch_engage(firm=None):
    """Georgia Tech Engage (CampusLabs) public event search -- every registered
    student org's upcoming events, ~600 at a time. Returns normalized records."""
    import datetime as _dt
    since = _dt.datetime.utcnow().strftime("%Y-%m-%dT00:00:00")
    url = ("https://gatech.campuslabs.com/engage/api/discovery/event/search"
           f"?endsAfter={since}&orderByField=endsOn&orderByDirection=ascending&status=Approved&take=400&query=")
    r = requests.get(url, headers={**HEADERS, "Accept": "application/json"}, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for e in r.json().get("value", []):
        desc = re.sub(r"<[^>]+>", " ", e.get("description") or "")[:300]
        out.append({
            "id": f"engage-{e.get('id')}", "title": e.get("name", "") or "", "company": e.get("organizationName", "") or "GT",
            "location": e.get("location", "") or "Georgia Tech", "url": f"https://gatech.campuslabs.com/engage/event/{e.get('id')}",
            "content": desc, "starts": (e.get("startsOn") or "")[:10], "starts_full": e.get("startsOn") or "",
            "cats": ", ".join(json.loads(e.get("categoryNames") or "[]") if isinstance(e.get("categoryNames"), str) else (e.get("categoryNames") or [])),
            "perks": ", ".join(json.loads(e.get("benefitNames") or "[]") if isinstance(e.get("benefitNames"), str) else (e.get("benefitNames") or [])),
            "source": "GT Engage", "region": "us", "city": "Atlanta, Georgia Tech", "bypass_filters": True,
        })
    return out


def fetch_luma(firm):
    """lu.ma city/calendar page: events are embedded as JSON in __NEXT_DATA__."""
    r = requests.get(firm["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError("luma: __NEXT_DATA__ not found")
    d = json.loads(m.group(1))
    evs = None
    def walk(o):
        nonlocal evs
        if evs is not None:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "events" and isinstance(v, list) and v and isinstance(v[0], dict) and "event" in v[0]:
                    evs = v; return
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    walk(d)
    out = []
    for it in evs or []:
        e = it.get("event", {})
        geo = e.get("geo_address_info") or {}
        city = geo.get("city") if isinstance(geo, dict) else ""
        out.append({
            "id": f"luma-{e.get('api_id') or it.get('api_id')}", "title": e.get("name", "") or "",
            "company": ", ".join((h or {}).get("name") or "" for h in (it.get("hosts") or [])[:2]).strip(", ") or "lu.ma",
            "location": ((f"{city}, " if city else "") + ((geo.get("full_address") or geo.get("address") or "")[:60])) if isinstance(geo, dict) else "",
            "url": "https://lu.ma/" + (e.get("url") or ""), "content": "",
            "starts": (e.get("start_at") or "")[:10], "starts_full": e.get("start_at") or "",
            "online": (e.get("location_type") == "online"), "source": firm.get("name", "Luma").replace("Luma: ", ""),
            "region": firm.get("region", "us"), "city": firm.get("city", ""), "bypass_filters": True,
        })
    return out


def digest_local_events(config, filters):
    """Things to actually GO to, filtered to the user's interests and to where the
    user is on the event date. GT Engage always; each Luma calendar in config polled."""
    import datetime as _dt
    today = _dt.date.today()
    evs = []
    try:
        evs += fetch_engage()
    except Exception as e:  # noqa: BLE001
        print(f"  x engage skipped: {e}"); FEED_ERRORS.append(("GT Engage", str(e)[:140]))
    for f in config.get("firms", []):
        if f.get("ats") == "luma" and f.get("enabled", True):
            try:
                evs += fetch_luma(f)
            except Exception as e:  # noqa: BLE001
                print(f"  x {f.get('name')} skipped: {e}"); FEED_ERRORS.append((f.get("name", "Luma"), str(e)[:140]))
    keep = []
    for e in evs:
        title_hay = f"{e['title']} {e.get('company','')}"
        hay = f"{title_hay} {e.get('content','')} {e.get('cats','')}"
        if NOISE_RE.search(hay):
            continue
        hits = len(set(m.lower() for m in DOMAIN_RE.findall(hay)))
        if not hits:
            continue
        d = _days_to(e.get("starts"), today)
        if d is None or d < 0 or d > 45:
            continue
        if not e.get("online"):
            # Must be in the CITY the user is in on that date, not just the same continent.
            day = today + _dt.timedelta(days=d)
            if not _is_local(filters, f"{e.get('city','')} {e.get('location','')}", day):
                continue
        e["days"] = d
        e["rel"] = hits + (2 if DOMAIN_RE.search(title_hay) else 0) + (1 if e.get("perks") else 0)
        keep.append(e)
    keep.sort(key=lambda e: (e["days"], -e["rel"], e["title"]))
    keep = keep[:60]
    print(f"Local events: {len(evs)} fetched -> {len(keep)} interesting, attendable, next 45 days.")
    return keep


def _ev_li(e):
    tag = " <b style='color:#b45309'>NEW</b>" if e.get("is_new") else ""
    when = e.get("starts_full", "")[:16].replace("T", " ") + "Z" if e.get("starts_full") else e.get("starts", "")
    perks = f" &middot; {escape(e['perks'])}" if e.get("perks") else ""
    org = f" &middot; {escape(e['company'])}" if e.get("company") else ""
    return (f"<li style='margin:3px 0'><a href='{escape(e['url'])}'>{escape(e['title'])}</a>{tag} "
            f"<span style='font-size:12px;color:#444'>&mdash; {escape(when)} &middot; &#128205; {escape(e.get('location') or ('online' if e.get('online') else ''))}"
            f"{org}{perks} <span style='color:#999'>[{escape(e.get('source',''))}]</span></span></li>")


def digest_hackathons(filters):
    """Devpost hackathons worth the time, per the user (2026-10-29): 'hella money,
    amazing for resume, fun + travel'. Keep USD/EUR/GBP; drop high-school and
    non-target regions; in-person needs a modest prize floor (travel is the
    point), online needs a real one. In-person events outside the
    filters.whereabouts region are hidden."""
    try:
        hs = fetch_devpost({"name": "Devpost"})
    except Exception as e:  # noqa: BLE001
        print(f"  x devpost skipped: {e}")
        FEED_ERRORS.append(("Devpost", str(e)[:140]))
        return []
    min_on = int(filters.get("devpost_min_prize_online", 10000))
    min_ip = int(filters.get("devpost_min_prize_inperson", 1000))
    keep = []
    for h in hs:
        if h["invite_only"] or _HS_RE.search(h["title"]) or _HS_RE.search(h["location"]):
            continue
        if h["prize_cur"] not in ("$", "€", "£"):
            continue
        if _NON_TARGET_LOC_RE.search(h["location"]):
            continue
        if h["online"]:
            if h["prize"] < min_on:
                continue
        else:
            if h["prize"] < min_ip:
                continue
        region = _loc_region(h["location"], online=h["online"])
        if region == "other":
            continue
        h["region"] = region; h["spain"] = bool(SPAIN_RE.search(h["location"]))
        ok, why = _event_visible(filters, region, _dp_start_iso(h))
        if not ok:
            h["hidden_spring"] = True; h["hide_why"] = why
        keep.append(h)
    keep.sort(key=lambda h: (h["online"], -h["prize"]))
    print(f"Devpost: {len(hs)} open/upcoming -> {len(keep)} worth listing "
          f"({sum(1 for h in keep if not h['online'])} in-person).")
    return keep


def fetch_pagewatch(firm):
    """
    Change-detector for feed-less pages (REUs, NASA OSTEM, lab portals). Fetches
    the page, reduces it to text, and alerts when it changes. With watch_keywords
    (e.g. ["2027","apply"]), it alerts specifically when those words appear/change
    on the page -- i.e. "tell me when applications open." Always bypasses the
    intern/domain/year filters.
    """
    import hashlib
    r = requests.get(firm["url"], headers=HEADERS, timeout=TIMEOUT)
    if getattr(r, "status_code", 200) in (404, 406):
        # HEADERS asks for JSON; some HTML sites answer that with 404/406
        # (audit 2026-12-10: YC events, Startup School, GJ Open, AI Tinkerers
        # had failed every run). Retry as a browser. Only on those codes, so
        # pages that already work keep their exact fingerprint.
        r = requests.get(firm["url"], headers=_HTML_HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", r.text)
    text = re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html)).strip().lower()
    kws = [k.lower() for k in firm.get("watch_keywords", [])]
    if kws and firm.get("watch_counts"):
        # Count mode, for list pages that already contain every keyword (the
        # presence set would never change): a new entry or a status flip moves
        # a count, while a bare "Updated <date>" edit does not.
        signal = ",".join(f"{k}:{text.count(k)}" for k in sorted(kws))
    else:
        signal = ",".join(sorted(k for k in kws if k in text)) if kws else text
    digest = hashlib.sha256(signal.encode("utf-8")).hexdigest()[:16]
    return [{
        "id": digest,
        "title": f"Page changed - check {firm.get('name', 'page')} (may mean applications opened)",
        "location": "",
        "url": firm["url"],
        "content": "",
        "bypass_filters": True,
        "pagewatch": True,   # keyed by url+digest so a CHANGED page re-alerts
    }]


def fetch_ashby(firm):
    """
    Ashby's public job-board API. Used by many AI labs / top startups (OpenAI etc).
    Token = the slug in jobs.ashbyhq.com/{token}
    """
    token = firm["token"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=false"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        out.append({
            "id": str(j.get("id", "")),
            "title": j.get("title", "") or "",
            "location": j.get("location", "") or "",
            "url": j.get("jobUrl") or j.get("applyUrl") or "",
            "content": (j.get("descriptionPlain", "") or "").lower(),
            "posted": (j.get("publishedAt") or "")[:10],
        })
    return out


def _amazon_text(j):
    return " ".join(j.get(k) or "" for k in ("description", "basic_qualifications",
                                             "preferred_qualifications")).lower()


def fetch_amazon(firm):
    """
    Amazon publishes no official jobs API; this calls the same undocumented
    endpoint amazon.jobs itself uses. Best-effort: if Amazon changes or blocks it,
    this source is simply skipped and logged (never crashes the run).
    Covers AWS, Amazon Robotics, Leo, etc. -- all under one board.
    """
    base = "https://www.amazon.jobs/en/search.json"
    query = firm.get("query", "intern")
    out, offset, limit = [], 0, 100
    for _ in range(8):  # page cap
        r = requests.get(base, params={
            "base_query": query, "offset": offset,
            "result_limit": limit, "sort": "recent",
        }, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        jobs = data.get("jobs", []) or []
        for j in jobs:
            path = j.get("job_path", "") or ""
            out.append({
                "id": str(j.get("id_icims") or j.get("id") or path),
                "title": j.get("title", "") or "",
                "location": (j.get("normalized_location") or j.get("location") or ""),
                "url": f"https://www.amazon.jobs{path}" if path else base,
                # the grad window lives in basic_qualifications ("Graduation
                # Year: Winter 2027 or Spring/Summer 2028"), not the description
                "content": _amazon_text(j),
            })
        total = data.get("hits", 0) or 0
        offset += limit
        if not jobs or offset >= total:
            break
        time.sleep(0.3)
    return out


_MD_COMPANY_HEADS = {"company", "organization", "organisation", "firm", "employer", "org"}
_MD_TITLE_HEADS = {"role", "position", "title", "job", "job title", "opportunity"}
_MD_LOC_HEADS = {"location", "locations"}
_MD_TERM_HEADS = {"season", "term", "terms", "season / term", "season/term", "cycle"}
_MD_INTERN_RE = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b", re.I)


def fetch_github_md(firm):
    """
    Parse a tracker repo whose data lives in markdown TABLES (not listings.json).
    Columns come from each table's header row (Company / Organization / Firm,
    Role / Position, Location, Season / Term); without a recognizable header
    they default to company, title, location. Handles both common row shapes:
      | Company | Role | Location | [apply](url) | Added |          (sndsh404)
      | <a href=co><b>Co</b></a> | Position | Loc | $/hr | <a href=url><img></a> | Age |  (speedyapply)
    Config: url (raw README). Optional:
      cycle_year  one-cycle repo: fills the year into term labels (a "Fall Co-op"
                  row becomes Fall <cycle_year>)
      start_at / stop_at  regexes on lines: only parse between them (skip a
                  "Graduate roles" or "Closed Postings" part of the file)
      skip_rows   regex: rows to ignore (e.g. a CLOSED status cell)
      mark_intern every row is an internship (the file's internship section),
                  so titles without the word get " Internship" appended
      heading_terms  a "## Summer 2028 internships" heading labels the rows under it
    """
    r = requests.get(firm["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    cycle_year = str(firm.get("cycle_year", ""))
    start_re = re.compile(firm["start_at"], re.I | re.M) if firm.get("start_at") else None
    stop_re = re.compile(firm["stop_at"], re.I) if firm.get("stop_at") else None
    skip_re = re.compile(firm["skip_rows"], re.I) if firm.get("skip_rows") else None
    text = r.text
    if start_re:
        m = start_re.search(text)
        text = text[m.start():] if m else ""

    def clean(cell):
        cell = re.sub(r"<[^>]+>", " ", cell)                 # strip html tags
        cell = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", cell)  # md links -> text
        cell = re.sub(r"[*`|]", " ", cell)
        return re.sub(r"\s+", " ", cell).strip()

    def season_terms(s, term_cell=False):
        """A Season / Term cell is kept as written ('Fall 2027', 'Co-op') unless
        it lacks a year the repo's cycle_year can fill. From a title, only a
        season is taken, and only with a cycle_year: 'Fall Co-op' -> 'fall 2027'."""
        s = (s or "").lower().strip()
        if term_cell and (_ANY_YEAR_RE.search(s) or not cycle_year):
            return s
        seas = _TITLE_SEASON_RE.findall(s) if cycle_year else []
        return f"{seas[0].lower().replace('autumn', 'fall')} {cycle_year}" if seas else ""

    default_col = {"company": 0, "title": 1, "location": 2, "term": None}
    col = dict(default_col)
    out, last_company = [], ""
    lines = text.splitlines()
    sep_re = re.compile(r"^\|[\s\-:|]+\|$")
    heading_term, seen_links = "", set()
    for n, line in enumerate(lines):
        line = line.strip()
        if stop_re and stop_re.search(line):
            break
        if line.startswith("#") and firm.get("heading_terms"):
            hp = _TERM_PAIR_RE.findall(line)
            heading_term = " ".join(f"{a.lower()} {b}" for a, b in hp)
            continue
        if not line.startswith("|") or line.count("|") < 4:
            continue
        if sep_re.match(line):                                # separator row
            continue
        cells = [c for c in line.strip("|").split("|")]
        if len(cells) < 3:
            continue
        if n + 1 < len(lines) and sep_re.match(lines[n + 1].strip()) and "http" not in line:
            # a table's header row: map its columns by name, or fall back to
            # company / title / location so one table's layout never leaks into the next
            heads = [clean(c).lower() for c in cells]
            col = dict(default_col)
            if any(h in _MD_TITLE_HEADS for h in heads) and any(h in _MD_COMPANY_HEADS for h in heads):
                pick = lambda names, d: next((i for i, h in enumerate(heads) if h in names), d)   # noqa: E731
                col = {"company": pick(_MD_COMPANY_HEADS, 0), "title": pick(_MD_TITLE_HEADS, 1),
                       "location": pick(_MD_LOC_HEADS, None), "term": pick(_MD_TERM_HEADS, None)}
            continue
        if skip_re and skip_re.search(line):
            continue

        def cell(name):
            i = col[name]
            return clean(cells[i]) if i is not None and i < len(cells) else ""
        company, title, location = cell("company"), cell("title"), cell("location")
        if not title:
            continue
        if company in ("↳", "->", "") and last_company:       # "same as above" marker
            company = last_company
        last_company = company or last_company
        if firm.get("mark_intern") and not _MD_INTERN_RE.search(title):
            title = f"{title} Internship"

        # apply link = a URL from any cell but the company's (often its homepage)
        urls = []
        for i, c in enumerate(cells):
            if i != col["company"]:
                urls += re.findall(r"https?://[^\s\"')<>]+", c)
        if not urls:
            continue
        link = urls[0].rstrip(").,")
        if link.lower() in seen_links:
            continue        # a role repeated in a later section ("Open to sophomores") keeps its first, labeled row
        seen_links.add(link.lower())
        # A one-cycle repo's "Fall Co-op" row is Fall <cycle_year>, its "Spring
        # Intern" row Spring <cycle_year>: give the gate the season, not just a
        # bare year (an off-season repo mixes Spring, Winter and Fall). A
        # Season / Term column wins over the title.
        terms = (season_terms(cell("term"), term_cell=True) if col["term"] is not None else "") \
            or (season_terms(title) if not _ANY_YEAR_RE.search(title) else "") or heading_term or cycle_year

        out.append({
            "id": link,
            "title": title,
            "company": company,
            "location": location,
            "url": link,
            "content": "",
            "year_text": f"{title} {cycle_year}",
            "terms": terms,
        })
    return out


def fetch_smartrecruiters(firm):
    """Paged (100 per page, `max_pages`, default 5): LinkedIn's board has
    hundreds of postings and page 1 alone missed most of its interns."""
    token = firm["token"]
    q = f"&q={requests.utils.quote(firm['search_text'])}" if firm.get("search_text") else ""
    rows = []
    for page in range(int(firm.get("max_pages", 5))):
        url = f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100&offset={page * 100}{q}"
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        rows += d.get("content", []) or []
        if not d.get("content") or len(rows) >= int(d.get("totalFound") or 0):
            break
    out = []
    for j in rows:
        loc = j.get("location", {}) or {}
        out.append({
            "id": str(j.get("id", "")),
            "title": j.get("name", "") or "",
            "location": ", ".join(x for x in [loc.get("city"), loc.get("region"),
                                              loc.get("country")] if x),
            "url": f"https://jobs.smartrecruiters.com/{token}/{j.get('id','')}",
            "content": "",
        })
    return out


def fetch_workable(firm):
    token = firm["token"]
    url = f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        out.append({
            "id": str(j.get("shortcode") or j.get("id") or ""),
            "title": j.get("title", "") or "",
            "location": ", ".join(x for x in [j.get("city"), j.get("state"),
                                              j.get("country")] if x),
            "url": j.get("url") or j.get("application_url") or "",
            "content": (j.get("description", "") or "").lower(),
        })
    return out


def _classify_board_url(u):
    """Turn any apply URL into a pollable board spec, or None."""
    if "jobs.lever.co/" in u:
        m = re.search(r"lever\.co/([A-Za-z0-9\-_.]+)", u)
        return {"ats": "lever", "token": m.group(1)} if m else None
    if "greenhouse.io" in u:
        m = (re.search(r"[?&]for=([A-Za-z0-9\-_.]+)", u)
             or re.search(r"greenhouse\.io/([A-Za-z0-9\-_.]+)", u))
        if m and m.group(1) not in ("embed", "job_board", "v1", "boards"):
            return {"ats": "greenhouse", "token": m.group(1)}
        return None
    if "jobs.ashbyhq.com/" in u:
        m = re.search(r"jobs\.ashbyhq\.com/([A-Za-z0-9\-_.]+)", u)
        return {"ats": "ashby", "token": m.group(1)} if m else None
    if "myworkdayjobs.com" in u:
        m = re.search(r"https?://([^/]*myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)", u)
        if m:
            host = m.group(1)
            site = m.group(2)
            if site.lower() in ("job", "jobs"):
                return None
            return {"ats": "workday", "host": host, "tenant": host.split(".")[0],
                    "site": site, "locale": "en-US", "search_text": "intern"}
        return None
    if "smartrecruiters.com/" in u and "/api" not in u:
        m = re.search(r"smartrecruiters\.com/([A-Za-z0-9\-_.]+)", u)
        if m and m.group(1) not in ("api",):
            return {"ats": "smartrecruiters", "token": m.group(1)}
        return None
    if "apply.workable.com/" in u:
        m = re.search(r"apply\.workable\.com/([A-Za-z0-9\-_.]+)", u)
        if m and m.group(1) not in ("api", "j"):
            return {"ats": "workable", "token": m.group(1)}
    return None


def fetch_autodiscover(firm):
    """
    THE self-expanding source. Reads the tracker repos, harvests every apply URL,
    works out which ATS board each one belongs to, then polls that company's FULL
    board directly. Two big wins over reading the trackers alone:
      1. you see ALL of a company's intern roles, not just the one row a tracker listed
      2. you see them the hour they post, instead of waiting for a maintainer
    It grows by itself: any company a tracker ever adds gets polled from then on.
    """
    boards, out = {}, []
    for src in firm.get("sources", []):
        try:
            r = requests.get(src, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            text = r.text
        except Exception as e:  # noqa: BLE001
            print(f"    autodiscover: source failed ({e}) {src[:60]}")
            continue
        for u in re.findall(r"https?://[^\s\"'<>)\]\\]+", text):
            c = _classify_board_url(u)
            if not c:
                continue
            key = (c["ats"], c.get("token") or c.get("host"))
            if key not in boards:
                c["name"] = (c.get("token") or c.get("tenant") or "board")
                boards[key] = c

    print(f"    autodiscover: {len(boards)} boards found across trackers")
    if firm.get("top_only"):
        # Narrowed mode: downstream keeps only top-firm companies, and an
        # autodiscovered job's company IS its board token, so polling other
        # boards only burns the time budget (Simplify alone adds ~1000 boards).
        boards = {k: b for k, b in boards.items() if _is_top_firm(b["name"])}
        print(f"    autodiscover: {len(boards)} of them are top-firm boards (top_firms_only)")

    # Poll boards in PARALLEL with a hard time budget -- sequentially this would
    # take hours (Workday tenants paginate), and a single slow board must never
    # be able to hang the whole run.
    budget = float(firm.get("budget_seconds", 600))
    deadline = time.time() + budget
    max_workers = int(firm.get("max_workers", 10))

    def poll(b):
        if time.time() > deadline:
            return []
        sub = FETCHERS.get(b["ats"])
        if not sub:
            return []
        if b["ats"] == "workday":
            b.setdefault("max_pages", 3)      # searchText=intern -> 60 hits is plenty
        try:
            jobs = sub(b)
        except Exception:  # noqa: BLE001 -- dead/renamed/blocked boards are expected
            return []
        for j in jobs:
            j.setdefault("company", b["name"])
        return jobs

    ok = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(poll, b) for b in boards.values()]
        for fut in as_completed(futures):
            try:
                jobs = fut.result()
            except Exception:  # noqa: BLE001
                continue
            if jobs:
                ok += 1
                out.extend(jobs)

    elapsed = int(budget - max(0, deadline - time.time()))
    print(f"    autodiscover: {ok}/{len(boards)} boards returned postings, "
          f"{len(out)} raw, {elapsed}s")
    return out


def fetch_usajobs(firm):
    """
    USAJOBS = every federal internship & research opening in one API: NASA, DOE
    national labs, NSA, Army/Navy research labs, Pathways. Needs a FREE API key
    (https://developer.usajobs.gov/apirequest/), stored as repo secrets
    USAJOBS_API_KEY and USAJOBS_EMAIL. Skipped with a note if unset.
    """
    key = os.environ.get("USAJOBS_API_KEY")
    email = os.environ.get("USAJOBS_EMAIL")
    if not (key and email):
        raise RuntimeError(
            "no USAJOBS_API_KEY/USAJOBS_EMAIL secret set -- get a free key at "
            "developer.usajobs.gov/apirequest to enable federal + NASA/DOE roles")
    h = {"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key}
    out, seen_ids = [], set()
    for kw in firm.get("keywords", ["student intern software"]):
        try:
            r = requests.get("https://data.usajobs.gov/api/search",
                             params={"Keyword": kw, "ResultsPerPage": 250},
                             headers=h, timeout=TIMEOUT)
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            print(f"    usajobs '{kw}' failed: {e}")
            continue
        for it in r.json().get("SearchResult", {}).get("SearchResultItems", []):
            d = it.get("MatchedObjectDescriptor", {}) or {}
            jid = str(it.get("MatchedObjectId") or d.get("PositionID") or "")
            if jid in seen_ids:
                continue
            seen_ids.add(jid)
            locs = d.get("PositionLocation", []) or []
            out.append({
                "id": jid,
                "title": d.get("PositionTitle", "") or "",
                "company": (d.get("OrganizationName") or "Federal"),
                "location": "; ".join(l.get("LocationName", "") for l in locs[:3]),
                "url": d.get("PositionURI", "") or "",
                "content": (d.get("QualificationSummary", "") or "").lower(),
            })
        time.sleep(0.3)
    return out


def fetch_google_careers(firm):
    """Google's careers search is server-rendered: every result carries
    `href="jobs/results/<id>-<slug>..." aria-label="Learn more about <title>"`.
    Config (all optional): query, location (default United States), max_pages."""
    base = "https://www.google.com/about/careers/applications/jobs/results"
    params = {"employment_type": "INTERN", "sort_by": "date",
              "location": firm.get("location", "United States")}
    if firm.get("query"):
        params["q"] = firm["query"]
    h = dict(HEADERS, Accept="text/html")
    out, seen = [], set()
    link_re = re.compile(r'href="jobs/results/(\d+)-([a-z0-9-]+)[^"]*"\s+aria-label="Learn more about ([^"]+)"')
    for page in range(1, int(firm.get("max_pages", 3)) + 1):
        r = requests.get(base, params=dict(params, page=page), headers=h, timeout=TIMEOUT)
        r.raise_for_status()
        text = r.text
        found, prev = 0, 0
        for m in link_re.finditer(text):
            jid, slug, title = m.group(1), m.group(2), unescape_html(m.group(3))
            locs = re.findall(r'class="r0wTof ">([^<]+)<', text[prev:m.start()])
            prev = m.end()
            if jid in seen:
                continue
            seen.add(jid)
            found += 1
            out.append({"id": jid, "title": title, "company": "Google",
                        "location": unescape_html(locs[-1]) if locs else "",
                        "url": f"https://www.google.com/about/careers/applications/jobs/results/{jid}-{slug}",
                        "content": ""})
        if not found:
            break
    if not out:
        raise RuntimeError("no results parsed (page layout changed?)")
    return out


def fetch_apple_jobs(firm):
    """jobs.apple.com search embeds its results as JSON in
    `window.__staticRouterHydrationData = JSON.parse("...")`.
    Config (optional): team (default internships-STDNT-INTRN), location, max_pages."""
    base = "https://jobs.apple.com/en-us/search"
    params = {"team": firm.get("team", "internships-STDNT-INTRN"), "sort": "newest"}
    if firm.get("location", "united-states-USA"):
        params["location"] = firm.get("location", "united-states-USA")
    h = dict(HEADERS, Accept="text/html")
    out, seen = [], set()
    for page in range(1, int(firm.get("max_pages", 3)) + 1):
        r = requests.get(base, params=dict(params, page=page), headers=h, timeout=TIMEOUT)
        r.raise_for_status()
        m = re.search(r'__staticRouterHydrationData\s*=\s*JSON\.parse\((".*?")\);', r.text, re.S)
        if not m:
            raise RuntimeError("no hydration JSON (page layout changed?)")
        search = json.loads(json.loads(m.group(1))).get("loaderData", {}).get("search", {}) or {}
        rows = search.get("searchResults") or []
        for j in rows:
            pid = str(j.get("positionId") or j.get("id") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            locs = [l.get("name", "") for l in (j.get("locations") or []) if isinstance(l, dict)]
            out.append({"id": pid, "title": (j.get("postingTitle") or "").strip(), "company": "Apple",
                        "location": "; ".join(x for x in locs if x),
                        "url": f"https://jobs.apple.com/en-us/details/{pid}/{j.get('transformedPostingTitle') or ''}",
                        "content": (j.get("jobSummary") or "").lower()})
        if len(seen) >= int(search.get("totalRecords") or 0) or not rows:
            break
    return out


def fetch_openquant(firm):
    """openquant.co lists quant internships newest-first in Next.js
    `__NEXT_DATA__` (props.pageProps.data[]). The only automated path to Citadel
    roles (citadel.com is behind a Cloudflare challenge from runners). Only the
    first page is reachable without JS, which is fine when polled often."""
    url = firm.get("url", "https://openquant.co/?level=Internship")
    r = requests.get(url, headers=dict(HEADERS, Accept="text/html"), timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError("no __NEXT_DATA__ (page layout changed?)")
    rows = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("data") or []
    out = []
    for j in rows:
        link = (j.get("ApplicationUrl") or "").strip()
        if not link:
            continue
        out.append({"id": str(j.get("ID") or link), "title": j.get("Position") or "",
                    "company": j.get("CompanyName") or "", "location": j.get("Location") or "",
                    "url": link, "content": "", "posted": j.get("PostedDate") or ""})
    return out


SIG_API = "https://careers.sig.com/api/jobs"
# SIG labels Discovery Days / Summits / Programmes as a category; trust it over
# the title, which often carries staff-role words ("Engineer", "Analyst").
_SIG_PROGRAM_RE = re.compile(r"discovery program", re.I)
_MONTH_SEASON = {
    "january": "winter", "february": "winter", "march": "spring", "april": "spring",
    "may": "spring", "june": "summer", "july": "summer", "august": "summer",
    "september": "fall", "october": "fall", "november": "fall", "december": "winter",
}
_START_RE = re.compile(r"\b(" + "|".join(_MONTH_SEASON) + r")\s+(20\d\d)\b", re.I)


def _sig_job(d):
    """Normalize one careers.sig.com API record (iCIMS Jibe: jobs[].data).
    Returns None for a record with no id. Pure, so it is tested on a fixture.
    The start-date tag ("June 2027 Start") becomes a `terms` label ("summer
    2027") so the target-cycle gate reads it like a tracker term."""
    if not isinstance(d, dict):
        return None
    slug = str(d.get("slug") or d.get("req_id") or "").strip()
    if not slug:
        return None
    loc = (d.get("full_location") or d.get("short_location") or d.get("city") or "").strip()
    country = (d.get("country") or "").strip()
    if country and country.lower() not in loc.lower():
        loc = f"{loc}, {country}" if loc else country
    tags = []
    for k in ("tags1", "tags2", "tags3", "category"):
        v = d.get(k) or []
        tags += [v] if isinstance(v, str) else [t for t in v if isinstance(t, str)]
    tags += [c.get("name", "") for c in (d.get("categories") or []) if isinstance(c, dict)]
    tags = list(dict.fromkeys(t.strip() for t in tags if t and t.strip()))
    meta = " | ".join(tags)
    terms = []
    for mon, yr in _START_RE.findall(" ".join(t for t in (d.get("tags3") or []) if isinstance(t, str))):
        season = _MONTH_SEASON[mon.lower()]
        y = int(yr) + 1 if mon.lower() == "december" else int(yr)   # a Dec start is the next winter term
        terms.append(f"{season} {y}")
    return {
        "id": slug,
        "title": (d.get("title") or "").strip(),
        "company": "SIG",
        "location": loc,
        "url": f"https://careers.sig.com/jobs/{slug}?lang=en-us",
        "content": " ".join([d.get("description") or "", d.get("qualifications") or ""]).lower(),
        "metadata": meta,
        "department": " | ".join(t for t in (d.get("tags1") or []) if isinstance(t, str)),
        "terms": " ".join(terms),
        "program": bool(_SIG_PROGRAM_RE.search(meta)),
    }


def fetch_sig(firm):
    """SIG's careers site search API (careers.sig.com/api/jobs, JSON). SIG's
    iCIMS portal is behind an AWS WAF, so this is the only automated path to SIG
    roles and Discovery programs. Pages through every posting (~270, 3 pages of
    100); optional `keywords` list runs one search per keyword instead. A failed
    page raises, so the caller logs it and the board counts as not polled."""
    base = firm.get("url") or SIG_API
    limit = int(firm.get("limit", 100))
    out, seen = [], set()
    for kw in (firm.get("keywords") or [None]):
        for page in range(1, int(firm.get("max_pages", 10)) + 1):
            params = {"page": page, "limit": limit}
            if kw:
                params["keywords"] = kw
            r = requests.get(base, params=params, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            rows = data.get("jobs") or []
            for row in rows:
                j = _sig_job((row or {}).get("data") if isinstance(row, dict) and "data" in row else row)
                if j and j["id"] not in seen:
                    seen.add(j["id"])
                    out.append(j)
            if not rows or page * limit >= int(data.get("totalCount") or 0):
                break
    if not out:
        raise RuntimeError("no jobs parsed (API shape changed?)")
    return out


# ---- careers sites with no Greenhouse/Lever/Ashby board (2026-12-07 coverage pass) ----
def _html_text(s):
    import html as _html
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"(?s)<[^>]+>", " ", s or ""))).strip()


def fetch_eightfold(firm):
    """Eightfold career sites. `api: v2` (default; Millennium's campus
    microsite, Netflix): GET https://{host}/api/apply/v2/jobs?domain=..., 10 per
    page. `api: pcsx` (Microsoft): /api/pcsx/search, also 10 per page, no JD.
    Optional `query`, `microsite`, `location`, `max_pages` (default 10)."""
    host, dom = firm["host"], firm["domain"]
    pcsx = firm.get("api") == "pcsx"
    out, start, started = [], 0, time.time()
    for _ in range(int(firm.get("max_pages", 10))):
        params = {"domain": dom, "start": start}
        for k in ("query", "microsite", "location"):
            if firm.get(k):
                params[k] = firm[k]
        if not pcsx:
            params["num"] = 10
        r = _polite(lambda: requests.get(f"https://{host}/api/{'pcsx/search' if pcsx else 'apply/v2/jobs'}",
                                         params=params, headers=HEADERS, timeout=TIMEOUT), started)
        d = r.json()
        d = (d.get("data") or {}) if pcsx else d
        pos = d.get("positions") or []
        for p in pos:
            url = p.get("canonicalPositionUrl") or p.get("positionUrl") or f"/careers/job/{p.get('id')}"
            out.append({
                "id": str(p.get("id", "")),
                "title": p.get("name") or p.get("posting_name") or "",
                "location": "; ".join(p.get("locations") or []) or p.get("location") or "",
                "url": url if url.startswith("http") else f"https://{host}{url}",
                "content": _html_text(p.get("job_description")).lower(),
            })
        start += len(pos)
        if not pos or start >= int(d.get("count") or 0):
            break
        time.sleep(float(firm.get("page_delay", 0)))   # Microsoft 429s a fast burst of pages
    return out


def fetch_pinpoint(firm):
    """Pinpoint ATS (Wolverine): https://{token}.pinpointhq.com/postings.json."""
    r = requests.get(f"https://{firm['token']}.pinpointhq.com/postings.json", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for p in r.json().get("data") or []:
        loc = p.get("location")
        out.append({
            "id": str(p.get("id", "")),
            "title": p.get("title", "") or "",
            "location": (loc.get("name") if isinstance(loc, dict) else loc) or "",
            "url": p.get("url") or "",
            "content": _html_text(" ".join(str(p.get(k) or "") for k in ("description", "key_responsibilities",
                                                                          "skills_knowledge_expertise"))).lower(),
        })
    return out


_DESHAW_JOB_RE = re.compile(r'"id":(\d+),"displayName":"((?:[^"\\]|\\.)*)","jobUrl":"((?:[^"\\]|\\.)*)"'
                            r'(?:,"activeOnJobsListing":(true|false))?')


def fetch_deshaw(firm):
    """D. E. Shaw's careers page embeds every posting as JSON (id, displayName,
    jobUrl); no ATS API. Summer 2028 interns were live here on 2026-12-07."""
    import json as _json
    url = firm.get("url") or "https://www.deshaw.com/careers"
    r = requests.get(url, headers=dict(HEADERS, Accept="text/html"), timeout=TIMEOUT)
    r.raise_for_status()
    out, seen = [], set()
    for jid, name, slug, active in _DESHAW_JOB_RE.findall(r.text):
        if jid in seen or active == "false":
            continue
        seen.add(jid)
        title = _json.loads(f'"{name}"')
        m = re.search(r"\(([^)]*)\)", title)
        out.append({"id": jid, "title": title, "location": m.group(1) if m else "",
                    "url": f"https://www.deshaw.com/careers/{_json.loads(chr(34) + slug + chr(34)).lower()}",
                    "content": ""})
    if not out:
        raise RuntimeError("no jobs parsed (page shape changed?)")
    return out


_MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


def fetch_icims(firm):
    """iCIMS portals that are not behind a WAF (GTS): the search page's job
    cards, `in_iframe=1` for the bare listing, paged by `pr`. iCIMS answers 405
    to the default Windows user agent (2026-12-07), so this sends a Mac one."""
    host = firm["host"]
    out, seen = [], set()
    for page in range(int(firm.get("max_pages", 5))):
        r = requests.get(f"https://{host}/jobs/search", params={"ss": 1, "in_iframe": 1, "pr": page},
                         headers={"User-Agent": firm.get("user_agent") or _MAC_UA, "Accept": "text/html"},
                         timeout=TIMEOUT)
        r.raise_for_status()
        if "Human Verification" in r.text:
            raise RuntimeError("WAF challenge page")
        new = 0
        for card in r.text.split("iCIMS_JobCardItem")[1:]:
            m = re.search(r'href="(https://[^"]+/jobs/(\d+)/[^"]+)"', card)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2))
            new += 1
            t = re.search(r"<h3[^>]*>(.*?)</h3>", card, re.S)
            loc = re.search(r'iCIMS_JobHeaderData"><span[^>]*>(.*?)</span>', card, re.S)
            desc = re.search(r'class="col-xs-12 description">(.*?)</div>', card, re.S)
            out.append({"id": m.group(2), "title": _html_text(t.group(1)) if t else "",
                        "location": _html_text(loc.group(1)) if loc else "",
                        "url": m.group(1).replace("?in_iframe=1", ""),
                        "content": _html_text(desc.group(1)).lower() if desc else ""})
        if not new:
            break
    return out


def fetch_avature(firm):
    """Avature career sites (Two Sigma): server-rendered listing at `url`
    (e.g. careers.twosigma.com/careers/OpenRoles), 10 per page via jobOffset."""
    base = firm["url"]
    out, seen = [], set()
    for page in range(int(firm.get("max_pages", 15))):
        r = requests.get(base, params={"jobOffset": page * 10} if page else None,
                         headers=dict(HEADERS, Accept="text/html"), timeout=TIMEOUT)
        r.raise_for_status()
        new = 0
        for art in re.split(r'<article class="article article--result"', r.text)[1:]:
            m = re.search(r'href="([^"]+/JobDetail/[^"]+?/(\d+))"[^>]*>(.*?)</a>', art, re.S)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2))
            new += 1
            loc = re.search(r'paragraph_inner-span">(.*?)</span>', art, re.S)
            out.append({"id": m.group(2), "title": _html_text(m.group(3)),
                        "location": _html_text(loc.group(1)) if loc else "", "url": m.group(1), "content": ""})
        if not new:
            break
    return out


def fetch_oracle_hcm(firm):
    """Oracle Recruiting Cloud (Uber): the public hcmRestApi requisition search
    behind CandidateExperience sites. `host`, `site` (e.g. CX_1), optional
    `keyword`, `max_pages` (25 per page, default 8)."""
    host, site = firm["host"], firm["site"]
    out, seen = [], set()
    for page in range(int(firm.get("max_pages", 8))):
        finder = f"findReqs;siteNumber={site},limit=25,offset={page * 25}"
        if firm.get("keyword"):
            finder += f",keyword={firm['keyword']}"
        r = requests.get(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
                         params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder},
                         headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        items = r.json().get("items") or [{}]
        reqs = items[0].get("requisitionList") or []
        for q in reqs:
            jid = str(q.get("Id") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            locs = [q.get("PrimaryLocation") or ""] + [x.get("Name") or "" for x in (q.get("secondaryLocations") or [])]
            out.append({"id": jid, "title": q.get("Title") or "", "location": "; ".join(x for x in locs if x),
                        "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{jid}",
                        "content": _html_text(q.get("ShortDescriptionStr")).lower()})
        if len(reqs) < 25 or (page + 1) * 25 >= int(items[0].get("TotalJobsCount") or 0):
            break
    return out


def unescape_html(s):
    import html as _html
    return _html.unescape(s or "").strip()


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "workday": fetch_workday,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
    "workable": fetch_workable,
    "amazon": fetch_amazon,
    "usajobs": fetch_usajobs,
    "github_json": fetch_github_json,
    "github_md": fetch_github_md,
    "autodiscover": fetch_autodiscover,
    "nuft": fetch_nuft,
    "pagewatch": fetch_pagewatch,
    "rss": fetch_rss,
    "devpost": fetch_devpost,
    "mlh": fetch_mlh,
    "engage": fetch_engage,
    "luma": fetch_luma,
    "google_careers": fetch_google_careers,
    "apple_jobs": fetch_apple_jobs,
    "openquant": fetch_openquant,
    "sig": fetch_sig,
    "eightfold": fetch_eightfold,
    "pinpoint": fetch_pinpoint,
    "deshaw": fetch_deshaw,
    "icims": fetch_icims,
    "avature": fetch_avature,
    "oracle_hcm": fetch_oracle_hcm,
}


US_STATE_RE = re.compile(
    r",\s*(al|ak|az|ar|ca|co|ct|dc|de|fl|ga|hi|ia|id|il|in|ks|ky|la|ma|md|me|mi|mn|"
    r"mo|ms|mt|nc|nd|ne|nh|nj|nm|nv|ny|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|va|vt|wa|wi|wv|wy)\b"
)


# ----------------------------- filtering ----------------------------------- #
# Every drop is counted (and sampled) so filters can never silently eat roles
# again -- see gotcha #2 in CLAUDE.md. Printed at the end of each run.
DROP_COUNTS = {}
DROP_SAMPLES = {}


_DROP_CAPTURE = []   # non-empty while _gate_verdict replays the gates: drops are captured, not counted


def _drop(reason, title):
    if _DROP_CAPTURE:
        _DROP_CAPTURE[-1].append(reason)
        return False
    DROP_COUNTS[reason] = DROP_COUNTS.get(reason, 0) + 1
    samples = DROP_SAMPLES.setdefault(reason, [])
    if len(samples) < 3:
        samples.append(title)
    return False


_KW_RES = {}


def _title_is_internship(title, keywords):
    """Word-boundary match: 'intern' matches Intern / Interns / Internship(s)
    but NOT Internal / International / Internals / Internet. Plain substring
    matching here once flooded an email with 'Internal Audit' directors and
    'International Sales' managers."""
    for k in keywords:
        k = k.lower()
        rx = _KW_RES.get(k)
        if rx is None:
            rx = re.compile(r"\b" + re.escape(k) + r"(s|ship|ships)?\b")
            _KW_RES[k] = rx
        if rx.search(title):
            return True
    return False


def _has_term(title, term):
    """Whole-word match for short abbreviations (ai, ml, cv) so they don't match
    inside words like 'training' or 'email'. Longer terms must START at a word
    boundary -- prefix matching keeps 'develop'->development and
    'quant'->quantitative, while 'systems' no longer matches 'ecosystems'."""
    term = term.lower()
    if len(term) <= 3:
        return re.search(r"\b" + re.escape(term) + r"\b", title) is not None
    return re.search(r"\b" + re.escape(term), title) is not None


_DOMAIN_RES = {}


def _domain_hit(title, terms):
    """First term found in `title` (word-boundary). Terms of 5 chars or fewer
    must be whole words, plural allowed ('chip' is not 'chipotle', 'quant' is
    not 'quantum'); longer ones match as a word prefix ('electrical' also
    hits 'electrical engineering')."""
    for t in terms or []:
        t = t.lower()
        rx = _DOMAIN_RES.get(t)
        if rx is None:
            rx = _DOMAIN_RES[t] = re.compile(r"\b" + re.escape(t) + (r"s?\b" if len(t) <= 5 else ""))
        if rx.search(title):
            return t
    return None


def _non_cs_title(title, filters):
    """2026-12-08: 'ASIC Engineer Intern' and Amazon's 'Applied Scientist Intern,
    Prime Air Flight Sciences, Vehicle Design' reached Alex because 'asic' and
    'model' counted as domain words. A hardware / non-CS word in the title
    drops the role unless a CS word is there too (Embedded Software, Software
    Engineer Intern, Hardware, Machine Learning Intern, Silicon all stay).
    Returns the hardware word, or None."""
    hw = _domain_hit(title, filters.get("title_exclude_domain"))
    if hw and not _domain_hit(title, filters.get("title_domain_keep")):
        return hw
    return None


_BIZ_RES = {}
# "Software Sales Intern", "AI Sales Intern": the tech word names what is sold
_TECH_SALES_RE = re.compile(r"\b(?:software|saas|cloud|ai|ml|data|tech|technical|technology)\s+sales\b")


def _business_title(title, filters):
    """Alex (2026-12-08): "ANYTHING technical ... NOT investments." Investment
    and finance-business titles (Bridgewater's "2028 Investment Associate
    Intern", equity research, wealth, sales) are dropped. Whole-word match,
    plural allowed, so "Salesforce Developer Intern" and "Wealthfront" stay
    (the old substring "sales" in title_exclude dropped them; gotcha #7).
    A title_business_keep word (software, developer, ML, AI, quant,
    systematic...) keeps it, like title_domain_keep for hardware: "Software
    Engineer Intern, Sales Technology", "Quant Capital Markets Intern" are
    technical. A tech word right before "sales" doesn't count. Returns the
    business term, or None."""
    for t in filters.get("title_exclude_business") or []:
        t = t.lower()
        rx = _BIZ_RES.get(t)
        if rx is None:
            rx = _BIZ_RES[t] = re.compile(r"\b" + re.escape(t) + r"s?\b")
        if rx.search(title):
            if _TECH_SALES_RE.search(title) or not _domain_hit(title, filters.get("title_business_keep")):
                return t
    return None


def is_relevant(job, filters):
    title = job["title"].lower()

    # 0) companies the user won't work for (filters.exclude_companies, 2026-12-09)
    excl = _excluded_company(job.get("company"), filters)
    if excl:
        return _drop(f"excluded-company:{excl}", title)

    # 1) must look like an internship (word-boundary: 'intern' != 'internal')
    keywords = filters.get("title_keywords", [])
    if keywords and not _title_is_internship(title, keywords):
        return _drop("no-intern-word", title)

    # 1a) investment / finance-business titles (not technical). Logged
    #     business:<term>, before the domain check so the reason is the real one.
    biz = _business_title(title, filters)
    if biz:
        return _drop(f"business:{biz}", title)

    # 1b) hardware / non-CS domain (ASIC, vehicle design, electrical...).
    #     Before the domain check so the drop is logged under its real reason.
    hw = _non_cs_title(title, filters)
    if hw:
        return _drop(f"non-cs-domain:{hw}", title)

    # 2) must be in a domain you care about (skip this gate if the list is empty)
    require = filters.get("title_require_any", [])
    if require and not any(_has_term(title, t) for t in require):
        return _drop("no-domain-match", title)

    # 3) drop anything explicitly excluded (PhD / Masters / etc.)
    for bad in filters.get("title_exclude", []):
        if bad.lower() in title:
            return _drop(f"excluded:{bad}", title)

    # 4) CYCLE CHECK.
    #    Recruiting runs ~a year ahead, so a LIVE intern posting that states no year
    #    is almost always the current (2027) cycle -- most companies never put the
    #    year in the title (e.g. Palantir's "... - Internship - Intel"). So:
    #      a) if the TITLE names any year(s), one of them must be ours
    #      b) otherwise check the description/tracker text; if it names another
    #         cycle, drop -- if it names nothing, keep.
    years = [str(y) for y in filters.get("years", [])]
    title_years = set(re.findall(r"\b(20\d{2})\b", title))
    if years and title_years:
        if not (title_years & set(years)):
            return _drop("wrong-year-in-title", title)
    elif years:
        hay = " ".join([
            (job.get("year_text") or ""),
            title,
            (job.get("content") or "")[:4000],
        ]).lower()
        if not any(y in hay for y in years):
            if any(p.lower() in hay for p in filters.get("reject_cycle_phrases", [])):
                return _drop("wrong-cycle-phrase", title)

    # 5) location: drop foreign-only postings, but KEEP anything that also lists a
    #    US location (e.g. "Chicago; London" stays, "Amsterdam; Mumbai" goes)
    location = (job.get("location") or "").lower()
    excl = filters.get("location_exclude", [])
    if location and excl and any(b.lower() in location for b in excl):
        us = filters.get("location_us_markers", [])
        has_us = any(m.lower() in location for m in us) or bool(US_STATE_RE.search(location))
        if not has_us:
            return _drop("excluded-location", title)

    return True


# ------------- top-firm + 2028-cycle narrowing ------------------------------ #
# History: 2026-08-07 the hourly sweep was narrowed to top firms + Fall 2027
# (since widened). 2026-12-06: the user graduates May 2029 (filters.profile),
# so the live targets are SUMMER 2028 internships (tier-1 quant first)
# and a SPRING 2028 big-tech co-op. Gates are switched in config.json ->
# filters: `top_firms_only`, `target_cycle_only` (+ `target_cycle`), and the
# legacy `fall_2027_only`. Turning any of them off is a config edit.
# Display name -> match aliases. The flat QUANT_FIRMS / BIG_TECH lists below
# are derived from these, so matching is unchanged; the display names are what
# OPEN_ROLES.md shows ("janestreet", "Quant SPA: Jane Street" -> "Jane Street").
QUANT_FIRM_NAMES = {
    "Citadel": ["citadel"],
    "Jane Street": ["jane street", "jane st"],
    "Hudson River Trading": ["hudson river", "hrt", "wehrtyou"],
    "Jump Trading": ["jump trading"],
    "Two Sigma": ["two sigma"],
    "DRW": ["drw", "drweng", "drwholdings"],
    "Optiver": ["optiver"],
    "IMC": ["imc"],
    "SIG": ["susquehanna", "sig"],
    "Five Rings": ["five rings"],
    "XTX Markets": ["xtx"],
    "Point72 / Cubist": ["point72", "cubist"],
    "Tower Research": ["tower research"],
    "D. E. Shaw": ["d. e. shaw", "d.e. shaw", "deshaw", "de shaw"],
    "PDT Partners": ["pdt partners"],
    "Radix": ["radix"],
    "Headlands": ["headlands"],
    "Millennium": ["millennium"],
    "Balyasny": ["balyasny"],
    "Squarepoint": ["squarepoint"],
    "Virtu": ["virtu"],
    "Akuna": ["akuna"],
    "Old Mission": ["old mission"],
    "Wolverine": ["wolverine"],
    "GTS": ["gts"],
    "Renaissance": ["renaissance", "rentec"],
    "AQR": ["aqr"],
    "Bridgewater": ["bridgewater"],
    "Man Group": ["man group", "man ahl"],
    "Qube": ["qube"],
    "ExodusPoint": ["exoduspoint"],
    "Schonfeld": ["schonfeld"],
    "Verition": ["verition"],
    "Walleye": ["walleye"],
    "Voleon": ["voleon"],
    "WorldQuant": ["worldquant"],
    "Quantlab": ["quantlab"],
    "Trexquant": ["trexquant"],
    "Peak6": ["peak6"],
    "Belvedere": ["belvedere"],
    "Geneva Trading": ["geneva trading"],
    "Transmarket": ["transmarket"],
    "Flow Traders": ["flow traders"],
    "Group One": ["group one"],
    "CTC": ["chicago trading", "ctc"],
    "3Red": ["3red"],
    "Allston": ["allston"],
    "DV Trading": ["dv trading"],
    "Arrowstreet": ["arrowstreet"],
    # added 2026-12-07 (source coverage pass)
    "Hudson Bay Capital": ["hudson bay capital"],
    "Maven Securities": ["maven securities"],
    "Da Vinci": ["da vinci derivatives"],
    "Vatic Labs": ["vatic labs", "vatic investments"],
}
# Big tech + AI labs (added 2026-08-25; Alex leans big tech / AI too). They
# count as "top" for the sweep AND for per-role phone pushes (Spring 2028
# co-op target lives here). "cruise" dropped 2026-12-07: GM folded Cruise in,
# and the alias matched "Windstar Cruises". Palantir and Anduril removed
# 2026-12-09 (no Palantir, no defense): filters.exclude_companies drops them
# everywhere, logged excluded-company:<name>.
BIG_TECH_NAMES = {
    "Google": ["google", "deepmind"],
    "Meta": ["meta", "facebook"],
    "Apple": ["apple"],
    "Microsoft": ["microsoft"],
    "Amazon": ["amazon"],
    "NVIDIA": ["nvidia"],
    "Netflix": ["netflix"],
    "OpenAI": ["openai"],
    "Anthropic": ["anthropic"],
    "Scale AI": ["scale ai"],
    "Databricks": ["databricks"],
    "Snowflake": ["snowflake"],
    "Stripe": ["stripe"],
    "Figma": ["figma"],
    "Notion": ["notion"],
    "Airbnb": ["airbnb"],
    "Uber": ["uber"],
    "Lyft": ["lyft"],
    "LinkedIn": ["linkedin"],
    "Cohere": ["cohere"],
    "Mistral": ["mistral"],
    "Hugging Face": ["hugging face"],
    "Perplexity": ["perplexity"],
    "Cursor": ["cursor", "anysphere"],
    "Sierra": ["sierra"],
    "Ramp": ["ramp"],
    "Plaid": ["plaid"],
    "Roblox": ["roblox"],
    "Pinterest": ["pinterest"],
    "Snap": ["snap inc"],
    "Coinbase": ["coinbase"],
    "DoorDash": ["doordash"],
    "Instacart": ["instacart"],
    "Waymo": ["waymo"],
    "Tesla": ["tesla"],
    "SpaceX": ["spacex"],
    "Applied Intuition": ["applied intuition"],
    "Figure AI": ["figure ai"],
}
QUANT_FIRMS = [a for v in QUANT_FIRM_NAMES.values() for a in v]
BIG_TECH = [a for v in BIG_TECH_NAMES.values() for a in v]
TOP_FIRMS = QUANT_FIRMS + BIG_TECH
# Different companies whose names contain a top-firm alias (seen in Simplify /
# autodiscover, 2026-12-07): "SIG SAUER", "Apple Bank", "Cohere Health",
# "Coherent", "Sierra Space", "Upscale AI", the "artefactlinkedin" board...
# Matched on the compacted name, so board tokens are caught too.
_NOT_TOP_COMPACT = ("sigsauer", "applebank", "applebee", "coherehealth", "coherent",
                    "sierraspace", "sierranevada", "uberfreight", "upscale", "artefact",
                    "snapfinance", "windstar", "headlandsresearch", "virtus", "virtual")

# Fall/autumn/off-cycle signal. \bfall\b deliberately will NOT match
# "waterfall" (no word boundary), and content is matched only on the tight
# "fall 2027" adjacency so prose like "prices fall" can't trigger it.
_FALL_TITLE_RE = re.compile(r"\b(fall|autumn)\b|\boff.?cycle\b", re.I)
_FALL_2027_TIGHT_RE = re.compile(r"\b(fall|autumn)\s*(of\s+)?(20)?27\b", re.I)
_ANY_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_OTHER_CYCLE_RE = re.compile(r"\b(summer|spring|winter)\b", re.I)


def _firm_matcher(names):
    """Short names (<=4 chars: imc, drw, hrt, sig, ctc, gts, meta, uber...) need
    whole-word matches: as substrings 'imc' hit 'Simcorp' and 'meta' hit
    'Metaview' (gotcha #7 class). Longer names also match the compacted form so
    autodiscover board tokens ('janestreet', 'fiveringsllc') still count."""
    short, long_ = [], []
    for n in names:
        n = n.strip(" ,").lower()
        compact = re.sub(r"[^a-z0-9]", "", n)
        (short if len(compact) <= 4 else long_).append((n, compact))
    # an empty alternation "()" would match every string
    short_rx = (re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(n) for n, _ in short) + r")(?![a-z0-9])")
                if short else None)
    short_compact = {c for _, c in short}

    def match(company):
        c = (company or "").lower()
        if not c:
            return False
        compact = re.sub(r"[^a-z0-9]", "", c)
        if any(x in compact for x in _NOT_TOP_COMPACT):
            return False
        if (short_rx and short_rx.search(c)) or compact in short_compact:
            return True
        return any(n in c or cp in compact for n, cp in long_)
    return match


_TOP_MATCH = _firm_matcher(TOP_FIRMS)
_QUANT_MATCH = _firm_matcher(QUANT_FIRMS)
_NAME_MATCH = [(name, _firm_matcher(al)) for name, al in
               list(QUANT_FIRM_NAMES.items()) + list(BIG_TECH_NAMES.items())]


def _is_top_firm(company):
    return _TOP_MATCH(company)


def _is_quant_firm(company):
    return _QUANT_MATCH(company)


# Config-name prefixes ("Quant SPA:", "Page:", "Firm SPA:", "Big Tech:"...)
# and source-detail parentheticals ("(AWS / Robotics / all)", "(US)") are
# bookkeeping, not company names.
_SRC_PREFIX_RE = re.compile(r"^\s*[A-Za-z/ ]{1,24}:\s*")
_SRC_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _canonical_company(company):
    """What Alex sees: the top-firm display name when the company matches one
    (board tokens included), else the name minus config prefix and trailing
    parenthetical."""
    c = (company or "").strip()
    for name, m in _NAME_MATCH:
        if m(c):
            return name
    c = _SRC_PREFIX_RE.sub("", c)
    while _SRC_PAREN_RE.search(c):
        c = _SRC_PAREN_RE.sub("", c)
    return c.strip() or (company or "").strip()


# ---- companies the user won't work for (2026-12-09) ----
# The user: "Morally and on my resume, I don't want to do Palantir, and I almost
# definitely don't want defense." filters.exclude_companies maps a display
# name to aliases. Roles (hourly sweep, fast poll, OPEN_ROLES.md), programs,
# new-opportunity and deadline pushes and the digest's top picks all skip a
# match, logged excluded-company:<name>. Aliases match whole words; longer
# than 5 characters they also match the START of the compacted name, so board
# tokens ("andurilindustries") count and "HumanTech" is not ManTech. An alias
# starting with "^" matches only at the start of the name ("^rtx": the
# company RTX, not "NVIDIA RTX AI Hackathon").
_EXCL_CACHE = {}


def _excluded_company(company, filters):
    """Display name from filters.exclude_companies that `company` (or any
    name-like text, e.g. an opportunity's name) matches, else None. Pure."""
    table = (filters or {}).get("exclude_companies") or {}
    c = (company or "").lower()
    if not table or not c:
        return None
    key = id(table)
    rules = _EXCL_CACHE.get(key)
    if rules is None or rules[0] is not table:
        built = []
        for name, aliases in table.items():
            for al in [name] + list(aliases or []):
                al = al.strip().lower()
                anchored = al.startswith("^")
                al = al.lstrip("^").strip()
                compact = re.sub(r"[^a-z0-9]", "", al)
                if not compact:
                    continue
                rx = re.compile((r"^\W*" if anchored else r"(?<![a-z0-9])") + re.escape(al) + r"(?![a-z0-9])")
                built.append((name, rx, compact if len(compact) > 5 and not anchored else None))
        rules = (table, built)
        _EXCL_CACHE[key] = rules
    compact_c = re.sub(r"[^a-z0-9]", "", c)
    for name, rx, compact in rules[1]:
        # board tokens start with the name ("andurilindustries", "shieldai");
        # a prefix, not a substring, so "HumanTech" is not ManTech
        if rx.search(c) or (compact and compact_c.startswith(compact)):
            return name
    return None


def _excluded_job(j, firm_name, filters):
    """True (and logged) when a role's company is on filters.exclude_companies."""
    name = _excluded_company(_display_company(j, firm_name), filters)
    if name:
        _drop(f"excluded-company:{name}", j.get("title", ""))
    return bool(name)


def _is_fall_2027(job):
    """LEGACY (Fall 2027 mode, `fall_2027_only`). True for Fall-2027-cycle roles.

    Mirrors gotcha #1: if a fall role names NO year at all, keep it -- postings
    frequently omit the year and a live fall posting is almost always the next
    cycle. If it names years, 2027 must be among them."""
    title = job.get("title", "") or ""
    content = (job.get("content", "") or "")[:6000]

    # A title that names a different cycle IS that cycle, whatever the body
    # says. Without this, "Summer 2027 SWE Intern" whose JD mentions a fall 2027
    # return offer would be misread as a fall role.
    if _OTHER_CYCLE_RE.search(title) and not _FALL_TITLE_RE.search(title):
        return False

    if _FALL_TITLE_RE.search(title):
        years = set(_ANY_YEAR_RE.findall(f"{title} {content}"))
        return (not years) or ("2027" in years)
    # Not in the title -- demand the tight "Fall 2027" phrase in the body.
    return bool(_FALL_2027_TIGHT_RE.search(f"{title} {content}"))


# ---- 2028 cycle gate (2026-12-06) ----
# What counts: Summer / Spring / Winter 2028 roles, and any posting whose
# graduation window includes Alex's May 2029 graduation. The trap this guards
# against (DISCOVERY-PLAN gap 4): DRW's "Quantitative Research Intern" is
# tagged Summer 2028 by Simplify, but its JD says "graduating between December
# 2027 and August 2028" -- that's the 2027 cycle for juniors. The grad window
# outranks every label. Gotcha #1 still holds: no year anywhere -> KEEP (it
# just doesn't buzz the phone before `undated_alert_from`).
_SEASONS = {"spring": (3, 6), "summer": (6, 8), "fall": (9, 12), "autumn": (9, 12), "winter": (12, 12)}
_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
           "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH_ALT = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
              r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_SEASON_ALT = r"spring|summer|fall|autumn|winter"
_DATE_ONE = (rf"(?:\b(?:{_MONTH_ALT}|{_SEASON_ALT})\.?(?:\s*/\s*(?:{_SEASON_ALT}))?\s*(?:of\s+)?)?\b20\d\d\b")
_DATE_TOKEN_RE = re.compile(
    rf"(?:\b({_MONTH_ALT}|{_SEASON_ALT})\.?(?:\s*/\s*({_SEASON_ALT}))?\s*(?:of\s+)?)?\b(20\d\d)\b", re.I)
# `pre` (the words between "graduate" and the date) is short, or longer when it
# names a degree and ends in a date word: Pinterest's "On track to graduate
# with a Bachelor's in Computer Science or a related technical field by June
# 2028" (2026-12-09) has 70 characters before "by" and was missed, so its
# "2028" read as the term. The long form never crosses a start / availability
# / join / role / apply / student phrase ("graduate or undergraduate students
# ... to join us in Summer 2028" is a term, not a grad window).
_GRAD_RE = re.compile(
    rf"\b(?:graduat\w*|class of|grad date|conferral)"
    rf"(?P<pre>[^.;\d]{{0,45}}?"
    rf"|(?=[^.;\d]{{0,120}}?\b(?:bachelor|degree|b\.?[as]\.?\b|m\.?s\.?\b|master|ph\.?\s?d|diploma))"
    rf"(?:(?!start|begin|intern|availab|join|role|work|team|program|apply|position|opportunit|student)[^.;\d]){{46,120}}?"
    rf"\b(?:by|before|in|between|from|until|through|of)\s+)"
    rf"(?P<dates>{_DATE_ONE}(?:\s*(?:,|and|to|through|until|or|-|–|—|/|&)\s*(?:the\s+)?(?:between\s+)?{_DATE_ONE})*)"
    rf"(?P<post>\s*,?\s*(?:or\s+(?:later|after|beyond)|and\s+(?:later|beyond|after)|onwards?))?",
    re.I)
# The date can also come first: Amazon's "students ... with Winter 2027
# graduation dates", "December 2027 graduates". Left unread, that "Winter 2027"
# looked like the role's own (off-cycle) term.
_GRAD_REV_RE = re.compile(
    rf"(?P<dates>{_DATE_ONE}(?:\s*(?:,|and|to|through|or|-|\u2013|\u2014|/|&)\s*{_DATE_ONE})*)\s+"
    r"(?:graduation(?:\s+dates?)?|graduates?|grads?)\b"
    # not "Summer 2028 graduate and undergraduate internship", "graduate
    # students", "grad-level", "graduates of the program"
    r"(?![\s-]*(?:(?:and|or|&|/)\s*(?:under)?grad|students?|programs?|interns?(?:hips?)?|of\b|level|"
    r"schools?|degrees?|courses?|positions?|roles?|hiring|recruit|assistant|research))"
    r"(?P<post>\s*,?\s*(?:or\s+(?:later|after|beyond)|and\s+(?:later|beyond|after)|onwards?))?",
    re.I)
_OPEN_START_RE = re.compile(r"\b(by|before|no later than|prior to|up to)\b", re.I)
_CYCLE_PHRASE_RE = re.compile(
    rf"\b({_SEASON_ALT})\s*(?:of\s+)?(20\d\d)\b|\b(20\d\d)\s*[-–]?\s*({_SEASON_ALT})\b", re.I)
_TITLE_SEASON_RE = re.compile(rf"\b({_SEASON_ALT})\b", re.I)
_TERM_PAIR_RE = re.compile(rf"\b({_SEASON_ALT})\s*(20\d\d)\b", re.I)


def _plain(text):
    """Greenhouse content is HTML that arrives entity-escaped (sometimes twice)."""
    import html as _html
    t = _html.unescape(_html.unescape(text or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).lower()


def _token_range(mon_or_season, season2, year):
    y = int(year)
    rngs = []
    for s in (mon_or_season, season2):
        if not s:
            continue
        s = s.lower().rstrip(".")
        if s in _SEASONS:
            rngs.append(_SEASONS[s])
        elif s[:3] in _MONTHS:
            m = _MONTHS[s[:3]]
            rngs.append((m, m))
    if not rngs:
        return (y, 1), (y, 12)
    return (y, min(a for a, _ in rngs)), (y, max(b for _, b in rngs))


def _grad_windows(text):
    """[(start, end)] graduation windows as (year, month) tuples, plus the
    matched spans (so cycle-phrase checks can ignore them).
    'graduating between December 2027 and August 2028' -> ((2027,12),(2028,8))
    'graduate by August 2028'                           -> ((0,0),(2028,8))
    'graduating in 2028 or later'                       -> ((2028,1),(9999,12))
    'graduating Winter 2028 - Spring 2029'              -> ((2028,12),(2029,6))"""
    wins, spans = [], []
    for m in _GRAD_RE.finditer(text or ""):
        toks = [_token_range(a, b, y) for a, b, y in _DATE_TOKEN_RE.findall(m.group("dates"))]
        if not toks:
            continue
        start = min(t[0] for t in toks)
        end = max(t[1] for t in toks)
        if _OPEN_START_RE.search(m.group("pre") or ""):
            start = (0, 0)
        if m.group("post"):
            end = (9999, 12)
        wins.append((start, end))
        spans.append(m.span())
    for m in _GRAD_REV_RE.finditer(text or ""):
        if any(a < m.end() and m.start() < b for a, b in spans):
            continue   # already read by the forward pattern
        toks = [_token_range(a, b, y) for a, b, y in _DATE_TOKEN_RE.findall(m.group("dates"))]
        if toks:
            wins.append((min(t[0] for t in toks), (9999, 12) if m.group("post") else max(t[1] for t in toks)))
            spans.append(m.span())
    spans.sort()
    return wins, spans


# ---- explicit start dates in the JD (2026-12-09) ----
# Pinterest "Software Engineer Intern, AI Enablement (USA)": "We offer 2
# internship start dates: May 17, 2027 - August 6, 2027 / June 14, 2027 -
# September 3, 2027". That is the Summer 2027 cycle, whatever bare years the
# JD also has. Amazon: "start dates for our internships in this posting
# include ... winter (starts january/february 2027) ... fall (starts
# august/september 2027)". A start date names the role's own term.
_START_KW_RE = re.compile(
    r"\bstart(?:ing)?\s+dates?\b"
    r"|\b(?:internship|program(?:me)?|co-?op)\s+(?:dates?|period|session)s?\b"
    r"|\b(?:internship|program(?:me)?|co-?op)\s+(?:runs?|will\s+run|takes?\s+place|will\s+take\s+place|"
    r"(?:is|will\s+be)\s+held|begins?|starts?|will\s+(?:begin|start))\b"
    r"|\b(?:can|able\s+to|available\s+to|will|would)\s+(?:start|begin)\s+(?:in|on|from|between)\b"
    r"|\(\s*starts?\b")
# a start date for full-time / return offers is not the internship's
_START_NOT_RE = re.compile(r"full[- ]time|new grad|return offer|after graduation|post[- ]?grad|conversion|"
                           r"graduate (?:program|role|position)")
_START_DATE_RE = re.compile(
    rf"\b((?:{_MONTH_ALT}|{_SEASON_ALT})(?:\s*/\s*(?:{_MONTH_ALT}|{_SEASON_ALT}))*)\.?\s+"
    rf"(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?(?:of\s+)?(20\d\d)\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?,?\s+(20\d\d)\b")
_RANGE_END_RE = re.compile(r"(?:-|\u2013|\u2014|\bto|\bthrough|\bthru|\buntil)\s*$")
# Amazon lists periods as "1.winter 2027 (start january/february; end april/may)
# 2.fall 2027 (start august/september; ...)": the season + year before "(start".
_SEASON_START_RE = re.compile(
    rf"\b({_SEASON_ALT})\s+(?:of\s+)?(20\d\d)\s*\(\s*(?:starts?|starting|begins?|beginning)\b")


def _month_terms(word, year):
    """Term(s) an internship starting in this month / season belongs to."""
    w = word.lower().rstrip(".").replace("autumn", "fall")
    y = int(year)
    if w in _SEASONS:
        return [(w, str(y))]
    m = _MONTHS.get(w[:3])
    if not m:
        return []
    if m <= 2:
        return [("winter", str(y)), ("spring", str(y))]
    if m <= 4:
        return [("spring", str(y))]
    if m <= 7:
        return [("summer", str(y))]
    if m <= 11:
        return [("fall", str(y))]
    return [("winter", str(y + 1))]   # a December start is the next winter term


def _start_clauses(text):
    """[(start, end)] spans of start-date clauses ('internship start dates:
    May 17, 2027 - ...') up to the sentence end (a numbered list's "1." is not
    one) or 260 characters."""
    out = []
    for m in _START_KW_RE.finditer(text or ""):
        if _START_NOT_RE.search(text[max(0, m.start() - 50):m.end()]):
            continue
        tail = text[m.end():m.end() + 260]
        stop = re.search(r"(?<!\d)[.;!?](?:\s|$)", tail)
        end = m.end() + (stop.start() if stop else len(tail))
        if out and m.start() < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((m.start(), end))
    # only clauses that actually state a dated start ("start date during the
    # application process" says nothing)
    return [(a, b) for a, b in out if _START_DATE_RE.search(text[a:b])]


def _start_spans(text):
    """Every span of `text` that states a start date (what _jd_digest keeps)."""
    return sorted(_start_clauses(text) + [m.span() for m in _SEASON_START_RE.finditer(text or "")])


# Between a start keyword and its date: an application deadline, a review or
# assessment date is not a start ("the program runs for 10 weeks and
# applications close October 15, 2027").
_START_BLOCK_RE = re.compile(r"appl(?:y|ication)|deadline|\bclos|\bdue\b|\bopen|review|notif|decision|"
                             r"assessment|interview|submit|regist|graduat")
_START_GAP = 45   # characters allowed between a start keyword (or the previous start date) and a date


def _start_terms(text):
    """(season, year) terms of every internship START date the JD states.
    A date counts only right after a start keyword or the previous start date
    (at most _START_GAP characters, no deadline / review words between);
    range end dates are skipped ("May 17, 2027 - August 6, 2027" starts in
    May). Empty when the JD states none."""
    terms = []

    def add(word, year):
        for t in _month_terms(word, year):
            if t not in terms:
                terms.append(t)
    for m in _SEASON_START_RE.finditer(text or ""):
        add(m.group(1), m.group(2))
    for a, b in _start_clauses(text):
        clause = text[a:b]
        anchors = [k.end() for k in _START_KW_RE.finditer(clause)]
        for m in _START_DATE_RE.finditer(clause):
            prior = [x for x in anchors if x <= m.start()]
            if not prior:
                continue
            gap = clause[max(prior):m.start()]
            if len(gap) > _START_GAP or _START_BLOCK_RE.search(gap):
                continue
            anchors.append(m.end())
            if _RANGE_END_RE.search(gap[-12:]):
                continue   # the end of a range
            words, year = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            for word in re.split(r"\s*/\s*", words):
                add(word, year)
    return terms


# A bare year right after a degree / graduation word is a graduation year,
# not the term ("expecting to attain a Ph.D. degree ... anytime in 2028").
# Not when role words sit between them or follow the year: "pursuing a
# bachelor's degree and available for our 2028 internship program" is a term.
_GRAD_CTX_RE = re.compile(r"graduat|class of|conferral|diploma|degree\b|expected to (?:complete|finish|attain|earn|receive)")
_GRAD_CTX_BREAK_RE = re.compile(r"intern|program|availab|join|team|role|position|work|summer|start|begin|season|cohort")
_YEAR_IS_TERM_RE = re.compile(r"\s*[-\u2013]?\s*(?:intern|program|cohort|season|co-?op|summer|class\b)")


def _term_years(text):
    """Bare 20xx years in `text` that are not in a graduation context."""
    out = set()
    for m in _ANY_YEAR_RE.finditer(text or ""):
        before = re.split(r"[.;!?]\s", text[max(0, m.start() - 60):m.start()])[-1]
        ctx = list(_GRAD_CTX_RE.finditer(before))
        grad = bool(ctx) and not _GRAD_CTX_BREAK_RE.search(before[ctx[-1].end():])
        if not grad or _YEAR_IS_TERM_RE.match(text, m.end()):
            out.add(m.group(1))
    return out


_OFFCYCLE_RE = re.compile(r"\boff[- ]?cycle\b|\bco-?op\b|\bfall\b|\bautumn\b|\bwinter\b|\bspring\b", re.I)
_DEFAULT_TERMS =["fall 2027", "winter 2028", "spring 2028", "summer 2028", "fall 2028"]
NOTE_COUNTS = {}   # kept-but-doubtful roles ("when unsure, KEEP and log")
NOTE_SAMPLES = {}


def _note(reason, title):
    if _DROP_CAPTURE:
        return
    NOTE_COUNTS[reason] = NOTE_COUNTS.get(reason, 0) + 1
    s = NOTE_SAMPLES.setdefault(reason, [])
    if len(s) < 3:
        s.append(title)


def _accepted_terms(filters):
    tc = filters.get("target_cycle") or {}
    out = set()
    for t in tc.get("terms") or _DEFAULT_TERMS:
        m = _TERM_PAIR_RE.search(str(t).lower())
        if m:
            out.add((m.group(1).replace("autumn", "fall"), m.group(2)))
    return out


def _target_cycle(job, filters):
    """Classify a role against the target cycles (target_cycle.terms: every
    term from Fall 2027 through Fall 2028, off-cycle included).
    Returns (kind, reason, term_label):
    kind 'dated'    -> clearly a target term (or grad window fits) -> buzz now
         'offcycle' -> no year, but off-cycle / co-op / fall / winter / spring
                       wording -> buzz now (off-cycle is a top strategy)
         'undated'  -> no year anywhere (gotcha #1: keep) -> buzz only from
                       target_cycle.undated_alert_from
         None       -> another cycle; caller drops + logs it."""
    acc = _accepted_terms(filters)
    tc = filters.get("target_cycle") or {}
    gy = int(tc.get("grad_year") or (filters.get("profile") or {}).get("grad_year") or 2029)
    grad = (gy, int(tc.get("grad_month", 5)))
    title = (job.get("title") or "").lower()
    terms = (job.get("terms") or "").lower()

    def label(s, y):
        return f"{s.title()} {y}" if s else y

    def year_ok(y):
        """A bare year counts fully when its summer is a target; partially
        (needs off-cycle wording) when only another season of it is."""
        if ("summer", y) in acc:
            return "full"
        return "partial" if any(yy == y for _, yy in acc) else None

    offc_title = bool(_OFFCYCLE_RE.search(title))
    # a) a title that names a cycle IS that cycle, whatever the body says
    #    ("Summer 2027 SWE Intern" whose JD mentions a 2028 return offer).
    ty = sorted(set(_ANY_YEAR_RE.findall(title)))
    ts = {s.lower().replace("autumn", "fall") for s in _TITLE_SEASON_RE.findall(title)}
    title_term = None
    if ty:
        if ts:
            hits = [(s, y) for y in ty for s in sorted(ts) if (s, y) in acc]
            if not hits:
                return None, "title-term", None
            title_term = label(*hits[-1])
        else:
            ok = [y for y in ty if year_ok(y) == "full" or (year_ok(y) == "partial" and offc_title)]
            if not ok:
                return None, "title-year", None
            title_term = ok[-1]
    body = _plain(job.get("content"))[:10000]
    wins, spans = _grad_windows(body)
    masked = body
    for a, b in reversed(spans):
        masked = masked[:a] + " " + masked[b:]
    bm = _CYCLE_PHRASE_RE.search(masked)
    body_season = (bm.group(1) or bm.group(4)).lower().replace("autumn", "fall") if bm else None
    body_term = (body_season, bm.group(2) or bm.group(3)) if bm else None
    # a2) explicit internship start dates in the JD name the term (2026-12-09,
    #     Pinterest: "2 internship start dates: May 17, 2027 - ..."). None of
    #     them a target term: dropped, whatever the grad window or a tracker
    #     label says. The title still wins (rule a), and so does a target term
    #     as the JD's first season+year phrase ("Our Summer 2028 internship ...").
    start_term = None
    if not title_term and body_term not in acc:
        starts = _start_terms(masked)
        if starts:
            hits = [p for p in starts if p in acc]
            if not hits:
                return None, "start-date", None
            pick = min(hits, key=lambda p: ({"summer": 0, "winter": 1, "spring": 1}.get(p[0], 2), -int(p[1])))
            start_term = label(*pick)
    # b) the graduation window. A closed window around May 2029 is decisive.
    #    One that ends by Aug 2028 drops the role (the DRW trap) ONLY when
    #    neither the title nor the JD's own first term phrase is off-cycle;
    #    otherwise / when unsure: keep + log. A tracker's term labels don't
    #    count here (gotcha #13, 2026-12-09): DRW's QR intern, one posting
    #    "graduating between December 2027 and August 2028", was kept because
    #    a tracker also tagged it Winter / Spring 2028.
    offc = offc_title or (body_season in ("fall", "winter", "spring"))
    if wins:
        fits = [(a, b) for a, b in wins if a <= grad <= b]
        if any(a != (0, 0) and b != (9999, 12) for a, b in fits):
            # name the term when the JD does (a Fall 2027 one ranks and pushes as such)
            return "dated", "grad-window", title_term or start_term or (label(*body_term) if body_term in acc else None)
        if not fits:
            # A window that closes before the earliest target term even starts
            # ("graduating Dec 2026 - Jun 2027") fits no term, off-cycle or not.
            first_start = min(((int(y), _SEASONS[s_][0]) for s_, y in acc), default=(2027, 9))
            if all(b < first_start for _, b in wins):
                return None, "grad-window", None
            if all(b <= (2028, 8) for _, b in wins) and not offc:
                return None, "grad-window", None
            _note("kept:grad-window-miss" + (":offcycle" if offc else ":unsure"), job.get("title", ""))
    if title_term:
        return "dated", "title", title_term
    if start_term:
        return "dated", "start-date", start_term
    # c) tracker term labels (Simplify `terms`, or a repo's cycle_year)
    pairs = [(s.replace("autumn", "fall"), y) for s, y in _TERM_PAIR_RE.findall(terms)]
    if pairs:
        hits = [p for p in pairs if p in acc]
        if hits:
            return "dated", "terms", label(*hits[-1])
        return None, "tracker-term", None
    for y in sorted(set(_ANY_YEAR_RE.findall(terms))):
        if year_ok(y) == "full" or (year_ok(y) == "partial" and offc):
            return "dated", "terms", y
    if _ANY_YEAR_RE.search(terms):
        return None, "tracker-term", None
    # d) body: the FIRST season+year phrase is the role's own term (later ones
    #    are usually return offers); grad-window text is masked out.
    if bm:
        y = bm.group(2) or bm.group(3)
        if (body_season, y) in acc:
            return "dated", "body-cycle", label(body_season, y)
        return None, "body-cycle", None
    # A bare year counts only outside a graduation / degree context (2026-12-09:
    # Pinterest's "graduate ... by June 2028" made it "2028").
    years = _term_years(masked)
    for y in sorted({y for _, y in acc}, reverse=True):
        if year_ok(y) == "full" and y in years:
            return "dated", "body-year", y
    if any(year_ok(y) == "full" for y in set(_ANY_YEAR_RE.findall(masked)) - years):
        _note("kept:grad-context-year", job.get("title", ""))
    if offc:
        return "offcycle", "off-cycle-no-year", None
    return "undated", "no-year", None


def _is_target_cycle(job, filters):
    """Gate wrapper: tags job['_cycle'/'_cycle_why'/'_term'], logs drops."""
    kind, why, term = _target_cycle(job, filters)
    if kind is None:
        return _drop(f"not-target-cycle:{why}", job.get("title", ""))
    job["_cycle"], job["_cycle_why"], job["_term"] = kind, why, term
    return True


def _cycle_alertable(kind, filters, today=None):
    """Dated and off-cycle roles buzz now. Plain undated ones buzz only from
    target_cycle.undated_alert_from (default 2027-06-01): before then an undated
    top-firm summer posting is almost always the Summer 2027 cycle."""
    import datetime as _dt
    if kind in ("dated", "offcycle"):
        return True
    if kind != "undated":
        return False
    frm = (filters.get("target_cycle") or {}).get("undated_alert_from", "2027-06-01")
    try:
        return (today or _dt.date.today()) >= _dt.date.fromisoformat(frm)
    except ValueError:
        return False


def is_clearance(job, filters):
    """
    True if a role requires U.S. citizenship or a security clearance -- i.e. roles
    most applicants are ineligible for. These get their own priority section in
    the email. Checks the tracker's sponsorship field, the title, and (where the
    ATS gives us one) the job description.
    """
    kws = [k.lower() for k in filters.get("clearance_keywords", [])]
    if not kws:
        return False
    hay = " ".join([
        job.get("title", "") or "",
        job.get("sponsorship", "") or "",
        (job.get("content", "") or "")[:6000],
    ]).lower()
    return any(k in hay for k in kws)


# ----------------------------- email --------------------------------------- #
def _collapse_locations(jobs):
    """One line per role: the same company+title posted in N locations becomes
    a single entry ('New York, Palo Alto +2 more') linking to the first URL.
    Display-only -- every posting is still tracked individually in seen state."""
    merged, order = {}, []
    for j in jobs:
        key = ((j.get("company") or "").lower(), j["title"].strip().lower())
        if key not in merged:
            m = dict(j)
            m["_locs"] = []
            merged[key] = m
            order.append(key)
        loc = (j.get("location") or "").strip()
        if loc and loc not in merged[key]["_locs"]:
            merged[key]["_locs"].append(loc)
    out = []
    for key in order:
        m = merged[key]
        locs = m.pop("_locs")
        if len(locs) > 3:
            m["location"] = " · ".join(locs[:3]) + f" +{len(locs) - 3} more"
        else:
            m["location"] = " · ".join(locs)
        out.append(m)
    return out


# 2026-12-08: the role email is the phone's twin. One email per run (sweep or
# fast poll) listing exactly that run's push-worthy items: roles that passed
# the push gates (top firm, dated or off-cycle, JD-checked), programs, new
# opportunities, page changes, hackathons, deadlines. Sent any time of day
# (quiet hours only delay pushes and texts). Each item's alert:: record gets
# `emailed`, so nothing is emailed twice; a failed send waits in
# alert::email_pending for the next run.
ALERT_PREVIEW_FILE = "alert_email_preview.html"
EMAIL_PENDING = "alert::email_pending"
_TAP_RE = re.compile(r"\s*Tap to open[^.]*\.?", re.I)


def alert_email_subject(items):
    """'[Watcher] OPEN: Stripe SWE Intern 2028 (+2 more)'."""
    first = re.sub(r"\s+", " ", items[0]["t"]).strip()
    return f"[Watcher] {first}" + (f" (+{len(items) - 1} more)" if len(items) > 1 else "")


def build_alert_email_html(items):
    repo = os.environ.get("GITHUB_REPOSITORY", "Alex-Epstein/internship-watcher")
    rows = []
    for it in items:
        body = _TAP_RE.sub("", it.get("b") or "").strip()
        title = escape(it["t"])
        link = f"<a href='{escape(it['u'])}'><b>{title}</b></a>" if it.get("u") else f"<b>{title}</b>"
        rows.append(f"<li style='margin:8px 0'>{link}"
                    + (f"<br><span style='color:#444'>{escape(body)}</span>" if body else "") + "</li>")
    n = len(items)
    return (f"<p>{'This went' if n == 1 else f'These {n} went'} to your phone too "
            "(or into its '+N more' push):</p><ul>" + "".join(rows) + "</ul>"
            "<p style='color:#888;font-size:12px'>Only push-worthy items: top firms, target cycles "
            "(Fall 2027 to Fall 2028, off-cycle included), JD grad window checked where the board "
            "allows. Every open top-firm role, undated ones too, is in "
            f"<a href='https://github.com/{repo}/blob/main/OPEN_ROLES.md'>OPEN_ROLES.md</a>.</p>")


def _email_alerts(state, items, today_iso=""):
    """Email this run's push-worthy queue items (tuples or dicts with t/b/u/k)
    plus any held from a failed send. Inert without the SMTP secrets."""
    import datetime as _dt
    today_iso = today_iso or _dt.date.today().isoformat()
    if not DRY_RUN and not (os.environ.get("SMTP_USERNAME") and os.environ.get("SMTP_PASSWORD")):
        if items:
            print(f"  email: SMTP secrets unset, {len(items)} alert item(s) not emailed")
        return False
    todo, keys = [], set()
    # this run's items first (already in alert_priority order), then any held
    # from a failed send: new first
    for it in [it if isinstance(it, dict) else {"t": it[1], "b": it[2], "u": it[3] or "", "k": it[4]} for it in items] \
            + list((state.get(EMAIL_PENDING) or {}).get("items") or []):
        rec = state.get(it.get("k"))
        if it.get("k") in keys or (isinstance(rec, dict) and rec.get("emailed")):
            continue   # emailed once, never again
        keys.add(it.get("k"))
        todo.append(it)
    if not todo:
        return False
    try:
        ok = send_email(alert_email_subject(todo), build_alert_email_html(todo), preview=ALERT_PREVIEW_FILE)
    except Exception as e:  # noqa: BLE001 -- a failed email must never break the alert run
        print(f"  ! alert email failed: {str(e)[:120]}")
        ok = False
    if not ok:
        if len(todo) > 60:
            print(f"  ! email: {len(todo) - 60} oldest held item(s) dropped (pending cap 60)")
        state[EMAIL_PENDING] = {"items": todo[:60]}
        print(f"  email: {len(todo[:60])} item(s) held for the next run")
        return False
    for it in todo:
        rec = state.get(it.get("k"))
        if isinstance(rec, dict):
            rec["emailed"] = today_iso
    state.pop(EMAIL_PENDING, None)
    return True


DRY_RUN = os.environ.get("DRY_RUN") == "1" or "--dry-run" in sys.argv
PREVIEW_FILE = "digest_preview.html"

# Per-run ledger of every source polled: (name, url, ok, error). Feeds the
# "source health" footer (dead sources) and the feed-failure banner.
POLL_LOG = []
FEED_ERRORS = []
FLAPPING = []      # (name, url, consecutive-change count) muted this run   # (feed name, error) for whole-feed failures (MLH, Devpost...)


def _log_poll(name, url, ok, err=""):
    POLL_LOG.append((name or "", url or "", bool(ok), str(err)[:140]))


def send_email(subject, html, preview=None):
    """Send one HTML email to EMAIL_TO. `preview` (alert emails) also means
    "optional": missing secrets return False instead of failing the run."""
    if DRY_RUN:
        path = preview or PREVIEW_FILE
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"<title>{escape(subject)}</title><body style='font-family:-apple-system,"
                     f"Helvetica,Arial;max-width:860px;margin:24px auto;line-height:1.4'>{html}</body>")
        print(f"DRY RUN: not sending. Subject: {subject!r} -> {path} ({len(html):,} bytes)")
        return True
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or "465")
    user = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    # EMAIL_TO may be a comma/space-separated list so the digest can land in
    # more than one inbox (e.g. school + personal) -- one missed inbox was the
    # #1 "I'm not getting emails" cause.
    to_addrs = [a.strip() for a in re.split(r"[,;\s]+", os.environ.get("EMAIL_TO") or user or "") if a.strip()]

    if not (user and password and to_addrs):
        if preview:
            print("  email: SMTP_USERNAME / SMTP_PASSWORD / EMAIL_TO not set, not sent")
            return False
        print("ERROR: set SMTP_USERNAME, SMTP_PASSWORD, and EMAIL_TO.", file=sys.stderr)
        sys.exit(1)
    to_addr = ", ".join(to_addrs)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to_addr
    msg.attach(MIMEText(html, "html", "utf-8"))
    _smtp_deliver(msg, to_addrs)
    # a count, not the addresses: Actions logs are public and a re-joined
    # EMAIL_TO list may not match the masked secret
    print(f"Email sent to {len(to_addrs)} recipient(s): {subject}")
    return True


def _smtp_deliver(msg, to_addrs):
    """Send through the SMTP_* secrets (Gmail by default), 3 tries."""
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or "465")
    user = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    last = None
    for attempt in range(1, 4):   # Gmail SMTP hiccups are transient; retry before failing the run
        try:
            with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT) as server:
                server.login(user, password)
                server.sendmail(user, to_addrs, msg.as_string())
            return
        except (smtplib.SMTPException, OSError) as e:  # noqa: PERF203
            last = e
            print(f"  ! SMTP attempt {attempt} failed: {e}")
            time.sleep(5 * attempt)
    raise last


# ----------------------------- open-roles report --------------------------- #
OPEN_ROLES_FILE = "OPEN_ROLES.md"


OPEN_ROLES_STAMP = "_Last changed: "
PAGE_CHANGE_DAYS = 7
NEW_DAYS = 3   # OPEN_ROLES.md: first seen under 3 days ago = new; older rows say "open Nd"


def _md(s):
    return (s or "").replace("[", "(").replace("]", ")").replace("|", "/").strip()


# ---- What the user sees first (2026-12-08, revised 2026-12-09) ----
# The user: "prioritize the things that just came out that I need to apply to
# quickly, but also the best ones: NYC, best companies." 2026-12-09: "stick to
# the top and the top of the top, aim high" (tier matters most); "I'd rather
# not do Fall 2027 ... don't prioritize F27 unless it's amazing like Citadel;
# I'd rather jump on Spring 2028"; "def do not prioritize international roles"
# (programs abroad still alert, last). One order for the pushes, Discord, the
# alert email and OPEN_ROLES.md:
#   1. outside the US last (programs: London, Dublin, Hong Kong, Sydney...)
#   2. new (this run for alerts; first seen under NEW_DAYS days for OPEN_ROLES)
#   3. firm tier: tier-1 quant, other quant, top big tech / AI labs, the rest
#   4. Fall 2027 after every other term of the same tier
#   5. location: NYC, then Chicago / SF Bay / Seattle / Boston / London, other
#   6. liked role types first (ML / AI engineer, trading systems, low latency,
#      member of technical staff, forward deployed, quant, SWE)
#   7. cycle: Summer 2028, a bare 2028, Winter / Spring 2028, Fall 2028,
#      off-cycle with no year, Fall 2027, no year
# Display names as _canonical_company() returns them (QUANT_FIRM_NAMES /
# BIG_TECH_NAMES keys), so "Citadel Securities" and "janestreet" map in.
TIER1_QUANT = ("Jane Street", "Citadel", "Hudson River Trading", "Jump Trading", "Two Sigma",
               "D. E. Shaw", "SIG", "Optiver", "IMC", "Five Rings", "Tower Research", "XTX Markets")
TOP_TECH = ("Google", "Meta", "OpenAI", "Anthropic", "NVIDIA", "Apple", "Microsoft", "Amazon",
            "Stripe", "Netflix", "Ramp")
_LOC_HUB_RE = re.compile(
    r"chicago|evanston|san francisco|\bsf\b|bay area|palo alto|menlo park|mountain view|sunnyvale|"
    r"santa clara|san jose|cupertino|redwood city|san mateo|foster city|berkeley|oakland|"
    r"seattle|bellevue|redmond|kirkland|boston|cambridge,? (?:ma\b|massachusetts)|somerville|london", re.I)
# A title that names a place abroad ("QT Connect 2027 - EU/UK" sits on a New
# York board; "LDN SEE 2027", "HKG FTTP") is abroad unless it also names the US.
_INTL_TITLE_RE = re.compile(
    r"\b(?:emea|eu|uk|europe|european|london|ldn|dublin|amsterdam|paris|zurich|hong kong|hkg|sydney|syd|"
    r"singapore|sgp|apac|anz|asia|australia|tokyo|india|mumbai|shanghai)\b", re.I)
_US_TITLE_RE = re.compile(r"\b(?:US|USA|U\.S\.)\b|(?i:\b(?:united states|new york|nyc|chicago|americas?|north america)\b)")
_LIKED_ROLE_RE = re.compile(
    r"\b(?:machine learning|ml|ai|artificial intelligence|llm)\s+(?:engineer|research)|"
    r"trading systems?|low[- ]latency|member of (?:the )?technical staff|\bmts\b|forward[- ]deployed|"
    r"\bquant|software (?:engineer|developer|development)|\bswe\b|\bsde\b", re.I)


def firm_tier(company):
    """0 tier-1 quant, 1 other quant, 2 top big tech / AI lab, 3 the rest."""
    c = _canonical_company(company)
    if c in TIER1_QUANT:
        return 0
    if _is_quant_firm(c) or _is_quant_firm(company):
        return 1
    return 2 if c in TOP_TECH else 3


def intl_rank(job):
    """1 when the item is outside the US: its location names no US place, or
    its title names a place abroad and not the US. Roles are US-only already
    (the US gate), so in practice this ranks programs abroad last."""
    title = job.get("title") or ""
    if _INTL_TITLE_RE.search(title) and not _US_TITLE_RE.search(title):
        return 1
    return 0 if _is_us_location(job.get("location")) else 1


FALL27_UNTIL = "2027-09-01"   # before this, an undated "Fall" internship is the Fall 2027 one


def fall27_rank(job, today=None):
    """1 for a Fall 2027 role (it pushes only where fall27_pushes says): a "Fall 2027"
    term, a co-op's bare "2027" (Winter / Spring 2027 are not targets), or,
    before FALL27_UNTIL, an off-cycle role with no year whose title says Fall
    / Autumn and no other season."""
    import datetime as _dt
    term = (job.get("_term") or "").strip().lower()
    if term in ("fall 2027", "2027"):
        return 1
    title = job.get("title") or ""
    if (not term and job.get("_cycle") == "offcycle" and re.search(r"\b(?:fall|autumn)\b", title, re.I)
            and not re.search(r"\b(?:spring|winter|summer)\b", title, re.I)):
        return 1 if (today or _dt.date.today()) < _dt.date.fromisoformat(FALL27_UNTIL) else 0
    return 0


# Fall 2027 roles push (2026-12-09, revised): tier-1 quant anywhere; any other
# top firm when the role is in NYC, Chicago, California or another hub city
# (Seattle, Boston), or the location is blank. The user: "I would def take a
# tier 2-3 quant or amazing big tech one for fall ... don't let ANYTHING slip
# under the radar unless it's REALLY bad like ... bad pay in Iowa."
_F27_LOC_RE = re.compile(
    r"california|,\s*CA\b|los angeles|santa monica|culver city|el segundo|pasadena|irvine|san diego|la jolla",
    re.I)
F27_RULE = 2   # bump when the Fall 2027 push rule changes: held records are decided again


def fall27_pushes(job, company=None):
    """True when a Fall 2027 role should push (see _F27_LOC_RE). Pure."""
    comp = company if company is not None else (job.get("company") or "")
    if firm_tier(comp) == 0:
        return True
    loc = (job.get("location") or "").strip()
    if not loc or loc.lower() in ("n/a", "tbd", "multiple locations", "various"):
        return True
    return bool(NYC_RE.search(loc) or _LOC_HUB_RE.search(loc) or _F27_LOC_RE.search(loc))


def role_rank(title):
    """0 for the role types the user likes most, 1 otherwise."""
    return 0 if _LIKED_ROLE_RE.search(title or "") else 1


def loc_rank(location):
    """0 NYC anywhere in the list, 1 Chicago / SF Bay / Seattle / Boston / London, 2 other."""
    loc = location or ""
    if NYC_RE.search(loc):
        return 0
    return 1 if _LOC_HUB_RE.search(loc) else 2


def cycle_rank(job):
    """0 Summer 2028, 1 a bare "2028" (usually that summer), 2 Winter / Spring
    2028, 3 Fall 2028 (or a fitting grad window with no term named), 4
    off-cycle wording with no year, 5 Fall 2027 (a co-op's bare 2027 too),
    6 no year posted."""
    term = (job.get("_term") or "").strip().lower()
    kind = job.get("_cycle")
    if term == "summer 2028":
        return 0
    if term == "2028":
        return 1
    if term in ("winter 2028", "spring 2028"):
        return 2
    if term in ("fall 2027", "2027"):
        return 5
    if kind == "dated":
        return 3
    return 4 if kind == "offcycle" else 6


def alert_priority(job, is_new=True, company=None):
    """Sort key (lower first): abroad last, new, firm tier, location, liked
    role type, cycle. Pure. Fall 2027 no longer drops within a tier (it did
    2026-12-09 morning only; the user changed his mind the same day): it ranks
    after the 2028 terms only through cycle_rank."""
    comp = company if company is not None else (job.get("company") or "")
    return (intl_rank(job), 0 if is_new else 1, firm_tier(comp),
            loc_rank(job.get("location")), role_rank(job.get("title")), cycle_rank(job))


# run_alerts: queue items with no ranking entry (pages, hackathons, trackers)
PRIO_DEFAULT = (0, 0, 3, 2, 1, 6)


def _days_old(iso, today):
    import datetime as _dt
    try:
        return (today - _dt.date.fromisoformat((iso or "")[:10])).days
    except ValueError:
        return None


def open_since(roles, state, today, programs=None):
    """{role key or program url: (ISO date the watcher first saw it, before)}.
    Roles: the `seen` stamp on alert::role::<key>; programs: on
    alert::prog::<url> (stamped since 2026-12-08; an older record has none and
    maps to ""). `before` is True for a record written by a silent baseline
    (the watcher's first run, or a newly added board): the role was already
    open by that date, so it is never "new". Not recorded yet means first seen
    now (the hourly sweep writes OPEN_ROLES.md before run_alerts records new
    roles), so today."""
    state, t = state or {}, today.isoformat()
    out = {}

    def look(key):
        rec = state.get(key)
        if not isinstance(rec, dict):
            return (t, False)
        return (rec.get("seen") or "", bool(rec.get("baseline")))
    for j in roles or []:
        out[_role_key(j)] = look(f"alert::role::{_role_key(j)}")
    for p in programs or []:
        u = (p.get("url") or "").lower()
        out[u] = look(f"alert::prog::{u}")
    return out


def _since_cell(since, today):
    """'2026-12-08 **new**' under NEW_DAYS days, '2026-12-03 (open 5d)' after;
    a baseline record reads 'by 2026-12-07' / 'by 2026-12-03 (open 5d+)'."""
    iso, before = since if isinstance(since, tuple) else (since, False)
    age = _days_old(iso, today) if iso else None
    if age is None:
        return "-"
    if before:
        return f"by {iso}" + (f" (open {age}d+)" if age >= NEW_DAYS else "")
    return f"{iso} **new**" if age < NEW_DAYS else f"{iso} (open {age}d)"


def open_roles_roles(roles, filters):
    """The roles OPEN_ROLES.md may list (pure). Defends the file against
    anything upstream lets through (2026-12-07: it showed pagewatch "Page
    changed" notices as roles, under "Quant SPA:" headings, plus Summer-2027
    "2027" interns that predate the target-cycle gate):
      - pagewatch / bypass items are never roles (they get their own section);
      - top firms only (quant + big tech), by the display company;
      - target cycle only: a role the gate never tagged is run through it now.
    Every drop is counted (gotcha #2)."""
    out = []
    for j in roles or []:
        if j.get("pagewatch") or j.get("bypass_filters"):
            continue
        comp = _canonical_company(_display_company(j))
        if _excluded_job(j, "", filters):
            continue
        if not _is_top_firm(comp):
            _drop("open-roles:not-top-firm", f"{comp}: {j.get('title', '')}")
            continue
        if filters.get("target_cycle_only") and not j.get("_cycle"):
            j = dict(j)
            if not _is_target_cycle(j, filters):
                continue
        out.append(dict(j, _display=comp))
    out = _dedup_prefer_dated(out)
    # Same role seen through a tracker (dated) and a board (no year): show it
    # once, under its term.
    dated = {(j["_display"], (j.get("title") or "").strip().lower()) for j in out if j.get("_cycle") == "dated"}
    return [j for j in out if j.get("_cycle") == "dated"
            or (j["_display"], (j.get("title") or "").strip().lower()) not in dated]


def _recent_page_changes(state, today, days=PAGE_CHANGE_DAYS):
    """Watched top-firm pages whose fingerprint changed in the last `days` days
    (the hourly sweep stamps `changed` on the new key; see _mark_page_changes)."""
    import datetime as _dt
    out = []
    for k, v in (state or {}).items():
        if not k.startswith(PW_PREFIX) or not isinstance(v, dict) or not v.get("changed"):
            continue
        try:
            age = (today - _dt.date.fromisoformat(v["changed"])).days
        except ValueError:
            continue
        if 0 <= age < days:
            out.append({"name": v.get("page") or _pw_url(k), "url": v.get("url") or _pw_url(k),
                        "changed": v["changed"]})
    return sorted(out, key=lambda p: (p["changed"], p["name"].lower()), reverse=True)


def _mark_page_changes(current, seen, new_seen, today_iso):
    """Stamp `changed` on pagewatch keys whose page had a DIFFERENT fingerprint
    before (a first-ever fingerprint is a baseline, not a change). Mutates
    new_seen; returns the number stamped."""
    old_urls = {_pw_url(k) for k in seen if k.startswith(PW_PREFIX)}
    n = 0
    for gkey, rec in current.items():
        j = rec["job"]
        if not j.get("pagewatch") or gkey in seen:
            continue
        if _pw_url(gkey) in old_urls:
            new_seen[gkey] = dict(new_seen.get(gkey) or {}, changed=today_iso,
                                  page=_canonical_company(rec["src"]))
            n += 1
    return n


def render_open_roles(roles, programs=None, pages=None, stamp="", since=None, today=None):
    """OPEN_ROLES.md body (pure). `roles` must already be open_roles_roles()
    output; `since` maps a role key / program url to the ISO date the watcher
    first saw it (open_since()). Layout, most actionable first: confirmed
    target-cycle roles, off-cycle roles with no year, programs (separate, not
    internships), roles with no year posted, then watched pages that changed.
    Each section is one table in alert_priority() order (new, firm tier,
    location, cycle); a row first seen NEW_DAYS+ days ago says "open Nd"."""
    import datetime as _dt
    programs, pages = programs or [], pages or []
    # values are (iso, before) from open_since(); a bare ISO string also works
    since = {k: (v if isinstance(v, tuple) else (v or "", False)) for k, v in (since or {}).items()}
    today = today or _dt.date.today()

    def is_new(since):
        iso, before = since
        age = _days_old(iso, today) if iso else None
        return not before and age is not None and age < NEW_DAYS

    def role_rows(items):
        # collapse same-title postings across cities, but never across terms
        groups, order = {}, []
        for j in items:
            g = (j["_display"], (j.get("_term") or "").lower(), (j.get("title") or "").strip().lower())
            if g not in groups:
                groups[g] = []
                order.append(g)
            groups[g].append(j)
        rows = []
        for g in order:
            js = groups[g]
            # the group's earliest sighting; a tie between a baseline record and a
            # live one counts as the baseline ("already open by then")
            dates = sorted((d[0], not d[1]) for d in (since.get(_role_key(j), ("", False)) for j in js) if d[0])
            first = (dates[0][0], not dates[0][1]) if dates else ("", False)
            best = min(js, key=lambda j: alert_priority(j, is_new(first), j["_display"]))
            locs = []
            for j in [best] + js:   # the linked (best-ranked) posting's city first
                loc = (j.get("location") or "").strip()
                if loc and loc not in locs:
                    locs.append(loc)
            # rank on every city, not the 3 the cell shows (NYC may be 4th)
            key = alert_priority(dict(best, location=" · ".join(locs)), is_new(first), best["_display"])
            loc = " · ".join(locs[:3]) + (f" +{len(locs) - 3} more" if len(locs) > 3 else "")
            rows.append((key, best["_display"].lower(), (best.get("title") or "").lower(), best, loc, first))
        rows.sort(key=lambda r: r[:3])
        if not rows:
            return []
        out = ["| Firm | Role | Term | Location | Open since |", "|---|---|---|---|---|"]
        for _, _, _, j, loc, first in rows:
            term = j.get("_term") or ("off-cycle" if j.get("_cycle") == "offcycle" else "-")
            out.append(f"| {_md(j['_display'])} | [{_md(j.get('title'))}]({j.get('url', '')}) | {_md(term)} "
                       f"| {_md(loc) or '-'} | {_since_cell(first, today)} |")
        return out + [""]

    dated = [j for j in roles if j.get("_cycle") == "dated"]
    offc = [j for j in roles if j.get("_cycle") == "offcycle"]
    undated = [j for j in roles if j.get("_cycle") not in ("dated", "offcycle")]
    lines = [
        "# Open roles right now",
        "",
        "Top quant firms and big tech only, Fall 2027 through Fall 2028 cycles, US. "
        "Auto-generated by the watcher; do not hand-edit.",
        "",
        f"Order: anything outside the US last; **new** first (first seen under {NEW_DAYS} days ago); then "
        "tier-1 quant, other quant, top big tech / AI labs, the rest; Fall 2027 after the other terms of "
        "the same tier; NYC first, then Chicago / SF Bay / Seattle / Boston / London; ML / AI, trading "
        "systems, quant and SWE roles first; Summer 2028, then Winter / Spring 2028, then Fall 2028. "
        "Fall 2027 roles below tier-1 quant are listed here but don't push. "
        "\"Open since\" is the day the watcher first saw the role; "
        "\"by\" means it was already open when the watcher started tracking it.",
        "",
        f"{OPEN_ROLES_STAMP}{stamp}. {len(roles)} role(s): {len(dated)} with a target term, "
        f"{len(offc)} off-cycle with no year, {len(undated)} with no year posted. "
        f"{len(programs)} program(s)._",
        "",
        f"## Roles with a target term ({len(dated)})",
        "",
    ]
    lines += role_rows(dated) or ["_None open right now._", ""]
    if offc:
        lines += [f"## Off-cycle or co-op roles, no year posted ({len(offc)})", ""] + role_rows(offc)
    lines += [f"## Programs and events on firm job boards ({len(programs)})", "",
              "_Not internships: insight days, discovery programs, invitationals. "
              "These fill in days._", ""]
    if programs:
        rows = []
        for pr in programs:
            comp = _canonical_company(pr.get("company"))
            first = since.get((pr.get("url") or "").lower(), ("", False))
            rows.append((alert_priority(pr, is_new(first), comp), comp.lower(), (pr.get("title") or "").lower(),
                         pr, comp, first))
        rows.sort(key=lambda r: r[:3])
        lines += ["| Firm | Program | Location | Open since |", "|---|---|---|---|"]
        for _, _, _, pr, comp, first in rows:
            lines.append(f"| {_md(comp)} | [{_md(pr.get('title'))}]({pr.get('url', '')}) "
                         f"| {_md(pr.get('location')) or '-'} | {_since_cell(first, today)} |")
        lines.append("")
    else:
        lines += ["_None open right now._", ""]
    if undated:
        lines += [f"## No year posted ({len(undated)})", "",
                  "_Usually the Summer 2027 cycle until about June 2027; listed so nothing "
                  "is missed. These don't buzz your phone yet._", ""] + role_rows(undated)
    if pages:
        lines += [f"## Watched pages that changed (last {PAGE_CHANGE_DAYS} days)", "",
                  "_A careers page's text changed. Not a role; worth a quick look._", ""]
        lines += [f"- [{_md(p['name'])}]({p['url']}): changed {p['changed']}" for p in pages] + [""]
    return "\n".join(lines)


def write_open_roles(roles, filters, programs=None, pages=None, path=None, state=None):
    """Regenerate OPEN_ROLES.md from gated roles. Rewritten only when the
    content changed (the alert poll runs every few minutes; a stamp-only
    change would commit every run). `state` (seen_jobs) supplies each row's
    first-seen date. Returns True when written."""
    import datetime as _dt
    path = path or OPEN_ROLES_FILE
    kept = open_roles_roles(roles, filters)
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    today = _dt.date.today()
    body = render_open_roles(kept, programs, pages, stamp, since=open_since(kept, state, today, programs), today=today)

    def strip_stamp(text):
        return "\n".join(ln for ln in text.splitlines() if not ln.startswith(OPEN_ROLES_STAMP)).strip()
    try:
        with open(path, encoding="utf-8") as fh:
            if strip_stamp(fh.read()) == strip_stamp(body):
                print(f"{path} unchanged ({len(kept)} role(s)).")
                return False
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body.rstrip("\n") + "\n")
    print(f"{path} written: {len(kept)} role(s), {len(programs or [])} program(s), "
          f"{len(pages or [])} changed page(s).")
    return True


def _open_roles_path():
    """OPEN_ROLES.md normally; in DRY_RUN only when OPEN_ROLES_PATH names a
    scratch file (a dry run must not touch committed files)."""
    p = os.environ.get("OPEN_ROLES_PATH")
    return p or (None if DRY_RUN else OPEN_ROLES_FILE)


# ----------------------------- top picks ----------------------------------- #
TOP_PICKS_FILE = "TOP_PICKS.md"

# Cities Alex actually wants. Whitelist, so anything not listed (India, China,
# SE Asia, LatAm, etc.) is excluded automatically.
GOOD_LOC_RE = re.compile(
    # --- United States (cities) ---
    r"new york|nyc|manhattan|brooklyn|"
    r"san francisco|sf|bay area|palo alto|menlo|mountain view|sunnyvale|"
    r"santa clara|san jose|redwood|cupertino|"
    r"boston|cambridge, ma|somerville|"
    r"chicago|evanston|"
    r"austin|dallas|houston|"
    r"seattle|bellevue|redmond|kirkland|"
    r"los angeles|santa monica|el segundo|pasadena|culver city|"
    r"miami|tampa|jupiter, fl|west palm|"
    r"philadelphia|bala cynwyd|"
    r"san diego|la jolla|"
    r"washington|arlington|mclean|reston|chantilly|bethesda|d\.c\.|dc|"
    r"atlanta|denver|boulder|stamford|greenwich|"
    r"remote - us|remote, us|remote \(us|us remote|remote-us|united states|usa|"
    # --- Western Europe (cities + countries) ---
    r"dublin|ireland|london|united kingdom|uk|england|"
    r"amsterdam|netherlands|rotterdam|"
    r"zurich|geneva|switzerland|"
    r"paris|france|frankfurt|munich|berlin|germany|"
    r"madrid|barcelona|spain|milan|rome|italy|"
    r"stockholm|sweden|copenhagen|denmark|oslo|norway|helsinki|finland|"
    r"brussels|belgium|vienna|austria|luxembourg|lisbon|portugal|dublin|"
    r"sydney|melbourne|australia|brazil|sao paulo|"
    # --- US state-code fallback (last resort) ---
    r"(ny|ca|ma|il|tx|wa|fl|pa|va|md|ga|co|ct|nj|az|nc|oh|mi|mn|or)",
    re.I,
)
BAD_LOC_RE = re.compile(
    r"india|china|bangalore|hyderabad|pune|mumbai|delhi|chennai|gurgaon|noida|"
    r"shanghai|beijing|shenzhen|guangzhou|suzhou|hangzhou|wuhan|xiamen|hefei|"
    r"chengdu|zhongshan|malaysia|penang|kuala lumpur|philippines|manila|"
    r"vietnam|hanoi|ho chi minh|indonesia|jakarta|thailand|bangkok|taiwan|"
    r"taipei|hsinchu|tainan|korea|seoul|japan|tokyo|brazil|sao paulo|mexico|"
    r"guadalajara|monterrey|poland|krakow|warsaw|romania|bucharest|bulgaria|"
    r"sofia|egypt|cairo|turkey|israel|argentina|cordoba|belarus|minsk|"
    r"sri lanka|africa|dubai|riyadh|saudi|new zealand|auckland|australia|"
    r"sydney|melbourne|canada|toronto|vancouver|ottawa|montreal|"
    r"singapore|hong kong",
    re.I,
)

# US-ONLY gate (Alex, 2026-07-22): he wants US roles only for now. NON_US_RE
# names places that are clearly outside the US -- everything in BAD_LOC_RE plus
# Western Europe (which used to be allowed). US_LOC_RE is a positive US matcher
# used only to rescue a co-listed role ("London / New York"). A role is dropped
# only when its location clearly names a non-US place AND names no US place --
# empty/ambiguous locations are KEPT so US roles are never silently dropped.
NON_US_RE = re.compile(
    r"\bindia\b|china|bangalore|hyderabad|pune|mumbai|delhi|chennai|gurgaon|"
    r"noida|shanghai|beijing|shenzhen|guangzhou|suzhou|hangzhou|wuhan|xiamen|"
    r"hefei|chengdu|zhongshan|malaysia|penang|kuala lumpur|philippines|manila|"
    r"vietnam|hanoi|ho chi minh|indonesia|jakarta|thailand|bangkok|taiwan|"
    r"taipei|hsinchu|tainan|korea|seoul|japan|tokyo|brazil|sao paulo|"
    r"(?<!new )mexico|guadalajara|monterrey|queretaro|poland|krakow|warsaw|"
    r"romania|bucharest|bulgaria|sofia|egypt|cairo|turkey|israel|argentina|"
    r"cordoba|belarus|minsk|sri lanka|africa|dubai|riyadh|saudi|new zealand|"
    r"auckland|australia|sydney|melbourne|canada|toronto|vancouver|ottawa|"
    r"montreal|ontario|quebec|alberta|manitoba|saskatchewan|\bcad\b|"
    r"singapore|hong kong|"
    # Western Europe -- previously allowed, now excluded (US-only)
    r"united kingdom|england|scotland|wales|\buk\b|london|dublin|ireland|"
    r"amsterdam|netherlands|rotterdam|the hague|zurich|geneva, |switzerland|"
    r"paris|france|frankfurt|munich|berlin|hamburg|germany|"
    r"madrid|barcelona|spain|milan|rome|italy|"
    r"stockholm|sweden|copenhagen|denmark|oslo|norway|helsinki|finland|"
    r"brussels|belgium|vienna|austria|luxembourg|lisbon|portugal|"
    r"\beurope\b|\bemea\b|\bapac\b|\blatam\b|"
    # 2026-12-07: gaps that let "Belgrade, Serbia" (Databricks) and Uber's
    # Chile / Colombia interns through. No bare city names that are also US
    # towns (Lima OH, Athens GA, Panama City FL).
    r"chile\b|colombia|bogot[aá]|medell[ií]n|\bperu\b|ecuador|uruguay|costa rica|guatemala|"
    r"serbia|belgrade|croatia|zagreb|slovenia|slovakia|czech|prague|hungary|budapest|greece|cyprus|"
    r"ukraine|kyiv|\bkiev\b|lithuania|vilnius|latvia|\briga\b|estonia|tallinn|"
    r"nigeria|lagos|kenya|nairobi|ghana|morocco|pakistan|karachi|lahore|bangladesh|dhaka|nepal|"
    r"qatar|\bdoha\b|\buae\b|abu dhabi|bahrain|kuwait|"
    # 2026-12-08: NVIDIA's "Software Engineering Intern (2 Locations)" was Yerevan
    r"armenia|yerevan|kazakhstan|almaty|azerbaijan|\bbaku\b",
    re.I,
)
US_LOC_RE = re.compile(
    r"new york|nyc|manhattan|brooklyn|new jersey|jersey city|"
    r"san francisco|\bsf\b|bay area|palo alto|menlo|mountain view|sunnyvale|"
    r"santa clara|san jose|redwood|cupertino|"
    r"boston|cambridge, ma|somerville|chicago|evanston|"
    r"austin|dallas|houston|seattle|bellevue|redmond|kirkland|"
    r"los angeles|santa monica|el segundo|pasadena|culver city|"
    r"miami|tampa|west palm|jupiter, fl|philadelphia|bala cynwyd|radnor|"
    r"san diego|la jolla|new mexico|albuquerque|santa fe|"
    r"washington|arlington|mclean|reston|chantilly|bethesda|d\.c\.|"
    r"atlanta|denver|boulder|stamford|greenwich|"
    r"united states|\busa\b|u\.s\.|remote - us|remote us|us remote|remote, us|"
    # A state code counts only in capitals after a comma or space and not
    # followed by another capitalized word: "Beijing OR Shanghai" (WorldQuant,
    # 2026-12-09) read "OR" as Oregon under the old case-blind match.
    r"(?-i:(?:,\s*|\s)(?:NY|CA|MA|IL|TX|WA|FL|PA|VA|MD|GA|CO|CT|NJ|AZ|NC|OH|MI|MN|OR|NM|DC)\b(?!\s+[A-Z][a-z]))",
    re.I,
)


def _is_us_location(loc):
    """True unless the location clearly names a non-US place with no US co-listing.
    Empty/unknown locations return True (kept) to avoid silent US drops."""
    s = (loc or "").strip()
    if not s:
        return True
    return not (NON_US_RE.search(s) and not US_LOC_RE.search(s))


# Roles he wants: quant + SWE + ML/AI. Not hardware/mech/test/validation.
WANT_RE = re.compile(
    r"quant|trading|trader|software eng|software dev|swe\b|backend|back-end|"
    r"full.?stack|infrastructure|platform|systems eng|distributed|devops|sre\b|"
    r"site reliability|machine learning|deep learning|\bml\b|\bai\b|artificial "
    r"intelligence|computer vision|\bcv\b|\bnlp\b|\bllm\b|research eng|"
    r"applied scien|research scien|data eng|data scien|algorithm|forward deployed",
    re.I,
)
SKIP_RE = re.compile(
    r"hardware|mechanical|electrical|\bfpga\b|asic|analog|circuit|rf eng|"
    r"manufactur|process eng|quality|test eng|validation|verification|"
    r"industrial|chemical|materials|thermal|packaging|supply chain|"
    r"technician|field eng|sales|marketing|business|recruit|hr\b|people ops",
    re.I,
)
SWEET_SPOT = [
    "transmarket", "akuna", "virtu", "gts", "old mission", "wolverine",
    "belvedere", "geneva", "peak6", "group one", "allston", "3red",
    "dv trading", "chicago trading", "ctc", "voloridge", "schonfeld",
    "exoduspoint", "voleon", "worldquant", "weiss", "flow traders", "ice ",
    "intercontinental", "walleye", "capula", "arrowstreet", "aquatic",
]
ELITE = [
    "jane street", "hudson river", "hrt", "citadel", "imc", "optiver",
    "two sigma", "jump trading", "drw", "point72", "cubist", "susquehanna",
    "sig ", "tower research", "five rings", "xtx", "radix", "pdt", "headlands",
    "d. e. shaw", "d.e. shaw", "deshaw",
]


EXCLUDE_FIRMS = [
    # hidden from TOP_PICKS entirely (2026-07-22 setting; unused in target-cycle mode)
    "flow traders", "flowtraders", "intercontinental", " ice", "virtu", "walleye",
    "gsa capital", "gsa", "tower research", "tower-research", "towerresearch",
    "d. e. shaw", "d.e. shaw", "deshaw", "drw", "hudson river", "hrt",
    "jane street", "jump trading", "jump", "point72", "cubist", "akuna",
    "aquatic", "chicago trading", "ctc", "ctccampus", "old mission", "oldmission",
    "transmarket", "blackedge", "imc", "optiver", "five rings", "fivering",
    "citadel", "two sigma", "arrowstreet", "voloridge", "capula", "palantir",
    "seven research", "sevenresearch", "scale ai", "schonfeld",
    "scm", "stevens capital",
]


def _excluded(company):
    c = (company or "").lower()
    return any(x in c for x in EXCLUDE_FIRMS)


def _tier(company):
    c = (company or "").lower()
    if any(s in c for s in SWEET_SPOT):
        return 0
    if any(e in c for e in ELITE):
        return 2
    return 1


NYC_RE = re.compile(r"new york|nyc|manhattan|brooklyn|\bny\b", re.I)
CHI_RE = re.compile(r"chicago|evanston|\bil\b", re.I)
QUANT_RE = re.compile(
    r"quant|trading|trader|market mak|systematic|volatility|options|"
    r"alpha|signal|execution|low.?latency|derivativ", re.I)


def _bucket(comp, title, loc):
    """Priority: NYC-quant first, Chicago-quant second, then the rest.
    Lower number = higher on the list."""
    is_quant = bool(QUANT_RE.search(title) or _tier(comp) in (0, 2))
    if is_quant and NYC_RE.search(loc):
        return 0  # 🗽 NYC quant — top priority
    if NYC_RE.search(loc):
        return 1  # 🗽 any NYC role
    if is_quant and CHI_RE.search(loc):
        return 2  # 🌆 Chicago quant
    if is_quant:
        return 3  # quant elsewhere (other US / EU)
    return 4      # non-quant SWE/ML in target cities


DEAD_URLS = {"https://careers.ice.com/jobs/12830"}


def write_top_picks(current, filters=None):
    """Curated subset of OPEN_ROLES: quant/SWE/ML only, target cities only.
    Ranked NYC-quant first, Chicago-quant second (the user's stated criteria),
    then quant-elsewhere, then non-quant. Regenerated every full sweep."""
    picks = []
    for rec in current.values():
        j = rec["job"]
        if j.get("pagewatch") or j.get("bypass_filters"):
            continue   # "Page changed" notices are not roles (OPEN_ROLES lists them separately)
        title = j.get("title", "")
        loc = j.get("location", "") or ""
        comp = _canonical_company(j.get("company") or rec["src"])
        if not WANT_RE.search(title) or SKIP_RE.search(title):
            continue
        if any(d in (j.get('url','')) for d in DEAD_URLS):
            continue
        # EXCLUDE_FIRMS hides some firms (a 2027-cycle setting) -- but in
        # Fall-2027 / 2028-cycle mode those same top firms are the target again.
        f_ = filters or {}
        if not (f_.get("fall_2027_only") or f_.get("target_cycle_only")) and _excluded(comp):
            continue
        if BAD_LOC_RE.search(loc) and not GOOD_LOC_RE.search(loc):
            continue
        if loc and not GOOD_LOC_RE.search(loc):
            continue
        picks.append((_bucket(comp, title, loc), _tier(comp), comp.lower(),
                      title, comp, loc, j.get("url", ""), bool(j.get("clearance"))))
    # sort: bucket, then sweet-spot before elite within a bucket, then name
    picks.sort(key=lambda p: (p[0], p[1], p[2], p[3]))

    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    lines = [
        "# Top picks (auto-generated)",
        "",
        f"_Quant / SWE / ML roles in target cities. {len(picks)} of "
        f"{len(current)} open roles. Rebuilt every sweep: {stamp}._",
        "",
        "Ranked: NYC quant first, Chicago quant second, "
        "then quant elsewhere, then other SWE/ML. Within each, sweet-spot "
        "firms before elite.",
        "",
    ]
    headers = {0: "## 🗽 NYC QUANT — apply first",
               1: "## 🗽 NYC (any role)",
               2: "## 🌆 CHICAGO QUANT",
               3: "## Quant elsewhere (other US / Europe)",
               4: "## Other SWE / ML in target cities"}
    seen_b = None
    for b, tier, _, title, comp, loc, url, clr in picks:
        if b != seen_b:
            lines += ["", headers[b], ""]
            seen_b = b
        flag = " 🇺🇸" if clr else ""
        tg = " ⚡elite" if tier == 2 else ""
        t = title.replace("[", "(").replace("]", ")")
        c = comp.replace("[", "(").replace("]", ")")
        lines.append(f"- [{c} — {t}]({url}){flag}{tg}" + (f" — {loc}" if loc else ""))

    with open(TOP_PICKS_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"{TOP_PICKS_FILE} written: {len(picks)} pick(s).")


# ----------------------------- weekly digest -------------------------------- #
# Sources that belong in the Sunday digest: competitions, events, programs,
# scholarships, hackathons, research/abroad. Company job boards ("Quant SPA",
# "Page", "Firm SPA") are internship-hunting and stay OUT: the hourly sweep
# owns roles, so the digest is about "reaching new heights", not roles.
DIGEST_PREFIXES = (
    "competition", "hackathon", "scholarship", "fellowship", "abroad",
    "program", "natsec", "lab", "gt", "conference", "grant", "event", "rss",
)


def _is_digest_source(firm):
    """Explicit `digest: true/false` in config wins; otherwise fall back to the
    name prefix so newly-added Competition:/Hackathon:/... entries opt in
    automatically."""
    if "digest" in firm:
        return bool(firm["digest"])
    name = (firm.get("name") or "").strip().lower()
    return name.split(":")[0].strip().rstrip("s") in {
        p.rstrip("s") for p in DIGEST_PREFIXES}


def run_digest_sweep(config, seen):
    """Poll ONLY the competition/event/program sources and report what changed
    since last week. Returns (changed_items, updated_seen_state).

    A source's first-ever sighting is recorded silently -- otherwise the first
    digest would scream that all ~60 sources are 'new'."""
    sources = [f for f in config.get("firms", [])
               if f.get("enabled", True) and _is_digest_source(f)]
    print(f"Digest sweep: polling {len(sources)} competition/program source(s)")
    changed, new_seen = [], dict(seen)
    # Only URLs we've already fingerprinted can be judged "changed". A URL
    # present only under the OLD url-only key has no recorded content hash, so
    # its first fingerprint is a silent baseline -- otherwise the first run
    # after this change would report every source as new.
    fingerprinted = {_pw_url(k) for k in seen if k.startswith(PW_PREFIX)}

    def poll(firm):
        """Fetch one source. Returns (firm, items) -- never raises."""
        fetcher = FETCHERS.get(firm.get("ats"))
        if not fetcher:
            print(f"  - {firm.get('name','?')}: unknown ats")
            return firm, []
        try:
            items = fetcher(firm)
            _log_poll(firm.get("name"), firm.get("url"), True)
            return firm, items
        except Exception as e:  # noqa: BLE001 -- one dead page must not kill the digest
            print(f"  x {firm.get('name','?')} skipped: {e}")
            _log_poll(firm.get("name"), firm.get("url"), False, e)
            return firm, []

    # Parallel: ~100 pages sequentially takes many minutes (same reason
    # autodiscover is threaded -- see gotcha #3 in CLAUDE.md).
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(poll, sources))

    discovered = []
    for firm, items in results:
        # RSS feeds: the first time we ever read a feed, record its items
        # silently (baseline). After that, unseen items are discoveries.
        if firm.get("ats") == "rss":
            marker = f"rssfeed::{(firm.get('url') or '').strip().lower()}"
            first_time = marker not in new_seen
            new_seen.setdefault(marker, {"title": firm.get("name", ""), "url": firm.get("url", "")})
            for j in items:
                key = f"rss::{j['id']}"
                if key in new_seen:
                    continue
                new_seen[key] = {"title": j.get("title", ""), "url": j.get("url", "")}
                if not first_time:
                    discovered.append({"feed": firm.get("name", ""), "title": j.get("title", ""),
                                       "url": j.get("url", ""), "summary": j.get("content", "")})
            continue
        for j in items:
            url = (j.get("url") or "").strip().lower()
            key = (_pw_key(url, j["id"]) if j.get("pagewatch")
                   else (url or f"{firm.get('name')}:{j['id']}"))
            if key in new_seen:
                if j.get("pagewatch"):
                    new_seen.pop(f"pwflap::{url}", None)   # stable this run -> reset flap count
                continue
            # Known fingerprint that moved => a real change worth emailing --
            # unless this page changes EVERY run (countdown timers, random
            # carousels): track consecutive changes and mute at 3+.
            if url in fingerprinted:
                fk = f"pwflap::{url}"
                flap = int((new_seen.get(fk) or {}).get("n", 0)) + 1
                new_seen[fk] = {"n": flap, "title": firm.get("name", "")}
                if flap >= 3:
                    FLAPPING.append((firm.get("name", ""), firm.get("url", ""), flap))
                else:
                    changed.append({
                        "name": firm.get("name", "") or j.get("company", ""),
                        "url": firm.get("url") or j.get("url", ""),
                        "title": j.get("title", ""),
                    })
            new_seen[key] = {"title": j.get("title", ""), "url": j.get("url", "")}

    print(f"Digest sweep: {len(changed)} page(s) changed, {len(discovered)} new feed item(s).")
    return changed, discovered, new_seen


# Programs/events that firms post AS JOB LISTINGS on their ATS boards (Five
# Rings "LINK 2027: Software Development Intensive Program", Jane Street
# INSIGHT, SIG Discovery Day reqs...). These have no "intern" in the title and
# aren't a hiring cycle, so the hourly sweep drops them and the digest's
# pagewatch/RSS paths never see boards. This path closes that gap.
PROGRAM_TITLE_RE = re.compile(
    r"\bLINK\b|intensive|program(?!mer)|invitational|summit|discovery|insight|futurefocus|kickstarter|"
    r"launchpad|challenge|competition|datathon|hackathon|workshop|bootcamp|"
    r"boot camp|fellowship|scholarship|academy|trek|externship|case study|"
    r"experience day|open day|immersion|\bweek\b|\bday\b|symposium|trading game|"
    r"\bexplore\b|\bdiscover\b|\bpreview\b|sneak peek|early (?:engagement|access|insight)",  # Explore HRT (gh 8447676) was missed 12/11
    re.I)
# Staff-role words: a title with any of these is a job for an employee, not a
# student program, even if it says "Program"/"Insights" ("Programs Lead",
# "Software Engineer, Insights", "Program Coordinator").
PROGRAM_EXCLUDE_RE = re.compile(
    r"experienced|lateral|full[- ]?time|campus full|recent graduate|senior|"
    r"\bphd\b|manager|director|head of|\blead\b|leader|specialist|coordinator|"
    r"instructor|\banalyst\b|\bengineer\b|economist|operations|compliance|strategy|"
    r"partnerships|executive|customer|\bgtm\b|\bads\b|marketing|sales|"
    r"recruit|talent acquisition|associate\b|counsel|officer|\bvp\b|president|"
    r"\bdesigner\b|assistant|\bscientist\b|\bstaff\b|program management|"
    r"special programs|\boffice\b|"
    r"\bjunior\b|\bgraduate\b|\bshift\b|strategist|\btrader\b|\bsre\b|"
    r"\bchief\b|\bdean\b|\bsupport\b|\bpeople\b|\bmba\b|women in|"
    r"integrator|technician|architect|\bpm\b|product manager|project manager|"
    r"summer intern|internship\b|\bintern\b|co-?op\b|graduate program",
    re.I)


# Some boards label these precisely (Five Rings: Job Classification =
# "Early Engagement"). When the ATS exposes that, trust it over the title.
PROGRAM_META_RE = re.compile(
    r"early engagement|early career|early careers|campus event|student program|"
    r"insight|discovery|invitational|academy|fellowship|hackathon|competition", re.I)
PROGRAM_META_EXCLUDE_RE = re.compile(r"summer intern|full-?time|campus hire|experienced|lateral", re.I)


# Postings the board itself labels as programs (a `program_board: true` events
# board such as Jane Street's jshiddenevents, or SIG's "Discovery Program"
# category). Their titles carry track names the staff-role filter would kill
# ("LDN BRIDGE 2027 - Sales", "Discovery Programme: Trading System Engineer"),
# so only these few words still exclude one.
PROGRAM_LABELLED_EXCLUDE_RE = re.compile(
    r"\bphd\b|recruit|talent community|general application|expression of interest", re.I)


def _is_program_posting(title, meta="", labelled=False):
    t = title or ""
    if labelled:
        return not PROGRAM_LABELLED_EXCLUDE_RE.search(t)
    if PROGRAM_EXCLUDE_RE.search(t):
        return False
    if PROGRAM_TITLE_RE.search(t):
        return True
    m = meta or ""
    return bool(PROGRAM_META_RE.search(m)) and not PROGRAM_META_EXCLUDE_RE.search(m)


PROGRAM_ATS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "sig",
               "eightfold", "pinpoint", "deshaw", "icims", "avature", "oracle_hcm")
ROLE_ATS = PROGRAM_ATS + ("workday", "amazon", "google_careers", "apple_jobs", "openquant", "github_json")
_BOARD_CACHE = {}   # one poll per board per process: programs + role alerts share it
POLL_TIMEOUTS = {}  # label -> boards that hit the _poll_boards budget this process
_BOARD_OK = set()   # board ids _poll_boards fetched successfully this process
_SWEEP_OK = set()   # board ids the hourly sweep loop (main) fetched successfully


def _board_key(f):
    return (f.get("ats"), (f.get("token") or f.get("url") or f.get("host") or f.get("name") or "").lower())


def _board_id(f):
    return "%s:%s" % _board_key(f)


# ---- per-board alert baseline (2026-12-07) ----
# The category baselines (`alert::prog::` prefix, `alertbase::role::<path>`)
# only cover the very first run. A board added LATER (Jane Street's hidden
# events board had 13 live postings) would buzz every existing posting at once.
# So each board's first successful poll is recorded silently too. A board is
# known once it is in `alertbase::boards::<kind>`. Only on the one migration run
# (that list absent) does "any of its items is already in state" also count,
# so boards polled before this existed keep alerting. After that the list alone
# decides: a tracker having recorded one role of a new board must not make the
# board's other existing roles buzz.
def _job_boards(j):
    """Every board that reported this job (dedup merges co-reporters)."""
    return set(j.get("_boards") or ()) | ({j["_board"]} if j.get("_board") else set())


def _fresh_boards(items, state, kind, key_of):
    """Board ids whose items should be recorded silently this run (pure)."""
    reg = state.get(f"alertbase::boards::{kind}")
    known = set((reg or {}).get("ids") or [])
    boards, hit = set(), set()
    for it in items:
        bs = _job_boards(it) - known
        boards |= bs
        if reg is None and bs and key_of(it) in state:
            hit |= bs
    return boards - hit


def _mark_boards(state, kind, ids, today_iso=""):
    """Record successfully polled boards as baselined for this alert kind."""
    ids = set(ids)
    if not ids:
        return
    k = f"alertbase::boards::{kind}"
    have = set((state.get(k) or {}).get("ids") or [])
    if ids <= have:
        return
    state[k] = {"ids": sorted(have | ids), "at": today_iso}


def _poll_boards(boards, budget=120, workers=12, label="boards"):
    """Poll firm boards in parallel (cached per process) under a hard time
    budget. Returns [(firm, jobs)]; failed or timed-out boards give []."""
    import concurrent.futures as _cf
    todo = [f for f in boards if _board_key(f) not in _BOARD_CACHE]

    def poll(f):
        g = dict(f)
        if g.get("ats") == "workday":
            g["max_pages"] = min(int(g.get("max_pages", 25)), int(g.get("fast_max_pages", 5)))
        try:
            items = FETCHERS[g["ats"]](g)
            _log_poll(f.get("name"), f.get("url") or f.get("token"), True)
            bid = _board_id(f)
            for j in items:
                j["_board"] = bid
                if f.get("company"):
                    j.setdefault("company", f["company"])
            _note_top_poll(f, items)
            return f, items, True
        except Exception as e:  # noqa: BLE001
            print(f"  x {label}: {f.get('name','?')} skipped: {e}")
            _log_poll(f.get("name"), f.get("url") or f.get("token"), False, e)
            return f, [], False

    if todo:
        pool = ThreadPoolExecutor(max_workers=workers)
        futs = [pool.submit(poll, f) for f in todo]
        done, pending = _cf.wait(futs, timeout=budget)
        for fut in done:
            f, items, ok = fut.result()
            _BOARD_CACHE[_board_key(f)] = items
            if ok:
                _BOARD_OK.add(_board_id(f))
        if pending:
            POLL_TIMEOUTS[label] = POLL_TIMEOUTS.get(label, 0) + len(pending)
            print(f"  ! {label}: {len(pending)} board(s) hit the {budget}s budget, skipped this run")
        pool.shutdown(wait=False, cancel_futures=True)
    return [(f, _BOARD_CACHE.get(_board_key(f), [])) for f in boards]


def sweep_firm_programs(config):
    """Poll every top-firm ATS board and return program/event-style postings
    (not internships, not full-time). Parallel; failures skipped.
    On a `program_board: true` board (an events-only board: Jane Street's
    jshiddenevents, Five Rings' fiveringsevents...) every posting is a program,
    and so is anything the fetcher flags `program` (SIG's Discovery category).
    Gotcha #10: those must never go through the internship title filter."""
    boards = [f for f in config.get("firms", [])
              if f.get("enabled", True) and f.get("ats") in PROGRAM_ATS
              and _is_top_firm(f.get("name", ""))]
    results = _poll_boards(boards, label="programs")
    filters = config.get("filters", {})
    out, seen_urls = [], set()
    for f, jobs in results:
        for j in jobs:
            labelled = bool(f.get("program_board") or j.get("program"))
            if not _is_program_posting(j.get("title", ""), j.get("metadata", ""), labelled=labelled):
                continue
            u = (j.get("url") or "").strip()
            if not u or u.lower() in seen_urls:
                continue
            seen_urls.add(u.lower())
            comp = j.get("company") or f.get("company") or re.sub(r"^[^:]+:\s*", "", f.get("name", ""))
            excl = _excluded_company(comp, filters)
            if excl:
                _drop(f"excluded-company:{excl}", j.get("title", ""))
                continue
            out.append({"company": comp,
                        "title": j.get("title", ""), "location": j.get("location", ""),
                        "url": u, "content": (j.get("content") or "")[:400],
                        "apply_url": f.get("apply_url", ""), "_board": j.get("_board") or _board_id(f)})
    print(f"Programs sweep: {len(boards)} boards, {len(out)} program/event posting(s).")
    return out


# Greenhouse token patterns firms use for program/event boards (jshiddenevents,
# fiveringsevents, optiveruscampusevents, hrtcampus...). Probed monthly from the
# fast alert run; hits are printed to the log and kept in state, nothing more.
_PROBE_SUFFIXES = ("events", "campus", "campusevents", "hiddenevents", "talentcommunity")
_PROBE_STRIP_RE = re.compile(r"(llc|lp|us|usa|private|campus|events|talentcommunity|careers|jobs)$")
PROBE_KEY = "probe::gh_boards"


def _probe_candidates(config):
    """Greenhouse tokens to probe (pure): <base><suffix> for each quant firm's
    known Greenhouse token (and the token minus llc/us/private...) and each
    QUANT_FIRMS name, minus tokens already in config."""
    have = {(f.get("token") or "").lower() for f in config.get("firms", []) if f.get("ats") == "greenhouse"}
    bases = set()
    for f in config.get("firms", []):
        t = (f.get("token") or "").lower()
        if f.get("ats") == "greenhouse" and t and _is_quant_firm(f.get("name", "")):
            bases.add(t)
            stripped = _PROBE_STRIP_RE.sub("", t)
            if len(stripped) >= 3:
                bases.add(stripped)
    for n in QUANT_FIRMS:
        c = re.sub(r"[^a-z0-9]", "", n.lower())
        if len(c) >= 3:
            bases.add(c)
    return sorted({b + sfx for b in bases for sfx in _PROBE_SUFFIXES} - have)


def probe_greenhouse_boards(config, state, every_days=30, budget=60):
    """At most once per `every_days`: GET each candidate's Greenhouse board
    endpoint (404 = no board) and print the ones that exist so they can be
    added to config.json. Never raises."""
    import datetime as _dt
    import concurrent.futures as _cf
    today = _dt.date.today()
    rec = state.get(PROBE_KEY) or {}
    wait = 1 if rec.get("incomplete") else every_days   # a throttled probe retries tomorrow, not every run
    try:
        if rec.get("at") and (today - _dt.date.fromisoformat(rec["at"])).days < wait:
            return
    except ValueError:
        pass
    cands = _probe_candidates(config)

    def probe(tok):
        try:
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{tok}", headers=HEADERS, timeout=TIMEOUT)
            if r.status_code == 200:
                return tok, (r.json() or {}).get("name", ""), None
            return tok, None, None if r.status_code == 404 else f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            return tok, None, str(e)[:80]

    found, errs = [], 0
    pool = ThreadPoolExecutor(max_workers=16)
    futs = [pool.submit(probe, t) for t in cands]
    done, pending = _cf.wait(futs, timeout=budget)
    pool.shutdown(wait=False, cancel_futures=True)
    for fut in done:
        tok, name, err = fut.result()
        if name is not None:
            found.append(f"{tok} ({name})")
        elif err:
            errs += 1
    if pending or errs > len(cands) // 4:
        print(f"Board probe: incomplete ({len(pending)} timed out, {errs} errors); retrying tomorrow."
              + (" Found so far: " + ", ".join(sorted(found)) if found else ""))
        state[PROBE_KEY] = {"at": today.isoformat(), "incomplete": True, "found": sorted(found)}
        return
    print(f"Board probe: {len(cands)} Greenhouse token(s) tried, {len(found)} new board(s)"
          + (": " + ", ".join(sorted(found)) if found else "."))
    for f in sorted(found):
        print(f"  + probe: Greenhouse board {f} exists and is not in config.json; check it and add it")
    state[PROBE_KEY] = {"at": today.isoformat(), "found": sorted(found), "tried": len(cands)}


def _digest_group(name):
    """Bucket a source name into an email section."""
    head = (name or "").split(":")[0].strip().lower()
    if head.startswith("event"):
        return "events"
    if head.startswith("competition") or head.startswith("hackathon"):
        return "competitions"
    if head.startswith("scholarship") or head.startswith("fellowship") or head.startswith("grant"):
        return "money"
    if head.startswith("abroad") or head.startswith("lab"):
        return "research"
    return "programs"


OPPS_FILE = "opportunities.json"


def _load_opps():
    data = load_json(OPPS_FILE, {}) or {}
    return data.get("opportunities", []) if isinstance(data, dict) else data


def _opp_state(o, today):
    """(status, days_to_deadline). status: open / closing / expired."""
    import datetime as _dt
    def d(x):
        try:
            return _dt.date.fromisoformat(x) if x else None
        except ValueError:
            return None
    dl, ev = d(o.get("deadline")), d(o.get("event_date"))
    # A passed deadline means you can no longer apply, even if the event is
    # still ahead (2026-12-23: Palantir ATF and Seven Research sat in
    # "Closing within 10 days" as "closes in -12d").
    if dl and dl < today:
        return "expired", None
    if ev and ev < today and not dl:
        return "expired", None
    days = (dl - today).days if dl else None
    return ("closing" if days is not None and days <= 10 else "open"), days


def _hidden_season(o, filters):
    """Hide an IN-PERSON opportunity if the user won't be in its region on its date
    (filters.whereabouts). Online always visible."""
    fmt = (o.get("format") or "").lower()
    if fmt == "online" or o.get("always_show"):
        # always_show: worth the trip from anywhere (Summer 2028 pipelines)
        return False
    # Firm programs and pipeline items are never hidden (2026-12-14): the firm
    # pays the flight and they feed internships, so the user applies from
    # anywhere. DRW's Chicago Discover programs were silently hidden because
    # the whereabouts said Madrid for the event dates; London got through.
    if o.get("type") == "firm-program" or o.get("pipeline"):
        return False
    region = _loc_region(o.get("location", ""))
    ok, _ = _event_visible(filters or {}, region, o.get("event_date") or o.get("deadline") or "")
    return not ok


def _fit_gmail(html_out, limit=98_000):
    """Gmail clips a message over ~102 KB. Shorten the long rows first (notes,
    perks, then eligibility, only on items that are neither new nor closing
    within 10 days: _opp_li marks them), and only then drop whole sections,
    lowest value first. 2026-12-26: with 116 open items every section had been
    dropped, firm programs included, and the email was still 130 KB."""
    size = lambda: len(html_out.encode("utf-8"))  # noqa: E731
    if size() > limit:   # lossless: the same styling in fewer bytes, ~100 bytes a row
        html_out = html_out.replace("<li style='margin:6px 0'>", "<li>")
        html_out = re.sub(r"<span style='font-size:12px;color:#(?:444|666)'>(.*?)</span>", r"<small>\1</small>", html_out, flags=re.S)
        html_out = html_out.replace("<span style='font-size:12px'>", "<span>")
    cut = []
    for part in ("notes", "perks", "elig"):
        if len(re.sub(r"<!--/?x(:\w+)?-->", "", html_out).encode("utf-8")) <= limit:
            break
        html_out, n = re.subn(rf"<!--x:{part}-->.*?<!--/x-->", "", html_out, flags=re.S)
        if n:
            cut.append(part)
    html_out = re.sub(r"<!--/?x(:\w+)?-->", "", html_out)
    if cut:
        print(f"  clip guard: shortened older rows ({', '.join(cut)})")
        html_out += ("<p style='color:#888;font-size:12px'>(Older rows are shortened to fit Gmail. Every item is still "
                     "listed; full details are behind each link.)</p>")
    for sec in ("discovery", "devpost-online", "health", "local", "programs"):  # programs last: gotcha #10
        if size() <= limit:
            break
        html_out, n = re.subn(rf"<!--sec:{sec}-->.*?<!--/sec:{sec}-->", "", html_out, flags=re.S)
        if n:
            html_out += f"<p style='color:#888;font-size:12px'>(Section '{sec}' omitted to stay under Gmail's size limit.)</p>"
            print(f"  clip guard: dropped section {sec}")
    return html_out


def _opp_li(o, days, status, is_new):
    full = is_new or (days is not None and days <= 10)   # these rows are never shortened (_fit_gmail)
    opt = lambda part, h: h if full or not h else f"<!--x:{part}-->{h}<!--/x-->"  # noqa: E731
    tag = " <b style='color:#b45309'>NEW</b>" if is_new else ""
    if o.get("_also_in_feed"):
        tag += " <span style='color:#888;font-size:11px'>(also in hackathon feeds)</span>"
    if (o.get("status") or "").lower() in ("applied", "done"):
        tag += " <b style='color:#2f6f4f'>&#9989; applied</b>"
    if days is not None:
        when = (f"<b style='color:#b91c1c'>closes in {days}d</b>" if days <= 10
                else f"closes in {days}d")
        when += f" ({escape(o.get('deadline',''))})"
    else:
        when = "rolling / no deadline listed"
    bits = [x for x in [
        f"&#128197; {escape(o['event_date'])}" if o.get("event_date") else "",
        f"&#128205; {escape(o['location'])}" if o.get("location") else "",
        f"&#9992;&#65039; {escape(o['travel'])}" if o.get("travel") else "",
        f"&#127942; {escape(o['prizes'])}" if o.get("prizes") else "",
    ] if x]
    perks = opt("perks", f" &middot; &#127881; {escape(o['perks'])}" if o.get("perks") else "")
    line = (f"<li style='margin:6px 0'><a href='{escape(o.get('url',''))}'><b>{escape(o['name'])}</b></a>"
            f"{tag} &mdash; {when}<br><span style='font-size:12px;color:#444'>"
            + " &middot; ".join(bits) + perks + "</span>")
    if o.get("eligibility"):
        line += opt("elig", f"<br><span style='font-size:12px;color:#666'>Eligibility: {escape(o['eligibility'])}</span>")
    if o.get("notes"):
        line += opt("notes", f"<br><span style='font-size:12px;color:#666'>{escape(o['notes'])}</span>")
    if o.get("apply_url"):
        line += f"<br><span style='font-size:12px'><a href='{escape(o['apply_url'])}'>apply &rarr;</a></span>"
    return line + "</li>"


def _norm_name(t):
    """Normalize an event name for cross-feed dedup: lowercase, strip years,
    editions, punctuation. 'HackRPI 2026: In the Clouds' == 'HackRPI'."""
    t = re.split(r"\s*[:|–—]\s*|\s+-\s+", (t or "").lower(), maxsplit=1)[0]   # drop ': In the Clouds' subtitles
    t = re.sub(r"\b(20\d\d|'?\d\d|v?\d+(\.\d+)?|[ivx]+)\b", " ", t)
    t = re.sub(r"\b(the|a|an|of|at|and|hackathon|hack|edition|annual|intercollegiate|competition)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def validate_config(config):
    """Fail LOUDLY on config mistakes instead of silently polling nothing.
    Returns a list of problems (empty = ok)."""
    probs = []
    firms = config.get("firms")
    if not isinstance(firms, list) or not firms:
        return ["config.firms missing or empty"]
    seen_urls, seen_tokens = {}, {}
    for i, f in enumerate(firms):
        where = f"firms[{i}] {f.get('name','?')!r}"
        ats = f.get("ats")
        if ats not in FETCHERS:
            probs.append(f"{where}: unknown ats {ats!r}")
        if ats in ("pagewatch", "rss") and not f.get("url"):
            probs.append(f"{where}: {ats} needs url")
        if ats in ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "pinpoint") and not f.get("token"):
            probs.append(f"{where}: {ats} needs token")
        if ats in ("eightfold", "icims", "workday", "oracle_hcm") and not f.get("host"):
            probs.append(f"{where}: {ats} needs host")
        if ats == "eightfold" and not f.get("domain"):
            probs.append(f"{where}: eightfold needs domain")
        if ats == "avature" and not f.get("url"):
            probs.append(f"{where}: avature needs url")
        u = (f.get("url") or "").rstrip("/").lower()
        if u:
            if u in seen_urls and f.get("enabled", True) and firms[seen_urls[u]].get("enabled", True):
                probs.append(f"{where}: duplicate url of firms[{seen_urls[u]}]")
            seen_urls.setdefault(u, i)
        tk = (ats, (f.get("token") or "").lower())
        if tk[1]:
            if tk in seen_tokens:
                probs.append(f"{where}: duplicate {ats} token {tk[1]!r} (firms[{seen_tokens[tk]}])")
            seen_tokens.setdefault(tk, i)
    fl = config.get("filters", {})
    for w in fl.get("whereabouts", []):
        try:
            import datetime as _dt
            a, b = _dt.date.fromisoformat(w["from"]), _dt.date.fromisoformat(w["to"])
            if a > b:
                probs.append(f"whereabouts {w}: from > to")
        except Exception as e:  # noqa: BLE001
            probs.append(f"whereabouts {w}: {e}")
        if w.get("region") not in ("us", "europe"):
            probs.append(f"whereabouts {w}: region must be us|europe")
    return probs


def validate_opportunities(opps):
    probs, ids = [], set()
    import datetime as _dt
    for o in opps:
        oid = o.get("id")
        if not oid or oid in ids:
            probs.append(f"opportunity missing/duplicate id: {oid!r}")
        ids.add(oid)
        for k in ("name", "url"):
            if not o.get(k):
                probs.append(f"{oid}: missing {k}")
        for k in ("event_date", "deadline"):
            v = o.get(k)
            if v:
                try:
                    _dt.date.fromisoformat(v)
                except ValueError:
                    probs.append(f"{oid}: {k} not ISO date: {v!r}")
        if o.get("format") not in (None, "", "in-person", "online", "hybrid"):
            probs.append(f"{oid}: bad format {o.get('format')!r}")
        # judged by whoever read the page, never guessed later from the name
        if o.get("alert") not in ("loud", "quiet"):
            probs.append(f"{oid}: set \"alert\" to \"loud\" or \"quiet\" and say why in \"alert_why\"")
    return probs


ICS_FILE = "opportunities.ics"


def write_ics(opps_visible, mlh_visible, filters):
    """Subscribe-able calendar: every open opportunity (event date + a separate
    DEADLINE event) and every MLH event he can attend. Committed each run; the
    raw GitHub URL can be added to Google Calendar as a URL subscription."""
    import datetime as _dt
    def esc(t):
        return (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    def allday(uid, day, summary, desc, url, nxt=True):
        try:
            d = _dt.date.fromisoformat(day[:10])
        except (ValueError, TypeError):
            return []
        d2 = d + _dt.timedelta(days=1)
        return ["BEGIN:VEVENT", f"UID:{uid}@internship-watcher", f"DTSTAMP:{_dt.datetime.now(_dt.timezone.utc):%Y%m%dT%H%M%SZ}",
                f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d2:%Y%m%d}",
                f"SUMMARY:{esc(summary)}", f"DESCRIPTION:{esc(desc)}", f"URL:{esc(url)}", "END:VEVENT"]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//internship-watcher//opportunities//EN",
             "X-WR-CALNAME:Opportunities (watcher)", "CALSCALE:GREGORIAN"]
    for o in opps_visible:
        desc = " | ".join(x for x in [o.get("location"), o.get("prizes"), o.get("travel"), o.get("eligibility")] if x)
        if o.get("event_date"):
            lines += allday(f"opp-{o['id']}", o["event_date"], o["name"], desc, o.get("url", ""))
        if o.get("deadline"):
            lines += allday(f"dl-{o['id']}", o["deadline"], f"DEADLINE: {o['name']}", desc, o.get("apply_url") or o.get("url", ""))
    for e in mlh_visible:
        if e.get("starts"):
            lines += allday(f"mlh-{e['id']}", e["starts"], f"{e['title']} ({e['location']})", "MLH hackathon", e.get("url", ""))
    lines.append("END:VCALENDAR")
    with open(ICS_FILE, "w", encoding="utf-8") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    print(f"{ICS_FILE} written: {sum(1 for l in lines if l == 'BEGIN:VEVENT')} event(s).")


# ---------------- ranking: "the top 5, for me, with why" ----------------
_MONEY_RE = re.compile(r"[\$€£]\s?([\d,]{3,})")
_TRAVEL_RE = re.compile(r"reimburs|travel (?:cover|paid|stipend|grant|expense)|all[- ]expenses|housing|lodging|hotel|stipend|flights?", re.I)
_NOTELIG_RE = re.compile(r"not eligible|ineligible|aged out|high.?school", re.I)


def _money(txt):
    m = _MONEY_RE.search(txt or "")
    return int(m.group(1).replace(",", "")) if m else 0


def _days_to(iso, today):
    import datetime as _dt
    try:
        return (_dt.date.fromisoformat(iso[:10]) - today).days
    except (ValueError, TypeError):
        return None


def _rank_candidates(today, filters, opps_vis, programs, hacks_vis, mlh_vis):
    """Unify every visible item into one scored list. Score = fit for Alex:
    kind, travel paid, prize, urgency, being where he is, novelty. Applied /
    ineligible / calendar-conflict items drop out. Returns sorted dicts with
    a human 'why'."""
    cands = []
    def add(kind, name, url, place, date, deadline, prize_txt, travel_txt, is_new, applied, elig, conflict, base, pipe=False, unconfirmed=None):
        if applied or _NOTELIG_RE.search(elig or "") or _NOTELIG_RE.search(travel_txt or ""):
            return
        if _excluded_company(name, filters):   # no Palantir, no defense (2026-12-09)
            return
        why, score = [], base
        d_dead, d_ev = _days_to(deadline, today), _days_to(date, today)
        if d_dead is not None and d_dead < 0:
            return
        if d_ev is not None and d_ev < -1:
            return
        if re.search(r"\(MLH\)", travel_txt or ""):
            score += 4; why.append("MLH (travel often reimbursed)")
        elif _TRAVEL_RE.search(travel_txt or "") and not re.search(r"none|n/a|unknown|not listed|check page|see page|tbd|tba|\?", travel_txt or "", re.I):
            score += 20; why.append(f"travel/housing: {travel_txt[:50]}")
        pz = _money(prize_txt)
        if pz >= 50000: score += 15; why.append(f"${pz:,} prizes")
        elif pz >= 10000: score += 10; why.append(f"${pz:,} prizes")
        elif pz >= 1000: score += 5; why.append(f"${pz:,} prizes")
        if d_dead is not None:
            if d_dead <= 7: score += 15; why.append(f"closes in {d_dead}d")
            elif d_dead <= 14: score += 10; why.append(f"closes in {d_dead}d")
            elif d_dead <= 30: score += 5; why.append(f"closes in {d_dead}d")
        elif d_ev is not None and 0 <= d_ev <= 21:
            score += 8; why.append(f"in {d_ev}d")
        if is_new: score += 8; why.append("new")
        if pipe: score += 15; why.append("direct pipeline into Summer 2028 recruiting")
        region = _loc_region(place)
        if region != "online":
            import datetime as _dt
            day = _dt.date.fromisoformat(date[:10]) if date else today
            where, label = _alex_region(filters, day)
            local = _is_local(filters, place, day)
            if region == where and not local:
                score += 6; why.append("in person, " + ("US/Canada" if where == "us" else "Europe"))
            if local: score += 18; why.append(f"local ({label.split(' (')[0]}), no travel")
            if SPAIN_RE.search(place or ""): score += 5
            # Feasibility: can't plan a trip to an out-of-town event that starts
            # in <5 days (and it probably closed registration anyway).
            if not local and d_ev is not None and d_ev < 5:
                score -= 25; why.append("too soon to travel")
        if (kind in ("hackathon",) and not pz and _loc_region(place) == "online"):
            score -= 10
        if not date and not deadline:
            score -= 22; why.append("no date posted")
        if conflict: score -= 30; why.append(f"calendar conflict: {conflict}")
        # An entry whose page disappeared stays listed, but must not lead the digest.
        if unconfirmed: score -= 60; why.append(f"unconfirmed: {unconfirmed}")
        # 2026-12-09, the user: "def do not prioritize international roles, my
        # chances are so much lower." Firm programs abroad stay listed, ranked low.
        if kind == "firm-program" and intl_rank({"title": name, "location": place}):
            score -= 30; why.append("outside the US (lower odds)")
        cands.append({"kind": kind, "name": name, "url": url, "place": place, "date": date, "deadline": deadline,
                      "score": score, "why": ", ".join(why) or kind.replace("-", " "), "is_new": is_new, "d_dead": d_dead})
    for o in opps_vis:
        base = {"hackathon": 50, "trading-competition": 45, "firm-program": 45, "pitch-competition": 30, "datathon": 45,
                "fellowship": 25, "conference": 25, "programming-puzzles": 10}.get(o.get("type"), 25)
        if (o.get("format") or "") == "online": base -= 20
        add(o.get("type", "event"), o["name"], o.get("apply_url") or o.get("url", ""), o.get("location", ""), o.get("event_date"),
            o.get("deadline"), f"{o.get('prizes','')} {o.get('perks','')}", f"{o.get('travel','')} {o.get('perks','')}",
            o.get("_is_new"), (o.get("status") or "").lower() in ("applied", "done", "skip", "dismissed", "ignore"), o.get("eligibility", "") + " " + o.get("notes", ""),
            o.get("conflict"), base, bool(o.get("pipeline")), o.get("unconfirmed"))
    for pr in programs:
        add("firm-program", f"{pr['company']}: {pr['title']}", pr["url"], pr.get("location", ""), None, None, "", "",
            pr.get("is_new"), False, "", None, 40)
    for h in hacks_vis:
        add("hackathon", h["title"], h["url"], "Online" if h["online"] else h["location"], _dp_start_iso(h), None,
            f"${h['prize']:,}" if h.get("prize") else "", "", h.get("is_new"), False, "", None, 15 if h["online"] else 45)
    for e in mlh_vis:
        add("hackathon", e["title"], e["url"], e["location"], e.get("starts"), None, "", "travel reimbursement usual (MLH)",
            e.get("is_new"), False, "", None, 48)
    cands.sort(key=lambda c: (-c["score"], c["d_dead"] if c["d_dead"] is not None else 10**6))
    return cands


def _pick_top(cands, n=5, per_kind=3, floor=40):
    """Top-N with diversity: at most `per_kind` of one kind so hackathons can't
    take every slot -- but never fill a slot with something scoring under
    `floor` (undated interest forms) just because it's a different kind. If the
    diverse pass can't fill N above the floor, fall back to pure score order."""
    out, seen = [], {}
    for c in cands:
        if c["score"] < floor:
            break
        if seen.get(c["kind"], 0) >= per_kind:
            continue
        out.append(c); seen[c["kind"]] = seen.get(c["kind"], 0) + 1
        if len(out) >= n:
            return out
    for c in cands:
        if len(out) >= n:
            break
        if c not in out:
            out.append(c)
    return out


def _is_local(filters, place, day):
    """Is this venue in the city Alex is in on `day`? Local events need no travel
    and can be decided same-day, so they rank up and skip the lead-time penalty."""
    where, label = _alex_region(filters, day)
    for w in filters.get("whereabouts", []):
        if w.get("label") == label and w.get("local"):
            return bool(re.search(w["local"], place or "", re.I))
    return bool(re.search(filters.get("default_local", r"atlanta|georgia tech|\bgt\b|midtown|\bga\b"), place or "", re.I))


def _top_li(c, i):
    when = ""
    if c["d_dead"] is not None:
        when = f" &middot; <b style='color:#b91c1c'>deadline {escape(c['deadline'])} ({c['d_dead']}d)</b>"
    elif c.get("date"):
        when = f" &middot; {escape(c['date'])}"
    return (f"<li style='margin:7px 0'><b>{i}.</b> <a href='{escape(c['url'])}'><b>{escape(c['name'])}</b></a>"
            f"{' <b style=\"color:#b45309\">NEW</b>' if c.get('is_new') else ''}{when}"
            f"<br><span style='font-size:12px;color:#444'>&#128205; {escape(c['place'] or 'online')} &middot; why: {escape(c['why'])}</span></li>")


def _mlh_li(e):
    tag = " <b style='color:#b45309'>NEW</b>" if e.get("is_new") else ""
    where = "Online" if e["online"] else escape(e["location"])
    if e.get("spain"): where = "&#127466;&#127480; " + where
    fmt = f" &middot; {escape(e['fmt'])}" if e.get("fmt") == "hybrid" else ""
    return (f"<li style='margin:4px 0'><a href='{escape(e['url'])}'><b>{escape(e['title'])}</b></a>{tag} "
            f"&mdash; {escape(e['dates'])} &middot; &#128205; {where}{fmt} "
            f"<span style='font-size:12px'>(<a href='{escape(e['mlh_url'])}'>MLH page</a>)</span></li>")


def _hack_li(h):
    tag = " <b style='color:#b45309'>NEW</b>" if h.get("is_new") else ""
    prize = f"{h['prize_cur']}{h['prize']:,}" if h.get("prize") else "no cash prize listed"
    where = "Online" if h["online"] else escape(h["location"])
    if h.get("spain"): where = "&#127466;&#127480; " + where
    themes = f" &middot; {escape(h['themes'])}" if h.get("themes") else ""
    org = f" &middot; by {escape(h['company'])}" if h.get("company") else ""
    return (f"<li style='margin:5px 0'><a href='{escape(h['url'])}'><b>{escape(h['title'])}</b></a>{tag} "
            f"&mdash; <b>{prize}</b><br><span style='font-size:12px;color:#444'>&#128197; {escape(h['dates'])} "
            f"&middot; &#128205; {where}{themes}{org}</span></li>")


def send_weekly_digest():
    """Wed + Sun email. Designed so EVERY send is the complete current picture
    (the user pastes it into an AI and asks what's best), not a diff:
      1) NEW since last send -- opportunities, changed pages, discovery hits
      2) THE COMPLETE LIST -- every opportunity still open, by deadline
         (in-person events outside the filters.whereabouts region hidden)
      3) Discovery feed -- unverified mentions from news/Reddit RSS
      4) Index of every watched page
    Internship postings stay out; that's the hourly sweep's job."""
    import datetime as _dt
    config = load_json(CONFIG_FILE, None) or {}
    for pr in validate_config(config) + validate_opportunities(_load_opps()):
        print(f"  ! {pr}")
    filters = config.get("filters", {})
    seen = load_json(SEEN_FILE, {}) or {}
    today = _dt.date.today()

    changed, discovered, new_seen = [], [], seen
    try:
        changed, discovered, new_seen = run_digest_sweep(config, seen)
    except Exception as e:  # noqa: BLE001 -- still send the list if polling dies
        print(f"  x digest sweep failed, sending list only: {e}")
        FEED_ERRORS.append(("Page-watch sweep", str(e)[:140]))

    # ---- programs/events posted on top-firm job boards (complete, NEW-flagged) ----
    programs = []
    try:
        programs = sweep_firm_programs(config)
    except Exception as e:  # noqa: BLE001
        print(f"  x programs sweep failed: {e}")
        FEED_ERRORS.append(("Firm-board programs", str(e)[:140]))
    for pr in programs:
        key = f"prog::{pr['url'].strip().lower()}"
        pr["is_new"] = key not in new_seen
        if pr["is_new"]:
            new_seen[key] = {"title": pr["title"], "url": pr["url"]}
    programs.sort(key=lambda x: (not x["is_new"], x["company"].lower(), x["title"]))
    n_new_prog = sum(1 for x in programs if x["is_new"])

    # ---- Devpost hackathons (complete, filtered, NEW-flagged) ----
    hacks = digest_hackathons(filters)
    for h in hacks:
        key = f"dp::{h['id']}"
        h["is_new"] = key not in new_seen
        if h["is_new"]:
            new_seen[key] = {"title": h["title"], "url": h["url"]}
    local_evs = digest_local_events(config, filters)
    ev_baseline = not any(k.startswith("ev::") for k in new_seen)   # first run: record silently
    for e in local_evs:
        key = f"ev::{e['id']}"
        e["is_new"] = (key not in new_seen) and not ev_baseline
        if e["is_new"]:
            new_seen[key] = {"title": e["title"], "url": e["url"]}
    n_new_ev = sum(1 for e in local_evs if e["is_new"])

    mlh = digest_mlh(filters)
    for e in mlh:
        key = f"mlh::{e['id']}"
        e["is_new"] = key not in new_seen
        if e["is_new"]:
            new_seen[key] = {"title": e["title"], "url": e["url"]}
    mlh_vis = [e for e in mlh if not e.get("hidden_spring")]
    mlh_hidden = [e for e in mlh if e.get("hidden_spring")]
    n_new_mlh = sum(1 for e in mlh_vis if e["is_new"])

    # cross-feed dedup: an MLH event listed on Devpost too shows once (under MLH)
    mlh_norms = {_norm_name(e["title"]) for e in mlh}
    for h in hacks:
        if _norm_name(h["title"]) in mlh_norms:
            h["dup_mlh"] = True
    hacks = [h for h in hacks if not h.get("dup_mlh")]

    hacks_vis = [h for h in hacks if not h.get("hidden_spring")]
    hacks_hidden = [h for h in hacks if h.get("hidden_spring")]
    n_new_hack = sum(1 for h in hacks_vis if h["is_new"])

    # ---- opportunities: complete list + NEW detection ----
    opps = _load_opps()
    feed_norms = mlh_norms | {_norm_name(h["title"]) for h in hacks}
    for o in opps:
        o["_also_in_feed"] = _norm_name(o.get("name")) in feed_norms
    visible, hidden, expired, new_ids = [], [], [], []
    applied, prepared, dropped_opps = [], [], []
    for o in opps:
        status, days = _opp_state(o, today)
        st = (o.get("status") or "").lower()
        if st in ("applied", "done", "prepared"):
            (prepared if st == "prepared" else applied).append(o)
            new_seen.setdefault(f"opp::{o.get('id')}", {"title": o.get("name", ""), "url": o.get("url", "")}); continue
        # Dismissed / skipped items and excluded companies (no Palantir, no
        # defense) are not "open" for Alex (2026-12-23: they filled the list).
        if st in ("dismissed", "skip", "skipped", "ignore") or _excluded_company(o.get("name", ""), filters):
            dropped_opps.append(o); continue
        if status == "expired":
            expired.append(o); continue
        key = f"opp::{o.get('id')}"
        is_new = key not in new_seen
        o["_is_new"] = is_new
        if is_new:
            new_ids.append(o.get("id"))
            new_seen[key] = {"title": o.get("name", ""), "url": o.get("url", "")}
        if _hidden_season(o, filters):
            hidden.append(o); continue
        visible.append((days if days is not None else 10**6, o, status, days, is_new))
    visible.sort(key=lambda t: (t[0], t[1].get("name", "")))
    n_new = len([v for v in visible if v[4]])

    parts = [
        "<p style='font-size:15px'><b>Opportunities digest</b> &mdash; hackathons first, then "
        "competitions, events with travel, fellowships. Sent Wednesday and Sunday. "
        "<b>Every send is the complete current list</b>, so you never need an older email.</p>"
        "<p style='font-size:12px;color:#666'>In-person events are shown only where you'll physically be: "
        + " &middot; ".join(f"<b>{escape(w.get('label',''))}</b> {w['from']} &rarr; {w['to']}"
                             for w in filters.get("whereabouts", []))
        + " &middot; otherwise Atlanta/US. Online always shown. &#127466;&#127480; = Spain.</p>"
    ]

    ranked = _rank_candidates(today, filters, [v[1] for v in visible], programs, hacks_vis, mlh_vis)
    top5 = _pick_top(ranked, 5, 3)   # hackathons are #1 for him; allow 3 of a kind
    if top5:
        parts.append("<div style='border:2px solid #1553b0;border-radius:8px;padding:8px 14px;margin:14px 0;background:#eef4ff'>"
                     "<h2 style='margin:4px 0'>&#11088; Your top 5 right now</h2>"
                     "<p style='margin:2px 0 6px;color:#555;font-size:12px'>Ranked for you: travel paid, prize, deadline, where you'll be, new. "
                     "Applied and ineligible things are excluded.</p><ol style='padding-left:18px;margin:0'>")
        for i, c in enumerate(top5, 1):
            parts.append(_top_li(c, i))
        parts.append("</ol></div>")
    if applied:
        parts.append("<p style='font-size:12px;color:#2f6f4f'>&#9989; Applied: "
                     + ", ".join(f"<a href='{escape(a.get('url',''))}'>{escape(a['name'])}</a>" + (f" ({a['applied_on']})" if a.get('applied_on') else "") for a in applied) + "</p>")
    if prepared:
        parts.append("<p style='font-size:12px;color:#b45309'>&#128221; Prepared, NOT submitted yet: "
                     + ", ".join(f"<a href='{escape(a.get('url',''))}'>{escape(a['name'])}</a>" + (f" (due {a['deadline']})" if a.get('deadline') else "") for a in prepared) + "</p>")

    if FEED_ERRORS:
        parts.append("<div style='border-left:4px solid #b91c1c;padding:6px 12px;margin:12px 0;background:#fef2f2'>"
                     "<b>&#9888;&#65039; Feed failure this run</b> &mdash; a section below may be missing or short: "
                     + "; ".join(f"<b>{escape(n)}</b> ({escape(e)})" for n, e in FEED_ERRORS) + "</div>")

    # ---- 1) NEW ----
    if n_new or n_new_prog or n_new_hack or n_new_mlh or changed or discovered:
        parts.append(
            "<div style='border-left:4px solid #b45309;padding:6px 12px;margin:16px 0;"
            "background:#fffbeb'><h3 style='margin:4px 0'>&#9889; NEW since last send</h3>")
        if n_new:
            # Compact: full details are in "Everything currently open" below.
            # Rendering the full <li> twice pushed the email past Gmail's
            # 102 KB clip once 45 entries landed at once (2026-12-05).
            items = []
            for _, o, status, days, is_new in visible:
                if is_new:
                    dl = f" ({escape(str(o.get('deadline')))})" if o.get("deadline") else ""
                    items.append(f"<a href='{escape(o.get('apply_url') or o.get('url',''))}'>{escape(o.get('name',''))}</a>{dl}")
            parts.append("<p style='margin:4px 0;font-size:13px'>" + " &middot; ".join(items) + "</p>")
        if n_new_prog:
            parts.append("<p style='margin:6px 0 2px'><b>New programs/events on firm job boards</b></p><ul>")
            for pr in programs:
                if pr["is_new"]:
                    loc = f" &mdash; {escape(pr['location'])}" if pr.get("location") else ""
                    parts.append(f"<li><a href='{escape(pr['url'])}'><b>{escape(pr['company'])}</b> &mdash; "
                                 f"{escape(pr['title'])}</a>{loc} <b style='color:#b45309'>NEW</b></li>")
            parts.append("</ul>")
        if n_new_mlh:
            parts.append("<p style='margin:6px 0 2px'><b>New MLH hackathons</b></p><ul>")
            for e in mlh_vis:
                if e["is_new"]:
                    parts.append(_mlh_li(e))
            parts.append("</ul>")
        if n_new_hack:
            parts.append("<p style='margin:6px 0 2px'><b>New hackathons (Devpost)</b></p><ul>")
            for h in hacks_vis:
                if h["is_new"]:
                    parts.append(_hack_li(h))
            parts.append("</ul>")
        if changed:
            parts.append("<p style='margin:6px 0 2px'><b>Watched pages that changed</b> "
                         "<span style='color:#666;font-size:12px'>(usually = applications opened)</span></p><ul>")
            for c in changed:
                parts.append(f"<li><a href='{escape(c['url'])}'>{escape(c['name'])}</a></li>")
            parts.append("</ul>")
        parts.append("</div>")
    else:
        parts.append("<p style='color:#666'>Nothing new since last send.</p>")

    # ---- 2a0) MLH season schedule (the collegiate in-person tier; always complete) ----
    if mlh_vis:
        ip = [e for e in mlh_vis if not e["online"]]; on = [e for e in mlh_vis if e["online"]]
        parts.append(f"<hr><h2>&#127942; MLH hackathons &mdash; {len(mlh_vis)} upcoming (US/Canada/Europe)</h2>"
                     "<p style='color:#666;font-size:12px'>Major League Hacking's official 2027 season, live every send. "
                     "These are the real collegiate ones: free, in-person, usually with travel reimbursement for out-of-town hackers. By date.</p>")
        if ip:
            parts.append("<h3 style='margin:10px 0 4px'>&#9992;&#65039; In-person</h3><ul>"); parts += [_mlh_li(e) for e in ip]; parts.append("</ul>")
        if on:
            parts.append("<h3 style='margin:10px 0 4px'>&#127760; Online</h3><ul>"); parts += [_mlh_li(e) for e in on]; parts.append("</ul>")
        if mlh_hidden:
            parts.append(f"<p style='color:#888;font-size:12px'>Hidden: {len(mlh_hidden)} in-person MLH event(s) where you won't be: "
                         + ", ".join(escape(e['title']) for e in mlh_hidden[:10]) + "</p>")

    # ---- 2a-local) things to go to this month (GT Engage + Luma), interest-filtered ----
    if local_evs:
        parts.append("<!--sec:local-->")
        parts.append(f"<hr><h2>&#127963;&#65039; Go to this: {len(local_evs)} events near you, next 45 days</h2>"
                     "<p style='color:#666;font-size:12px'>GT Engage (every club) + lu.ma calendars, filtered to AI / quant / math / "
                     "startups / career / outdoors / arts, and to the city you're in on that date. "
                     f"{n_new_ev} new since last send.</p><ul style='font-size:13px'>")
        this_week = [e for e in local_evs if e["days"] <= 7]; later = [e for e in local_evs if e["days"] > 7]
        if this_week:
            parts.append("<li style='list-style:none;margin:6px 0 2px'><b>This week</b></li>")
            parts += [_ev_li(e) for e in this_week]
        if later:
            parts.append("<li style='list-style:none;margin:10px 0 2px'><b>Later</b></li>")
            parts += [_ev_li(e) for e in later[:40]]
        parts.append("</ul><!--/sec:local-->")

    # ---- 2a) hackathons (always complete; in-person first, by prize) ----
    if hacks_vis:
        ip = [h for h in hacks_vis if not h["online"]]; on = [h for h in hacks_vis if h["online"]]
        parts.append(f"<hr><h2>&#128187; Hackathons &mdash; {len(hacks_vis)} worth your time</h2>"
                     "<p style='color:#666;font-size:12px'>Live from Devpost every send. Filtered: USD/EUR/GBP, "
                     f"no high-school, no India-only; in-person &ge; ${int(filters.get('devpost_min_prize_inperson',1000)):,}, "
                     f"online &ge; ${int(filters.get('devpost_min_prize_online',10000)):,}. Tune the floors in config.</p>")
        if ip:
            parts.append("<h3 style='margin:10px 0 4px'>&#9992;&#65039; In-person</h3><ul>")
            parts += [_hack_li(h) for h in ip]; parts.append("</ul>")
        if on:
            parts.append("<!--sec:devpost-online--><h3 style='margin:10px 0 4px'>&#127760; Online (big prizes)</h3><ul>")
            parts += [_hack_li(h) for h in on]; parts.append("</ul><!--/sec:devpost-online-->")
        if hacks_hidden:
            parts.append(f"<p style='color:#888;font-size:12px'>Hidden: {len(hacks_hidden)} in-person hackathon(s) where you won't be: " + ", ".join(escape(h['title']) for h in hacks_hidden[:8]) + "</p>")

    # ---- 2) COMPLETE LIST ----
    closing = [v for v in visible if v[2] == "closing"]
    parts.append(f"<hr><h2>&#128203; Everything currently open &mdash; {len(visible)}</h2>"
                 "<p style='color:#666;font-size:12px'>Sorted by deadline. Rolling / undated at the bottom.</p>")
    if closing:
        parts.append("<h3 style='color:#b91c1c;margin:10px 0 4px'>&#9203; Closing within 10 days</h3><ul>")
        for _, o, status, days, is_new in closing:
            parts.append(_opp_li(o, days, status, is_new))
        parts.append("</ul>")
    rest = [v for v in visible if v[2] != "closing"]
    if rest:
        parts.append("<h3 style='margin:10px 0 4px'>Open</h3><ul>")
        for _, o, status, days, is_new in rest:
            parts.append(_opp_li(o, days, status, is_new))
        parts.append("</ul>")
    if not visible:
        parts.append("<p>No open opportunities in the list yet.</p>")
    if hidden:
        parts.append(f"<p style='color:#888;font-size:12px'>Hidden: {len(hidden)} in-person "
                     "event(s) where you won't be: "
                     + ", ".join(escape(h.get("name", "")) for h in hidden) + "</p>")
    if expired:
        parts.append(f"<p style='color:#aaa;font-size:11px'>Expired (kept for next year's watch): "
                     + ", ".join(escape(x.get("name", "")) for x in expired) + "</p>")

    # ---- 2b) programs/events currently posted on firm boards (always complete) ----
    if programs:
        parts.append("<!--sec:programs-->")
        parts.append(f"<hr><h2>&#127970; Programs &amp; events on firm job boards &mdash; {len(programs)}</h2>"
                     "<p style='color:#666;font-size:12px'>Non-internship postings on the top firms' own boards "
                     "(intensives, invitationals, insight weeks). Pulled live every send.</p><ul>")
        for pr in programs:
            loc = f" &mdash; {escape(pr['location'])}" if pr.get("location") else ""
            tag = " <b style='color:#b45309'>NEW</b>" if pr["is_new"] else ""
            parts.append(f"<li><a href='{escape(pr['url'])}'><b>{escape(pr['company'])}</b> &mdash; "
                         f"{escape(pr['title'])}</a>{loc}{tag}</li>")
        parts.append("</ul><!--/sec:programs-->")

    # ---- 3) discovery feed -- OFF (Alex 2026-11-05: "cut the Reddit/news feed");
    # RSS still runs for the scout/state, just isn't rendered. ----
    if discovered and filters.get("show_discovery"):
        parts.append("<!--sec:discovery-->")
        parts.append(f"<hr><h2>&#128269; Discovery feed &mdash; {len(discovered)} new mention(s)</h2>"
                     "<p style='color:#666;font-size:12px'>Raw hits from news / Reddit / HN feeds. "
                     "Unverified &mdash; skim, then tell me which to add to the list.</p><ul style='font-size:13px'>")
        for d_ in discovered[:15]:
            parts.append(f"<li><a href='{escape(d_['url'])}'>{escape(d_['title'])}</a> "
                         f"<span style='color:#888'>&mdash; {escape(d_['feed'].replace('RSS: ',''))}</span></li>")
        parts.append("</ul><!--/sec:discovery-->")

    # ---- 4) watched pages: one line, not 180 links (Alex: "list got bloated") ----
    n_watch = sum(1 for f in config.get("firms", []) if f.get("enabled", True) and _is_digest_source(f))
    parts.append(f"<hr><p style='color:#888;font-size:12px'>&#128279; {n_watch} pages/feeds watched for changes "
                 "(university hackathons, firm programs, scholarships, EU research). Full list: WATCHLIST.md in the repo.</p>")
    parts.append("<p style='color:#888;font-size:12px'>Sent Wed + Sun by your watcher. "
                 "To add something: reply with the link and I'll put it in the list.</p>")

    # ---- source health ledger: consecutive failures per source, in state ----
    dead = []
    for name, url, ok, err in POLL_LOG:
        hk = f"health::{(url or name).strip().lower()}"
        n = 0 if ok else int((new_seen.get(hk) or {}).get("n", 0)) + 1
        if n:
            new_seen[hk] = {"n": n, "title": name, "err": err}
        else:
            new_seen.pop(hk, None)
        if n >= 3:
            dead.append((name, url, n, err))
    if dead or FLAPPING:
        parts.append("<!--sec:health--><hr><p style='color:#888;font-size:12px'><b>Source health.</b> ")
        if dead:
            parts.append(f"{len(dead)} source(s) failing 3+ runs in a row (probably dead, fix or drop in config): "
                         + "; ".join(f"<a href='{escape(u)}'>{escape(n)}</a> ({escape(e[:60])})" for n, u, c, e in dead[:12]))
        if FLAPPING:
            parts.append((" &middot; " if dead else "") + f"{len(FLAPPING)} page(s) muted for changing every run: "
                         + ", ".join(escape(n) for n, u, c in FLAPPING[:10]))
        parts.append("</p><!--/sec:health-->")

    html_out = "\n".join(parts)
    html_out = _fit_gmail(html_out)

    try:
        write_ics([o for _, o, *_ in visible], mlh_vis, filters)
    except Exception as e:  # noqa: BLE001
        print(f"  x ics not written: {e}")

    if top5:
        t = top5[0]
        hook = (f"closes in {t['d_dead']}d" if t["d_dead"] is not None else (t["date"] or "")) or t["place"]
        subj = f"[Watcher] ★ {t['name'][:60]} — {hook}"
        more = len(top5) - 1
        if more: subj += f" · +{more} picks"
        n_new_total = n_new + n_new_prog + n_new_hack + n_new_mlh + n_new_ev
        if n_new_total: subj += f" · {n_new_total} new"
    else:
        subj = f"[Watcher] {len(visible) + len(programs) + len(hacks_vis) + len(mlh_vis)} open — opportunities digest"
    send_email(subj, html_out)
    if DRY_RUN:
        print("DRY RUN: state not saved.")
    else:
        save_json(SEEN_FILE, new_seen)
    print(f"Digest sent: {len(visible)} open, {n_new} new, {len(closing)} closing, "
          f"{len(hidden)} hidden (spring), {len(discovered)} discovered.")


# ----------------------------- main ---------------------------------------- #
# ============================ phone alerts (ntfy) ============================ #
# Alex (2026-12-04): "the emails aren't valuable, I never go through them. Text
# me the SECOND something opens." Free path: ntfy.sh push notifications. The
# hourly job (and the digest job) POSTs to https://ntfy.sh/<NTFY_TOPIC>; the
# ntfy iPhone app subscribed to that topic buzzes like a text. NTFY_TOPIC is a
# repo secret (a random string, so nobody else can read/spam the channel).
# Every alert is keyed in seen_jobs.json (alert::...) so it fires exactly once.

def _local_now(filters):
    """The user's local time: UTC+1 while the whereabouts label says Madrid, else
    ET (UTC-5).
    Close enough for quiet hours; DST error is at most an hour."""
    import datetime as _dt
    utc = _dt.datetime.now(_dt.timezone.utc)
    where, label = _alex_region(filters, utc.date())
    off = 1 if "madrid" in (label or "").lower() else -5
    return utc, utc + _dt.timedelta(hours=off), off


def notify(title, body, url=None, priority="high", tags="rotating_light", filters=None):
    """Send one push. Returns True if accepted. Quiet hours (23:00-08:00 local):
    ntfy holds the message and delivers at 08:30 local instead of buzzing at 3am."""
    import datetime as _dt
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print(f"  [alert, NTFY_TOPIC unset, not sent] {title}: {body}")
        return False
    if DRY_RUN:
        print(f"  DRY RUN alert -> {title}: {body} {url or ''}")
        return True
    headers = {"Title": title.encode("utf-8"), "Priority": priority, "Tags": tags}
    if url:
        headers["Click"] = url
    utc, local, off = _local_now(filters or {})
    quiet = local.hour >= 23 or local.hour < 8
    if priority == "urgent" and not quiet:
        _pushover_emergency(title, body, url)
    if quiet:
        wake = local.replace(hour=8, minute=30, second=0, microsecond=0)
        if local.hour >= 23:
            wake += _dt.timedelta(days=1)
        headers["Delay"] = str(int((wake - _dt.timedelta(hours=off)).replace(tzinfo=_dt.timezone.utc).timestamp()))
    for attempt in (1, 2):
        try:
            r = requests.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), headers=headers, timeout=20)
            if r.status_code < 300:
                print(f"  alert sent: {title}")
                return True
            print(f"  ! ntfy {r.status_code}: {r.text[:120]}")
        except requests.RequestException as e:
            print(f"  ! ntfy attempt {attempt}: {e}")
    return False


def _pushover_emergency(title, body, url=None):
    """Alex (2026-12-07): ntfy buzzes once and is easy to miss. Pushover's
    emergency priority repeats every 60 s until he taps Acknowledge (up to 30 min)
    and, with Critical Alerts allowed in the iOS app, sounds even on silent / in
    Focus. Only for urgent (rank-0) alerts, never in quiet hours (ntfy's delayed
    copy covers those). Inert until PUSHOVER_TOKEN + PUSHOVER_USER secrets exist."""
    token = os.environ.get("PUSHOVER_TOKEN", "").strip()
    user = os.environ.get("PUSHOVER_USER", "").strip()
    if not (token and user):
        return False
    if DRY_RUN:
        print(f"  DRY RUN pushover emergency -> {title}")
        return True
    data = {"token": token, "user": user, "title": title[:250], "message": (body or title)[:1024],
            "priority": 2, "retry": 60, "expire": 1800, "sound": "persistent"}
    if url:
        data["url"] = url[:512]
        data["url_title"] = "Open posting"
    try:
        r = requests.post("https://api.pushover.net/1/messages.json", data=data, timeout=20)
        if r.status_code < 300:
            print(f"  pushover emergency sent: {title}")
            return True
        print(f"  ! pushover {r.status_code}: {r.text[:120]}")
    except requests.RequestException as e:
        print(f"  ! pushover: {e}")
    return False


# ---- SMS: Verizon email-to-SMS, the loud channel (2026-12-07) ----
# Alex: alerts he can't miss. Urgent (rank-0) alerts also go out as a plain
# text through the SMTP secrets to SMS_TO (<10-digit number>@vtext.com; a
# secret, never in the repo, and never printed: Actions logs are public).
# Quiet hours hold texts in state and send one batched text after 08:00 local.
SMS_PENDING = "alert::sms_pending"
SMS_LIMIT = 160
_SMS_QUERY_ID_RE = re.compile(r"[?&](gh_jid|jid|jobid|job_id|id|reqid|req_id|pid|token)=([\w-]+)", re.I)


def _sms_ascii(s):
    """GSM-safe text: one non-ASCII character (an en dash, a curly quote)
    switches a text to UCS-2 and cuts it to 70 characters."""
    import unicodedata
    s = (s or "").replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip()


def _short_url(url):
    """A shorter link to the same posting: Greenhouse and Amazon by job id,
    else the URL minus scheme, www, fragment and a query that carries no job id."""
    u = (url or "").strip()
    m = _GH_ID_RE.search(u.lower())
    if m:
        return f"boards.greenhouse.io/embed/job_app?token={next(g for g in m.groups() if g)}"
    m = _AMZN_ID_RE.search(u.lower())
    if m:
        return f"amazon.jobs/jobs/{m.group(1)}"
    base = re.sub(r"^https?://(www\.)?", "", u, flags=re.I).split("#")[0]
    path, _, query = base.partition("?")
    q = _SMS_QUERY_ID_RE.search("?" + query) if query and not re.search(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}", path, re.I) else None
    return f"{path}?{q.group(1)}={q.group(2)}" if q else path.rstrip("/")


def sms_text(title, url=None, limit=SMS_LIMIT):
    """'OPEN: Citadel SWE Intern Fall 2028 <link>' in at most `limit` chars:
    the full URL if it fits, else a short form, else a trimmed title."""
    title = _sms_ascii(title)
    if not url:
        return title[:limit]
    short = _short_url(url)
    for u in (url.strip(), f"https://{short}", short):
        if len(title) + 1 + len(u) <= limit:
            return f"{title} {u}"
    room = limit - 1 - len(short)
    return f"{title[:room].rstrip()} {short}" if room >= 20 else short[:limit]


def sms_batch_text(items, limit=SMS_LIMIT):
    """One text for alerts held through quiet hours: a single item keeps its
    link; several list their titles and point at OPEN_ROLES.md."""
    if len(items) == 1:
        return sms_text(items[0]["t"], items[0].get("u"), limit)
    repo = os.environ.get("GITHUB_REPOSITORY", "Alex-Epstein/internship-watcher")
    link = f" github.com/{repo}/blob/main/OPEN_ROLES.md"
    titles = [_sms_ascii(it["t"]) for it in items]
    for k in range(len(titles), 0, -1):
        more = f" +{len(titles) - k} more" if k < len(titles) else ""
        body = f"{len(titles)} overnight alerts: " + "; ".join(titles[:k]) + more
        if len(body) + len(link) <= limit:
            return body + link
    return (f"{len(titles)} overnight alerts:" + link)[:limit]


# 2026-12-08: Verizon shut down email-to-text. The test text to @vtext.com
# bounced "550 5.1.1 Blocked. Decommission of Email to Text Vtext/VZWPix", and
# vzwpix.com is dead too. Mailing them only puts a bounce in Gmail every run,
# so an SMS_TO on these domains is skipped. Other carriers' gateways still send.
_DEAD_SMS_DOMAINS = ("vtext.com", "vzwpix.com")
_SMS_DEAD_LOGGED = []


def sms_gateway_dead(to=None):
    """True when SMS_TO (or `to`) is a decommissioned Verizon gateway. Logs one
    line per process, never the address."""
    to = (os.environ.get("SMS_TO", "") if to is None else to).strip().lower()
    if to.rpartition("@")[2] not in _DEAD_SMS_DOMAINS:
        return False
    if not _SMS_DEAD_LOGGED:
        _SMS_DEAD_LOGGED.append(1)
        print("  sms: Verizon email-to-text is decommissioned; SMS skipped")
    return True


def send_sms(text):
    """One plain text to SMS_TO through the SMTP secrets. Inert without SMS_TO
    and for Verizon's dead gateways (sms_gateway_dead)."""
    to = os.environ.get("SMS_TO", "").strip()
    if not to or sms_gateway_dead(to):
        return False
    if DRY_RUN:
        print(f"  DRY RUN sms -> {text}")
        return True
    user = os.environ.get("SMTP_USERNAME")
    if not (user and os.environ.get("SMTP_PASSWORD")):
        print("  ! sms: SMS_TO is set but the SMTP secrets are not")
        return False
    msg = MIMEText(_sms_ascii(text)[:SMS_LIMIT], "plain", "us-ascii")   # no Subject: vtext would prepend it
    msg["From"] = user
    msg["To"] = to
    try:
        _smtp_deliver(msg, [to])
        print(f"  sms sent: {text[:60]}")
        return True
    except Exception as e:  # noqa: BLE001 -- a failed text must never break the alert run
        print(f"  ! sms failed: {type(e).__name__}")   # an SMTP error's text can carry the number
        return False


def _sms_alerts(state, filters, items, local=None):
    """Text the urgent items `[(title, url)]`. In quiet hours (23:00-08:00
    local) they wait in state[SMS_PENDING]; the first run after 08:00 sends the
    held ones as one batched text, then today's. Inert without SMS_TO, and for
    a dead Verizon gateway (nothing is held either)."""
    if not os.environ.get("SMS_TO", "").strip():
        return
    if sms_gateway_dead():
        state.pop(SMS_PENDING, None)   # texts held for vtext would never go out
        return
    if local is None:
        local = _local_now(filters or {})[1]
    pending = list((state.get(SMS_PENDING) or {}).get("items") or [])
    new = [{"t": t, "u": u or ""} for t, u in items]
    if local.hour >= 23 or local.hour < 8:
        if new:
            state[SMS_PENDING] = {"items": (pending + new)[-20:]}
            print(f"  sms: {len(new)} held for the morning (quiet hours)")
        return
    if pending and send_sms(sms_batch_text(pending)):
        state.pop(SMS_PENDING, None)
    for it in new:
        send_sms(sms_text(it["t"], it["u"]))


# ---- Discord webhook: the free loud channel (2026-12-08) ----
# Verizon killed email-to-text, and Alex lives on Discord. Every urgent
# (rank-0) alert, the same set ntfy sends at priority urgent, is also POSTed
# to the DISCORD_WEBHOOK secret (a private one-person server; the channel is
# set to "All messages" so each one notifies). Overflow past alerts.max_per_run
# goes as ONE "+N more" message. Quiet hours: sent anyway. Discord follows the
# phone's own Do Not Disturb / Sleep Focus, and the messages wait at the top of
# the channel for the morning, so no hold queue is needed. Dedup is the alert::
# keys: run_alerts only queues items it has never recorded, in both paths.
# The webhook URL is a credential (anyone holding it can post): it is never
# printed, and request errors are logged by type only, because a requests
# exception message contains the URL. Actions logs are public.
DISCORD_LIMIT = 2000      # Discord's max message length
_DISCORD_URL_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+/?$")
_DISCORD_MD_RE = re.compile(r"([\\*_~`|>\[\]])")


def _discord_escape(s):
    """Job titles are third-party text: keep their * _ ~ ` | [ ] from turning
    into markdown (a '[text](url)' title would render as a masked link)."""
    return _DISCORD_MD_RE.sub(r"\\\1", re.sub(r"\s+", " ", s or "").strip())


def discord_payload(title, detail=None, url=None):
    """'**OPEN: Citadel SWE Intern Fall 2028**\\nTitle · Location\\nurl'. No pings:
    allowed_mentions is empty, so an '@everyone' inside a posting title stays text."""
    head = f"**{_discord_escape(title)}**"
    tail = f"\n{url.strip()}" if url else ""
    mid = f"\n{_discord_escape(detail)}" if detail else ""
    room = DISCORD_LIMIT - len(head) - len(tail)
    if len(mid) > room:
        mid = mid[:max(0, room - 3)].rstrip() + "..." if room > 3 else ""
    return {"content": (head + mid + tail)[:DISCORD_LIMIT], "allowed_mentions": {"parse": []}}


def discord_batch_payload(titles, link):
    """The '+N more' overflow as one message: a bold count, one line per item, the link."""
    titles = list(titles)
    head = f"**+{len(titles)} more**"
    tail = f"\n{link}" if link else ""
    lines = [f"- {_discord_escape(t)}" for t in titles]
    body = ""
    for k in range(len(lines), -1, -1):
        rest = f"\n- ...and {len(lines) - k} more" if k < len(lines) else ""
        body = "".join("\n" + ln for ln in lines[:k]) + rest
        if len(head) + len(body) + len(tail) <= DISCORD_LIMIT:
            break
    return {"content": (head + body + tail)[:DISCORD_LIMIT], "allowed_mentions": {"parse": []}}


def send_discord(payload):
    """POST one message to DISCORD_WEBHOOK. Inert when the secret is unset;
    DRY_RUN prints the message instead. Never prints the webhook URL."""
    hook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not hook:
        return False
    if not _DISCORD_URL_RE.match(hook):
        print("  ! discord: DISCORD_WEBHOOK is not a Discord webhook URL; not sent")
        return False
    first = payload["content"].split("\n", 1)[0]
    if DRY_RUN:
        print("  DRY RUN discord -> " + payload["content"].replace("\n", " | "))
        return True
    for attempt in (1, 2, 3):
        try:
            r = requests.post(hook, json=payload, timeout=20)
            if r.status_code < 300:
                print(f"  discord sent: {first[:80]}")
                return True
            if attempt < 3 and (r.status_code == 429 or r.status_code >= 500):
                wait = 1.0   # 429: the webhook rate limit (~5 messages / 2 s) says how long
                try:
                    wait = float(r.json().get("retry_after") or 1) if r.status_code == 429 else 1.0
                except Exception:  # noqa: BLE001 -- odd body: default wait
                    pass
                time.sleep(min(max(wait, 0.5), 5.0))
                continue
            print(f"  ! discord HTTP {r.status_code}")
            return False
        except Exception as e:  # noqa: BLE001 -- by type only: a requests error's text carries the URL
            print(f"  ! discord attempt {attempt}: {type(e).__name__}")
    return False


def _queue_detail(item):
    """Line 2 of a Discord alert: a queue item's 7th field ('Title · Location')
    when it has one, else its body without the 'Tap to open' sentence."""
    if len(item) > 6 and item[6]:
        return item[6]
    return _TAP_RE.sub("", item[2] or "").strip()[:300]


def _discord_alerts(items, batched=()):
    """Urgent queue items: one message each, then the overflow as one '+N more'
    message linking OPEN_ROLES.md. Inert without DISCORD_WEBHOOK. Returns the
    number of messages sent."""
    if not os.environ.get("DISCORD_WEBHOOK", "").strip() or not (items or batched):
        return 0
    n = sum(bool(send_discord(discord_payload(it[1], _queue_detail(it), it[3]))) for it in items)
    if batched:
        repo = os.environ.get("GITHUB_REPOSITORY", "Alex-Epstein/internship-watcher")
        n += bool(send_discord(discord_batch_payload([it[1] for it in batched],
                                                     f"https://github.com/{repo}/blob/main/OPEN_ROLES.md")))
    return n


# ---- per-role phone pushes for the 2028 cycle (2026-12-06) ----
def _display_company(j, firm_name=""):
    c = (j.get("company") or "").strip()
    return c or re.sub(r"^[^:]+:\s*", "", firm_name or "").strip()


def _role_key_legacy(j):
    """The pre-2026-12-07 key: the URL minus its query string. It collapsed
    every role whose id lives only in the query (jumptrading.com/hr/job?gh_jid=,
    hudsonrivertrading.com/careers/job/?gh_jid=, Greenhouse embed ?token=) into
    ONE key, so after the first such role none of that firm's roles could ever
    buzz. Kept only to migrate state (run_alerts)."""
    u = (j.get("url") or "").strip().lower()
    u = re.sub(r"[?#].*$", "", u)
    u = re.sub(r"/(apply|application)/?$", "", u).rstrip("/")
    u = re.sub(r"^https?://(www\.)?", "", u)
    u = u.replace("job-boards.greenhouse.io/", "boards.greenhouse.io/")
    return u or f"{(j.get('company') or '').lower()}|{(j.get('title') or '').lower()}"


_GH_ID_RE = re.compile(r"[?&]gh_jid=(\d+)|greenhouse\.io/embed/job_app\?(?:[^#]*&)?token=(\d+)"
                       r"|greenhouse\.io/(?!embed/)[\w.-]+/jobs/(\d+)")
_AMZN_ID_RE = re.compile(r"amazon\.jobs/(?:[a-z]{2}(?:-[a-z]{2})?/)?jobs/(\d+)")
_QUERY_ID_RE = re.compile(r"[?&](jid|jobid|job_id|id|reqid|req_id|pid|token)=([\w-]+)")


def _role_key(j):
    """One alert per role, whichever source saw it first. Greenhouse and Amazon
    ids are global, so the board link, the firm's own careers link
    (?gh_jid=...) and a tracker's link all share one key. Otherwise the URL
    minus query string and a trailing /apply, plus the query's job id when the
    path carries none."""
    raw = (j.get("url") or "").strip().lower()
    m = _GH_ID_RE.search(raw)
    if m:
        return f"greenhouse{'-eu' if '.eu.greenhouse' in raw else ''}:{next(g for g in m.groups() if g)}"
    m = _AMZN_ID_RE.search(raw)
    if m:
        return f"amazon:{m.group(1)}"
    u = _role_key_legacy(j)
    if raw and not re.search(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}", u):
        q = _QUERY_ID_RE.search(raw)
        if q:
            u = f"{u}?{q.group(1)}={q.group(2)}"
    return u


_GH_JOB_RE = re.compile(r"greenhouse\.io/([A-Za-z0-9_.-]+)/jobs/(\d+)")
_LEVER_JOB_RE = re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)/([0-9a-f-]{36})")
# 2026-12-08: Amazon, Workday (NVIDIA, Snap, Peak6...), Ashby and SmartRecruiters
# postings get their JD checked too. Amazon tracker rows and Workday listings
# carry no description, so "graduating Winter 2027 or Spring/Summer 2028"
# roles sat in the undated bucket and were emailed.
_WD_JOB_RE = re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?([\w-]+)(/job/[^?#]+)", re.I)
_WDSITE_JOB_RE = re.compile(r"https?://(wd\d+\.myworkdaysite\.com)/(?:[a-z]{2}-[a-z]{2}/)?recruiting/([\w-]+)/([\w-]+)(/job/[^?#]+)", re.I)
_ASHBY_JOB_RE = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f]{8}-[0-9a-f-]{27})", re.I)
_SR_JOB_RE = re.compile(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d{6,})", re.I)
_JD_RES = (_GH_JOB_RE, _LEVER_JOB_RE, _AMZN_ID_RE, _WD_JOB_RE, _WDSITE_JOB_RE, _ASHBY_JOB_RE, _SR_JOB_RE)
_ASHBY_BOARDS = {}   # org -> {job id: job}, one board fetch per org per process


def _jd_supported(url):
    u = url or ""
    return any(rx.search(u.lower() if rx is _AMZN_ID_RE else u) for rx in _JD_RES)


def _fetch_jd(url):
    """Fetch one posting's description and location so a role with no body
    (tracker row, Workday / SmartRecruiters listing) can be checked for its
    graduation window. Returns {"text", "loc", "status"}: status "ok",
    "gone" (unsupported, 404, posting not found) or "retry" (429, 5xx, network)."""
    out = {"text": "", "loc": "", "status": "gone"}
    u = (url or "").strip()

    def get(api, **kw):
        r = requests.get(api, headers=HEADERS, timeout=TIMEOUT, **kw)
        if r.status_code in (401, 403, 429) or r.status_code >= 500:
            out["status"] = "retry"
            return None
        return r.json() if r.ok else None

    try:
        m = _GH_JOB_RE.search(u)
        if m:
            api = "boards-api.eu.greenhouse.io" if ".eu.greenhouse.io" in u.lower() else "boards-api.greenhouse.io"
            d = get(f"https://{api}/v1/boards/{m.group(1)}/jobs/{m.group(2)}?content=true")
            if d:
                out.update(text=d.get("content") or "", loc=(d.get("location") or {}).get("name") or "")
            return dict(out, status="ok") if out["text"] else out
        m = _LEVER_JOB_RE.search(u)
        if m:
            d = get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}")
            if d:
                lists = [f"{l.get('text') or ''} {l.get('content') or ''}" for l in (d.get("lists") or []) if isinstance(l, dict)]
                cats = d.get("categories") or {}
                out.update(text=" ".join([d.get("descriptionPlain") or "", d.get("additionalPlain") or ""] + lists),
                           loc="; ".join(cats.get("allLocations") or []) or cats.get("location") or "")
            return dict(out, status="ok") if out["text"] else out
        m = _AMZN_ID_RE.search(u.lower())
        if m:
            d = get("https://www.amazon.jobs/en/search.json", params={"base_query": m.group(1), "result_limit": 10})
            for j in (d or {}).get("jobs") or []:
                if str(j.get("id_icims")) == m.group(1):
                    out.update(text=_amazon_text(j), loc=j.get("normalized_location") or j.get("location") or "")
            return dict(out, status="ok") if out["text"] else out
        m = _WD_JOB_RE.search(u)
        wd = (f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com", m.group(1), m.group(3), m.group(4)) if m else None
        m = None if wd else _WDSITE_JOB_RE.search(u)
        wd = wd or ((m.group(1), m.group(2), m.group(3), m.group(4)) if m else None)
        if wd:
            host, tenant, site, path = wd
            d = get(f"https://{host}/wday/cxs/{tenant}/{site}{path}")
            jp = (d or {}).get("jobPostingInfo") or {}
            if jp:
                out.update(text=jp.get("jobDescription") or "",
                           loc="; ".join(x for x in [jp.get("location")] + list(jp.get("additionalLocations") or []) if x))
            return dict(out, status="ok") if out["text"] else out
        m = _ASHBY_JOB_RE.search(u)
        if m:
            org = m.group(1).lower()
            if org not in _ASHBY_BOARDS:
                d = get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}?includeCompensation=false")
                if d is None:
                    return out
                _ASHBY_BOARDS[org] = {str(j.get("id")).lower(): j for j in d.get("jobs") or []}
            j = _ASHBY_BOARDS[org].get(m.group(2).lower()) or {}
            locs = [j.get("location")] + [x.get("location") for x in j.get("secondaryLocations") or [] if isinstance(x, dict)]
            out.update(text=j.get("descriptionPlain") or "", loc="; ".join(x for x in locs if x))
            return dict(out, status="ok") if out["text"] else out
        m = _SR_JOB_RE.search(u)
        if m:
            d = get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}")
            if d:
                secs = ((d.get("jobAd") or {}).get("sections") or {})
                out.update(text=" ".join((v or {}).get("text") or "" for k, v in secs.items() if k != "companyDescription"),
                           loc=(d.get("location") or {}).get("fullLocation") or "")
            return dict(out, status="ok") if out["text"] else out
    except Exception as e:  # noqa: BLE001 -- any surprise is a retry, never a crash
        print(f"    jd fetch failed {u[:70]}: {str(e)[:80]}")
        out["status"] = "retry"
    return out


# What a JD says is cached in state as jd::<role key>, reduced to the evidence
# the cycle gate reads: every graduation-window phrase, then the first
# season+year phrase outside them, then the bare years outside them.
# _target_cycle() reads this digest exactly like the full JD (review
# 2026-12-08: a "first matching sentences" digest lost a window that sat in a
# long bullet list).
JD_PREFIX = "jd::"
JD_TTL_DAYS = 45          # re-read a live posting's JD this often
JD_RETRY_DAYS = 3         # an unreadable JD is tried again after this
JD_MAX_TRIES = 6          # failed runs (one try per run) before a role goes ahead unread
# Failures count at most once per this many seconds (2026-12-12): the alerts
# loop polls every ~10 min, so 6 counted runs would be one hour of an ATS blip;
# spaced, going ahead unread still takes ~12 h, about what 6 runs took before.
JD_FAIL_SPACING = 2 * 3600
JD_VERSION = 2            # 2: the digest keeps start dates, drops grad-context years (2026-12-09)
JD_BUDGET = {"seconds": 90.0, "fetches": 150}   # per process; set from config.alerts
_JD_TRIED = set()         # jd:: keys fetched this process: one try per run


def _jd_digest(text, cap=1500):
    """The cycle gate's evidence from a JD, small enough to cache: every
    grad-window phrase, the first season+year phrase outside them, the
    start-date phrases, and the bare years outside a graduation context
    (JD_VERSION 2, 2026-12-09). _target_cycle reads it like the full JD."""
    body = _plain(text)[:10000]
    _, spans = _grad_windows(body)
    parts = [body[a:b].strip() for a, b in spans]
    masked = body
    for a, b in reversed(spans):
        masked = masked[:a] + " " + masked[b:]
    bm = _CYCLE_PHRASE_RE.search(masked)
    if bm:
        parts.append(bm.group(0))
    parts += [masked[a:b].strip(" .;") for a, b in _start_spans(masked)]
    parts += sorted(_term_years(masked))
    return ". ".join(parts)[:cap]


# 2026-12-08, Alex: "No PhD." Amazon's "Robotics Applied Scientist II
# Intern" passes every title gate, but its JD says "we're looking for current
# PhD students" and "are enrolled in a PhD in engineering...". A JD that asks
# for current PhD (or Master's) enrollment drops the role, unless it also
# clearly takes undergraduates (Bachelor's, undergraduate, BS/MS/PhD). Read
# from the JD text the gates already have: the board's content, or the posting
# _verify_with_jd fetched (its verdict is cached as `deg` on the jd:: record).
# up to two words between the verb and the degree ("a full-time", "an accredited"),
# never "or" / "and" (those are lists: "a BS or PhD")
_DEG_ADJ = r"(?:an?\s+|your\s+)?(?:(?!or\b|and\b)[\w-]+\s+){0,2}?"
# 2026-12-09: Voleon's "Research Intern" wants a "Current graduate student in
# a quantitative discipline, expecting to attain a Ph.D. degree in December
# 2027, or anytime in 2028" and got through: "expecting to attain / receive /
# complete", "currently completing" and "graduate with" count as enrollment.
_DEG_VERB = (r"(?:enrolled|pursuing|working\s+towards?"
             r"|expect(?:s|ed|ing)?\s+to\s+(?:attain|receive|complete|earn|obtain|finish|graduate\s+with)"
             r"|(?:currently\s+)?(?:completing|attaining|earning|obtaining|finishing)"
             r"|graduat(?:e|ing)\s+with)\s+(?:in\s+)?")
_PHD = r"\(?(?:m\.?s\.?\s*/\s*)?(?:ph\.?\s?d|doctora(?:l|te))"          # PhD, Ph.D, doctoral, (MS/PhD)
_MS = r"(?:master[\u2019']?s|m\.?s\.?(?=\s+(?:degree|program|in)\b))"
_PHD_REQ_RE = re.compile(
    r"\b(?:" + _DEG_VERB + _DEG_ADJ + _PHD + r"|in\s+" + _DEG_ADJ + _PHD + r"\)?\s+program"
    r"|ph\.?\s?d\.?\s+(?:students?|candidates?)\b|doctoral\s+(?:students?|candidates?)\b"
    # "current graduate student ... Ph.D." in one sentence
    r"|current(?:ly)?\s+(?:an?\s+)?graduate\s+students?\b[^.;]{0,100}?\b(?:ph\.?\s?d|doctora(?:l|te)))")
_MS_REQ_RE = re.compile(
    r"\b(?:" + _DEG_VERB + _DEG_ADJ + _MS + r"|in\s+" + _DEG_ADJ + r"master[\u2019']?s\s+program"
    r"|master[\u2019']?s\s+(?:degree\s+)?(?:students?|candidates?)\b|m\.?s\.?\s+(?:students?|candidates?)\b)")
_UG_OK_RE = re.compile(
    r"\b(?:bachelor|undergrad|sophomores?\b|freshm[ae]n\b|penultimate|class of 20\d\d"
    r"|rising (?:sophomores?|juniors?|seniors?)\b|college (?:students?|juniors?|seniors?|sophomores?)\b"
    r"|(?:juniors?|seniors?)\s*(?:,|/|\band\b|\bor\b)\s*(?:and\s+|or\s+)?(?:juniors?|seniors?|sophomores?|freshm|ph\.?\s?d|master|grad|m\.?s\b)"
    r"|(?:all|any) (?:degree|academic|education(?:al)?) levels?\b"
    r"|b\.?[sa]\.?c?\.?\s*(?:/|,|\bor\b|\band\b)\s*(?:b\.?s|m\.?s|master|ph\.?\s?d)"    # BS/MS/PhD, B.A. or Ph.D.
    r"|b\.?s\.?\s+(?:degree|students?|candidates?|in)\b)")
# "who hold a Bachelor's degree" is a credential a PhD student already has,
# not an opening for undergraduates ("have a bachelor's in progress" is one)
_UG_HELD_RE = re.compile(r"\b(?:hold|holds|have|has|completed|obtained|earned|possess(?:es)?)\s+(?:an?\s+|the\s+|their\s+|your\s+)?(?:\w+\s+)?$")
_UG_INPROGRESS_RE = re.compile(r"[\u2019']?s?\s+(?:degree\s+)?(?:\(?in progress|candidates?|students?|program)")
# not a requirement: "PhD students should apply to the X posting instead",
# "not eligible", "Master's students in a one-year program may apply"
_DEG_REDIRECT_RE = re.compile(
    r"\b(?:should apply|please apply|apply (?:to|for|via) (?:our|the|a)\b|see (?:our|the)\b|visit (?:our|the)\b"
    r"|instead\b|separate (?:posting|role|listing|application|program)|not (?:eligible|open|for)\b"
    r"|may (?:also )?apply\b|(?:are|is) (?:also )?welcome\b|welcome to apply\b|encouraged to apply\b"
    r"|also (?:welcome|encouraged|eligible|considered)\b)")


def _degree_only(text):
    """'phd' or 'masters' when the JD wants current PhD / Master's students
    and nothing in it takes undergraduates; else None. Biased to keep: a
    stray "undergraduate" anywhere rescues the role (a false keep is cheaper
    than a silently dropped role he wanted)."""
    t = _plain(text)[:30000]
    if not t:
        return None
    for m in _UG_OK_RE.finditer(t):
        if not _UG_HELD_RE.search(t[max(0, m.start() - 40):m.start()]) or _UG_INPROGRESS_RE.match(t, m.end()):
            return None
    for kind, rx in (("phd", _PHD_REQ_RE), ("masters", _MS_REQ_RE)):
        for m in rx.finditer(t):
            before = re.split(r"[.!?;]\s", t[max(0, m.start() - 80):m.start()])[-1]
            after = re.split(r"[.!?;]\s", t[m.end():m.end() + 120])[0]
            if not _DEG_REDIRECT_RE.search(f"{before} {after}"):
                return kind
    return None


def _jd_budget_init(config):
    cfg = (config or {}).get("alerts", {})
    JD_BUDGET["seconds"] = float(cfg.get("jd_check_budget_seconds", 90))
    JD_BUDGET["fetches"] = int(cfg.get("jd_check_max_per_run", 150))


def _jd_pre_degree(rec):
    """A readable jd:: record from an older reader: written before the degree
    check existed (no `deg`) or before JD_VERSION (its digest may lack the
    start dates, or count a graduation year as the term). Its verdict holds
    for the run; it is read again to settle."""
    return (isinstance(rec, dict) and "t" in rec and "fail" not in rec
            and ("deg" not in rec or _jd_version(rec) < JD_VERSION))


def _jd_rank(rec):
    """How settled a readable jd:: record is: 0 no degree verdict, 1 an older
    JD_VERSION, 2 current. (merge_remote_alert_state keeps the higher one.)"""
    if not (isinstance(rec, dict) and "t" in rec and "fail" not in rec and "deg" in rec):
        return 0
    return 2 if _jd_version(rec) >= JD_VERSION else 1


def _jd_version(rec):
    try:
        return int(rec.get("v") or 1)
    except (TypeError, ValueError):
        return 1


def _jd_settled(rec, today):
    """A cached jd:: record that can be used as is (None = fetch again)."""
    import datetime as _dt
    if not isinstance(rec, dict):
        return None
    try:
        age = (today - _dt.date.fromisoformat(str(rec.get("d") or ""))).days
    except (ValueError, TypeError):
        return None
    if "fail" in rec:
        return rec if rec["fail"] >= JD_MAX_TRIES and age <= JD_RETRY_DAYS else None
    if "deg" not in rec or _jd_version(rec) < JD_VERSION:
        return None   # read by an older reader (no degree check / JD_VERSION): read once more
    return rec if age <= JD_TTL_DAYS else None


_VAGUE_LOC_RE = re.compile(r"^\s*(\d+\s+locations?|multiple( locations)?|various|see (post|posting|description)|n/?a|tbd)?\s*$", re.I)


def _apply_jd(j, rec):
    j["_jd"] = True
    j.pop("_jd_pending", None)
    if "fail" in rec:
        j["_jd_unread"] = True
    if rec.get("deg"):
        j["_deg_only"] = rec["deg"]
    if rec.get("t"):
        j["content"] = rec["t"]
    loc = (rec.get("loc") or "").strip()
    # only a vague listing location ("2 Locations", blank) is replaced
    if loc and _VAGUE_LOC_RE.match(j.get("location") or ""):
        j["location"] = loc
        j["_jd_loc"] = True


def prune_jd_cache(state, today=None):
    """Drop jd:: records nobody has refreshed in 2x the TTL (closed roles)."""
    import datetime as _dt
    today = today or _dt.date.today()
    def age(v):
        try:
            return (today - _dt.date.fromisoformat(str(v.get("d")))).days
        except (ValueError, TypeError, AttributeError):
            return 10 ** 6   # unreadable stamp: stale
    old = [k for k, v in state.items() if k.startswith(JD_PREFIX) and (not isinstance(v, dict) or age(v) > 2 * JD_TTL_DAYS)]
    for k in old:
        del state[k]
    return len(old)


def _verify_with_jd(jobs, filters, limit=None, state=None, budget=None):
    """Roles with no description (tracker rows, Workday / SmartRecruiters /
    Amazon-tracker listings) get their real JD read before they can be listed,
    emailed or pushed: tracker term labels can be wrong (DRW 'Summer 2028' =
    Dec 2027-Aug 2028 grads) and an undated listing can say "Graduation Year:
    Winter 2027 or Spring/Summer 2028". The JD's location replaces vague ones
    ("2 Locations" was Yerevan). Parallel, under JD_BUDGET (seconds + fetches
    per process). What it read is cached in `state` as jd::<role key>
    (the gate's evidence only, see _jd_digest, plus `deg`, the PhD-only /
    Master's-only verdict of _degree_only), so each posting is fetched about
    once. Every role here, JD fetched or carried by the board, is also dropped
    when its JD wants current PhD / Master's students only (jd-degree:<kind>-only).
    Every drop is logged. A role whose JD is still unread (budget
    hit, or a transient error, one try per run) is kept and tagged
    _jd_pending: run_alerts waits for it.
    Returns (kept, dropped); a dropped job carries _cycle_why."""
    import concurrent.futures as _cf
    import datetime as _dt
    today = _dt.date.today()
    cache = state if state is not None else {}
    need = [j for j in jobs if not j.get("content") and not j.get("_jd") and not j.get("pagewatch")
            and not j.get("bypass_filters") and _jd_supported(j.get("url"))]
    by_key = {}
    for j in need:
        k = JD_PREFIX + _role_key(j)
        old = cache.get(k)
        rec = _jd_settled(old, today)
        if rec is not None:
            _apply_jd(j, rec)
            continue
        if _jd_pre_degree(old):
            # read before the degree check (2026-12-08): its cycle verdict holds
            # now; it is read again (budget allowing) to learn the degree
            _apply_jd(j, old)
        if k not in _JD_TRIED:   # tried earlier this run and unsettled: wait for the next run
            by_key.setdefault(k, []).append(j)
    left_s = JD_BUDGET["seconds"] if budget is None else budget
    n_max = min(JD_BUDGET["fetches"], len(by_key) if limit is None else limit)
    fetch = list(by_key)[:max(0, n_max)] if left_s >= 1 else []
    if fetch:
        t0 = time.time()
        pool = ThreadPoolExecutor(max_workers=8)
        futs = {pool.submit(_fetch_jd, by_key[k][0].get("url") or ""): k for k in fetch}
        done, pending = _cf.wait(futs, timeout=left_s)
        pool.shutdown(wait=False, cancel_futures=True)
        if budget is None:
            JD_BUDGET["seconds"] = max(0.0, JD_BUDGET["seconds"] - (time.time() - t0))
            JD_BUDGET["fetches"] -= len(fetch)
        n_ok = n_fail = 0
        _JD_TRIED.update(fetch)
        for fut in done:
            k = futs[fut]
            try:
                res = fut.result()
            except Exception as e:  # noqa: BLE001
                res = {"status": "retry", "text": "", "loc": ""}
                print(f"    jd check error {k[:60]}: {str(e)[:80]}")
            prev = cache.get(k) if isinstance(cache.get(k), dict) else {}
            if res["status"] == "ok":
                rec = {"d": today.isoformat(), "t": _jd_digest(res["text"]), "loc": (res["loc"] or "")[:200],
                       "deg": _degree_only(res["text"]) or "", "v": JD_VERSION}
                n_ok += 1
            elif "t" in prev and "fail" not in prev:
                n_fail += 1
                if _jd_pre_degree(prev) and res["status"] == "retry":
                    # a transient error: leave the record unsettled so the next run
                    # reads it again (never mark it "not PhD-only" unread); its jobs
                    # already use what it said (above)
                    continue
                # a re-read failed: keep what the JD said ("gone": the degree is moot)
                rec = dict(prev, d=today.isoformat(), deg=prev.get("deg", ""), v=JD_VERSION)
            else:
                tries = int(prev.get("fail", 0) or 0) if "fail" in prev else 0
                now_s = int(time.time())
                if res["status"] == "gone":
                    rec = {"d": today.isoformat(), "fail": JD_MAX_TRIES, "ft": now_s}
                elif "fail" in prev and now_s - int(prev.get("ft") or 0) < JD_FAIL_SPACING:
                    rec = dict(prev)   # failed again within the spacing: not counted
                else:
                    rec = {"d": today.isoformat(), "fail": tries + 1, "ft": now_s}
                n_fail += 1
            cache[k] = rec
            if _jd_settled(rec, today) is not None:
                for j in by_key[k]:
                    _apply_jd(j, rec)
        print(f"  JD check: {len(fetch)} fetched ({n_ok} read, {n_fail} unreadable"
              + (f", {len(pending)} over the time budget" if pending else "") + f") in {time.time() - t0:.0f}s"
              + (f"; {len(by_key) - len(fetch)} left for the next run" if len(by_key) > len(fetch) else ""))
    for j in need:
        if not j.get("_jd"):
            j["_jd_pending"] = True
    kept, dropped = [], []
    for j in jobs:
        if j.get("_jd") and j.get("_jd_loc") and not _is_us_location(j.get("location")):
            _drop("non-US:jd-location", f"{j.get('title', '')} ({j.get('location', '')[:40]})")
            j["_cycle_why"] = "jd-location"
            dropped.append(j)
            continue
        # PhD-only / Master's-only (2026-12-08): the fetched JD's cached verdict,
        # or the board's own description when the role came with one
        deg = j.get("_deg_only") if j.get("_jd") else (_degree_only(j.get("content")) if j.get("content") else None)
        if deg:
            _drop(f"jd-degree:{deg}-only", j.get("title", ""))
            j["_cycle_why"] = f"{deg}-only"
            dropped.append(j)
            continue
        if j.get("_jd") and j.get("content") and filters.get("target_cycle_only", True):
            kind, why, term = _target_cycle(j, filters)
            if kind is None:
                _drop(f"not-target-cycle:jd-{why}", j.get("title", ""))
                j["_cycle_why"] = why
                dropped.append(j)
                continue
            j["_cycle"], j["_cycle_why"], j["_term"] = kind, why, term
        kept.append(j)
    return kept, dropped


def _dedup_prefer_dated(jobs):
    """One job per role key. When a board row says nothing about the cycle but
    a tracker row for the same posting says 2028 (Palantir's Lever JD has no
    year; Simplify tags it Winter/Spring/Summer 2028), keep the dated one."""
    best, order = {}, []
    for j in jobs:
        k = _role_key(j)
        if k not in best:
            best[k] = j
            order.append(k)
            continue
        boards = _job_boards(best[k]) | _job_boards(j)   # per-board baseline: who else saw it
        if best[k].get("_cycle") != "dated" and j.get("_cycle") == "dated":
            if not j.get("content") and best[k].get("content"):
                j = dict(j, content=best[k]["content"])   # keep the JD for the grad-window check
            best[k] = j
        if boards - _job_boards(best[k]):
            best[k] = dict(best[k], _boards=sorted(boards))
    return [best[k] for k in order]


def alerts_role_check(config, filters, budget=None, state=None):
    """Role check for the fast ALERTS_ONLY poll: every top-firm board (shared
    cache with the programs sweep) plus `alert_source` feeds (Simplify,
    OpenQuant), through the same gates as the hourly sweep, JD check included
    (cached in `state`). Returns the jobs."""
    cfg = config.get("alerts", {})
    budget = budget or int(cfg.get("role_check_budget_seconds", 150))
    boards = _role_boards(config)
    t0 = time.time()
    results = _poll_boards(boards, budget=budget, label="roles")
    out, n_raw = [], 0
    for f, jobs in results:
        for j in jobs:
            n_raw += 1
            j.setdefault("company", _display_company(j, f.get("name", "")))
            if _excluded_job(j, f.get("name", ""), filters):
                continue
            if not _is_top_firm(j.get("company")):
                continue
            if not is_relevant(j, filters):
                continue
            if not _is_us_location(j.get("location")):
                _drop("non-US", j.get("title", ""))
                continue
            if filters.get("target_cycle_only", True) and not _is_target_cycle(j, filters):
                continue
            out.append(j)
    n_gated = len(out)
    out, jd_dropped = _verify_with_jd(out, filters, state=state)
    out = _dedup_prefer_dated(out)
    print(f"Role check: {len(boards)} boards/feeds, {n_raw} raw, {len(out)} top-firm target-cycle role(s)"
          + (f" ({len(jd_dropped)} of {n_gated} dropped after JD check)" if jd_dropped else "")
          + f", {int(time.time() - t0)}s")
    return out


def check_tracker_repos(config, state):
    """Push once when a 2028 tracker repo appears (Simplify / vanshb03 /
    speedyapply / NUFT ...). They show up around Jun-Jul and carry the whole
    cycle. Uses GITHUB_TOKEN in Actions (the unauthenticated API allows only
    60/h per IP, shared by every runner). Returns queue items."""
    items = []
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    h = {"Accept": "application/vnd.github+json", "User-Agent": "internship-watcher"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    for repo in config.get("alerts", {}).get("tracker_probes", []):
        key = f"alert::tracker::{repo.lower()}"
        if key in state:
            continue
        try:
            r = requests.get(f"https://api.github.com/repos/{repo}", headers=h, timeout=TIMEOUT)
        except requests.RequestException as e:
            print(f"  x tracker probe {repo}: {e}")
            continue
        if r.status_code == 200:
            state[key] = {"title": repo, "url": f"https://github.com/{repo}"}
            items.append((0, f"NEW 2028 TRACKER LIVE: {repo}"[:110],
                          "A 2028 internship tracker just appeared. Add it as a source (CLAUDE.md) "
                          "and skim it now: early postings land there first.",
                          f"https://github.com/{repo}", key))
        elif r.status_code != 404:
            print(f"  x tracker probe {repo}: HTTP {r.status_code}")
    return items


_SHORTEN = [
    (r"\bsoftware (?:development|developer|engineering|engineer)\b", "SWE"),
    (r"\bquantitative\b", "Quant"), (r"\bmachine learning\b", "ML"),
    (r"\bartificial intelligence\b", "AI"), (r"\binternship\b", "Intern"),
    (r"\bresearcher\b", "Research"), (r"\s*[-\u2013\u2014|,]\s*$", ""),
]


def _short_alert_title(company, title, term=None, prefix="OPEN"):
    """Lock-screen sized: 'OPEN: Citadel SWE Intern Fall 2028'."""
    t = re.sub(r"\s+", " ", title or "").strip()
    for pat, rep_ in _SHORTEN:
        t = re.sub(pat, rep_, t, flags=re.I).strip()
    if term and term.lower() not in t.lower():
        t = f"{t} {term}"
    return f"{prefix}: {company} {t}".strip()[:90]


# ---- known postings that deserve a second look (2026-12-26 audit) ----
# A record used to be final, so a firm that reopens last year's URL for 2028
# (Jane Street, HRT and Citadel Securities links are already on record) could
# never push again. Two signals now decide a known posting again: it was gone
# from the gated list for REOPEN_GAP_DAYS and is back, or it names a target term
# it never had. `last` = last day it passed the gates (rewritten weekly, so the
# state file does not churn); `terms` = every target term seen on it.
REOPEN_GAP_DAYS = 28


def _settled_keys(opps):
    """Postings the tracker already marks applied / dismissed: a widened title
    gate or a repost must not say "apply today" about them (2026-12-26: "Discover
    DRW", applied two weeks before the gate learned the word "discover")."""
    return {_role_key({"url": u}) for o in opps if (o.get("status") or "").lower() in ("applied", "dismissed", "done")
            for u in (o.get("url"), o.get("apply_url")) if u}


def _back_after_gap(rec, today):
    """True when a known posting returns after REOPEN_GAP_DAYS away. Otherwise
    refreshes rec['last'] (records from before this rule fall back to `seen`)."""
    import datetime as _dt
    try:
        away = (today - _dt.date.fromisoformat(rec.get("last") or rec.get("seen") or "")).days
    except (TypeError, ValueError):
        away = None
    if away is not None and away >= REOPEN_GAP_DAYS:
        return True
    if away is None or not rec.get("last") or away >= 7:
        rec["last"] = today.isoformat()
    return False


def _role_term(j):
    """The target term a gated role names: 'Summer 2028', 'dated' when only its
    graduation window fits, '' when undated."""
    return "" if j.get("_cycle", "undated") == "undated" else (j.get("_term") or "dated")


def _names_new_term(rec, j, silent):
    """True when a known role now names a target term it never had. `silent`
    (a path's first run with this rule) only records the term."""
    t, had = _role_term(j), rec.get("terms")
    if not t:
        rec.setdefault("terms", [])
        return False
    new = had is not None and t not in had and "dated" not in had and (t != "dated" or not had)
    if new and not silent:
        return True
    if t not in (had or []):
        rec["terms"] = sorted(set(had or []) | {t})
    return False


# ---- a push that failed waits for the next run (2026-12-26 audit) ----
PUSH_PENDING = "alert::push_pending"


# ---- the daily bundle (2026-12-30) ----
# "My notifications are getting clogged up and I'm going to stop looking", and
# in the same message "I'd rather know absolutely everything". 40 of the 49
# alerts in two weeks were hackathons, events and odd jobs. So only what must be
# acted on today buzzes by itself; the rest is one line each in the 9am push and
# one email. Nothing is dropped. One record per item (never a list), so two runs
# that save at the same time cannot lose one.
QUIET_PREFIX = "alert::quiet::"
_OFF_TARGET_RE = re.compile(r"\b(marketing|business intelligence|business analyst|consult\w*|sales|"
                            r"investment|wealth|recruit\w*|human resources)\b", re.I)


def _opp_is_loud(o):
    """Does this curated entry deserve its own buzz? Whoever added it read the
    page and said so ("alert": "loud" or "quiet"): that answer wins. The rules
    below are only the safety net for an entry with no label, because name
    lists keep misreading names ("Virtual" once hid a SIG event). A trading competition,
    anything a tier-1 quant firm runs, a quant program anywhere, or a role or
    program at any other top firm. Marketing, sales and the like never do."""
    if o.get("alert") in ("loud", "quiet"):
        return o["alert"] == "loud"
    name, kind = o.get("name") or "", o.get("type")
    if _OFF_TARGET_RE.search(name):
        return False
    # the part before ":" or "(" too: "SIG Discovery Event: ... (Virtual, May)"
    # lost its firm to the "virtu" lookalike list
    tier = min(firm_tier(name), firm_tier(re.split(r"[:(]", name)[0]))
    job = bool(o.get("pipeline")) or kind in ("firm-program", "internship")
    return (kind == "trading-competition" or tier == 0 or (job and tier < 3)
            or (kind == "firm-program" and bool(re.search(r"\bquant|\btrading\b", name, re.I))))


def _hold_quiet(state, items, today_iso):
    for _, title, body, url, key in (it[:5] for it in items):
        state[QUIET_PREFIX + key] = {"t": title, "b": body, "u": url or "", "at": today_iso}


def _quiet_waiting(state):
    return sorted((v["at"], k) for k, v in state.items() if k.startswith(QUIET_PREFIX) and not v.get("sent"))


def _push_or_hold(state, title, body, url, priority, tags, filters):
    """notify(), and when ntfy refuses it, hold it for the next run. Before
    this the item was already recorded as alerted, so a failed push was lost."""
    if notify(title, body, url, priority=priority, tags=tags, filters=filters):
        return True
    if os.environ.get("NTFY_TOPIC", "").strip() and not DRY_RUN:
        held = (state.get(PUSH_PENDING) or {}).get("items") or []
        state[PUSH_PENDING] = {"items": (held + [[title, body, url, priority, tags]])[-20:]}
        print(f"  push held for the next run: {title}")
    return False


def _flush_held_pushes(state, filters):
    items = (state.pop(PUSH_PENDING, None) or {}).get("items") or []
    for it in items:
        _push_or_hold(state, *it, filters)


# ---- say so when the watcher goes blind or dies (2026-12-26 audit) ----
def _role_boards(config):
    """Boards the fast role check polls."""
    return [f for f in config.get("firms", [])
            if f.get("enabled", True) and f.get("ats") in ROLE_ATS and not _is_digest_source(f)
            and not f.get("program_board")   # events-only boards: the programs sweep owns them
            and (f.get("alert_source") or (f.get("ats") != "github_json" and _is_top_firm(f.get("name", ""))))]


def check_blind_firms(boards, ok_ids, state, today):
    """Count consecutive polls in which NO board of a firm loaded. Returns
    (newly blind firms, firms back up). A tier-1 firm is reported after 6 failed
    hourly polls, others after 24, then again weekly while it lasts. OpenQuant
    counts as tier-1: it is the only automated source of Citadel's roles."""
    import datetime as _dt
    if not ok_ids:
        return [], []   # nothing loaded at all: our network, not theirs
    firms = {}
    for f in boards:
        if f.get("ats") == "github_json":
            continue
        name = "OpenQuant (Citadel's roles)" if f.get("ats") == "openquant" else \
            _canonical_company(_display_company({"company": f.get("company")}, f.get("name", "")))
        firms.setdefault(name, []).append(_board_id(f) in ok_ids)
    blind, back = [], []
    for name, oks in sorted(firms.items()):
        key = f"alert::blind::{name.lower()}"
        rec = state.get(key)
        if any(oks):
            if rec:
                if rec.get("told"):
                    back.append(name)
                del state[key]
            continue
        rec = dict(rec or {"since": today.isoformat(), "n": 0})
        rec["n"] += 1
        need = 6 if name.startswith("OpenQuant") or firm_tier(name) == 0 else 24
        told = rec.get("told")
        if rec["n"] >= need and (not told or (today - _dt.date.fromisoformat(told)).days >= 7):
            rec["told"] = today.isoformat()
            blind.append(f"{name} (since {rec['since']})")
        state[key] = rec
    return blind, back


def send_heartbeat(state, filters, n_ok, n_boards):
    """One quiet push a day, first poll after 9am local. Its absence is the
    alarm: a dead loop, a changed ntfy topic or a muted app all look like
    "nothing new" otherwise. It carries the daily bundle: everything new that
    did not deserve its own buzz. Sundays it also tests the Discord channel.
    Returns the bundled items (queue tuples) for the email, or None if not sent."""
    import datetime as _dt
    _, local, _ = _local_now(filters)
    day = local.date().isoformat()
    if not n_boards or local.hour < 9 or (state.get("alertbase::heartbeat") or {}).get("at") == day:
        return None
    down = sorted(k.split("::", 2)[2] for k, v in state.items() if k.startswith("alert::blind::") and v.get("told"))
    body = f"{n_ok} of {n_boards} job boards loaded." + (f" Not loading: {', '.join(down)}." if down else "") \
        + " You get this every morning. If it's missing by noon, the watcher is broken."
    keys = [k for _, k in _quiet_waiting(state)]
    title = "Watcher is alive"
    if keys:
        title += f", {len(keys)} smaller thing{'s' * (len(keys) > 1)} new"
        body = "; ".join(state[k]["t"] for k in keys)[:700] + ". Links are in today's email. " + body
    if not notify(title, body, priority="low", tags="white_check_mark", filters=filters):
        return None
    if local.weekday() == 6:
        send_discord(discord_payload("Watcher is alive (Sunday test of this channel)", body))
    state["alertbase::heartbeat"] = {"at": day}
    old = (local.date() - _dt.timedelta(days=30)).isoformat()
    for k in [k for k, v in state.items() if k.startswith(QUIET_PREFIX) and (v.get("sent") or day) < old]:
        del state[k]
    for k in keys:
        state[k]["sent"] = day
    return [(2, state[k]["t"], state[k]["b"], state[k]["u"], k) for k in keys]


def run_alerts(config, filters, state, new_roles=None, roles=None):
    """Decide what deserves a buzz, send it, record it in `state` (mutated).

    1. OPENED: a new program/event posting on any top-firm ATS board
       (sweep_firm_programs) -- Five Rings LINK, IMC Launchpad, Optiver
       FutureFocus... the 'apply within a day' tier.
    2. OPENED: a new opportunities.json entry (added by the scout or a chat).
    3. MAYBE OPENED: a watched Event:/Program: page whose apply/deadline
       keywords changed (pagewatch fingerprint), with a 7-day per-page cooldown.
    4. DEADLINE: unapplied opportunity due in <=3 days and again <=1 day.
    5. ROLES: one push per new top-firm / big-tech 2028-cycle role, with its
       link. `roles` = the hourly sweep's gated roles; when None (the fast
       ALERTS_ONLY poll) the boards are checked here via alerts_role_check.
    6. A 2028 tracker repo appearing (config alerts.tracker_probes).
    7. A top firm whose boards stopped loading, and one quiet daily heartbeat
       (fast poll only).
    First run of each category is a silent baseline (no flood)."""
    import datetime as _dt
    cfg = config.get("alerts", {})
    checked = {"roles": None, "roles_complete": False, "programs": [], "programs_ok": False}
    if not cfg.get("enabled", True):
        return checked
    cap = int(cfg.get("max_per_run", 6))
    today = _dt.date.today()
    queue = []   # (priority_rank, title, body, url, key): each buzzes by itself
    calm = []    # same tuples, for the 9am bundle (see _opp_is_loud)
    bundled = []
    # Within a rank: DUE reminders, then new this run, then firm tier,
    # location, cycle (alert_priority). Keyed by the alert key; items with no
    # entry (pages, hackathons, local events, trackers) count as new and keep
    # their order.
    prio = {}

    _flush_held_pushes(state, filters)

    def baseline(prefix):
        return not any(k.startswith(prefix) for k in state)

    # 1. firm-board programs
    progs_ok = True
    try:
        progs = sweep_firm_programs(config)
    except Exception as e:  # noqa: BLE001
        progs, progs_ok = [], False
        print(f"  x alerts: programs sweep failed: {e}")
    first = baseline("alert::prog::")
    fresh = _fresh_boards(progs, state, "prog", lambda p: f"alert::prog::{p['url'].lower()}")
    n_base, far, settled = 0, [], _settled_keys(_load_opps())
    for p in progs:
        key = f"alert::prog::{p['url'].lower()}"
        again = isinstance(state.get(key), dict) and _back_after_gap(state[key], today)
        if key in state and not again:
            continue
        state[key] = {"title": p["title"], "url": p["url"], "seen": today.isoformat(), "last": today.isoformat()}
        if first or (p.get("_board") in fresh and not again):
            state[key]["baseline"] = True
            n_base += 1
            continue
        if not again and _role_key(p) in settled:
            state[key]["held"] = "tracker"
            _drop("already-settled-in-tracker", p.get("title") or "")
            continue
        # 2026-12-09, the user: "Sydney/London would be sick... true to my rule I
        # should always at least apply." Programs abroad (London, Dublin, Hong
        # Kong, Sydney...) still push, Discord and email, but rank LAST: after
        # every US item, so they are the first to fall into "+N more".
        if intl_rank(p):
            far.append(f"{p['company']}: {p['title']} ({p.get('location') or 'see post'})")
        queue.append((0, _short_alert_title(p["company"], p["title"], prefix="PROGRAM OPEN"),
                      f"{p['title']} ({p.get('location') or 'see post'}). "
                      "Early programs fill in days. Tap to open the posting and apply today.",
                      p.get("apply_url") or p["url"], key, "rotating_light,mortar_board",
                      f"{p['title']} · {p.get('location') or 'see post'}"))
        prio[key] = alert_priority(p, True, p.get("company") or "")
    if fresh:
        print(f"Program alerts: {n_base} posting(s) on {len(fresh)} newly added board(s) recorded silently "
              f"(per-board baseline): {', '.join(sorted(fresh))}")
    if far:
        print(f"Program alerts: {len(far)} new outside the US, queued last: " + " | ".join(far[:5]))
    if progs_ok:
        _mark_boards(state, "prog", _BOARD_OK, today.isoformat())
    checked.update(programs=progs, programs_ok=progs_ok and not POLL_TIMEOUTS.get("programs"))

    # 2. new curated opportunities
    opps = _load_opps()
    first = baseline("alert::opp::")
    for o in opps:
        key = f"alert::opp::{o.get('id')}"
        rec = state.get(key)
        if rec is not None:
            # A record hidden by the whereabouts filter is decided again each
            # run, so a rule change (or a move) still pushes it once.
            if not (isinstance(rec, dict) and rec.get("hidden")) or _hidden_season(o, filters):
                continue
            rec.pop("hidden", None)
        else:
            state[key] = {"title": o.get("name", ""), "url": o.get("url", "")}
        # quiet_add: bulk imports (e.g. a 36-item deep scout) land on the list
        # without 36 buzzes; deadline reminders still fire for them.
        if first or o.get("quiet_add") or (o.get("status") or "").lower() in ("applied", "prepared", "dismissed", "done"):
            continue
        excl = _excluded_company(o.get("name"), filters)
        if excl:
            _drop(f"excluded-company:{excl}", o.get("name", ""))
            continue
        if _opp_state(o, today)[0] == "expired":
            continue
        if _hidden_season(o, filters):
            state[key]["hidden"] = today.isoformat()
            _drop("hidden-whereabouts", o.get("name", ""))
            continue
        dl = f" Due {o['deadline']}." if o.get("deadline") else ""
        rank = 0 if o.get("pipeline") or o.get("type") in ("firm-program", "hackathon", "trading-competition") else 2
        (queue if _opp_is_loud(o) else calm).append((rank, f"NEW: {o['name'][:60]}", f"{(o.get('location') or '')[:50]}.{dl} "
                      f"{(o.get('travel') or '')[:60]}".strip(), o.get("apply_url") or o.get("url"), key))
        prio[key] = alert_priority({"location": o.get("location"), "title": o.get("name")}, True, o.get("name") or "")

    # 3. watched firm/event pages that changed (keyword fingerprints)
    pre = tuple(cfg.get("page_prefixes", ["Event:", "Program:"]))
    pages = [f for f in config.get("firms", []) if f.get("enabled", True) and f.get("ats") == "pagewatch"
             and f.get("watch_keywords") and (f.get("name") or "").startswith(pre)]
    def fp(f):
        try:
            return f, fetch_pagewatch(f)[0]["id"]
        except Exception:  # noqa: BLE001
            return f, None
    with ThreadPoolExecutor(max_workers=10) as pool:
        prints = list(pool.map(fp, pages))
    for f, h in prints:
        if not h:
            continue
        k = f"alertpw::{f['url'].lower()}"
        old = (state.get(k) or {}).get("h")
        last = (state.get(k) or {}).get("sent", "")
        state[k] = {"h": h, "sent": last, "title": f.get("name", "")}
        if old and old != h:
            # Inside the cooldown keep the OLD fingerprint, so the change still
            # pushes when it ends. Saving the new one lost it for good: a typo
            # fix Monday hid "applications open" Thursday (2026-12-26 audit).
            tier = firm_tier(re.sub(r"^[^:]+:\s*", "", f.get("name", "")))
            quiet = 2 if tier == 0 else 7
            if last and (today - _dt.date.fromisoformat(last)).days < quiet:
                state[k]["h"] = old
                continue
            state[k]["sent"] = today.isoformat()
            (queue if tier < 3 else calm).append((1, f"Page changed: {re.sub(r'^[^:]+:\\s*', '', f['name'])[:50]}",
                          "Its apply/deadline wording changed, so it may have just opened. Worth a 1-minute look.",
                          f["url"], k))

    # 3b. hackathons he'd actually go to (his #1). MLH: in-person where he'll be.
    #     Devpost: in-person with >= $5k, or online with >= $25k.
    try:
        hk = []
        def soon(start_iso, place):
            # can't plan a trip to something starting in <5 days (unless it's local)
            d = _days_to(start_iso, today)
            return d is not None and d < 5 and not _is_local(filters, place, today)
        for e in digest_mlh(filters):
            if not e.get("hidden_spring") and not e["online"] and not soon(e.get("starts"), e["location"]):
                hk.append(("mlh", e["id"], e["title"], f"{e['dates']}, {e['location']} (MLH, travel often reimbursed)", e["url"]))
        for h in digest_hackathons(filters):
            if h.get("hidden_spring") or soon(_dp_start_iso(h), h["location"]):
                continue
            # Devpost venues are free text; for a TEXT require positive evidence of
            # US/Canada/Europe (the digest's 'default to US' guess let Harare through).
            if not h["online"] and not (_US_HINT_RE.search(h["location"]) or EU_LOC_RE.search(h["location"])):
                continue
            if (not h["online"] and h["prize"] >= 5000) or (h["online"] and h["prize"] >= 25000):
                hk.append(("dp", h["id"], h["title"], f"{h['prize_cur']}{h['prize']:,} prizes, {h['dates']}, {'online' if h['online'] else h['location']}", h["url"]))
        first = baseline("alert::hack::")
        for src, hid, title, body, url in hk:
            excl = _excluded_company(title, filters)
            if excl:
                _drop(f"excluded-company:{excl}", title)
                continue
            key = f"alert::hack::{src}::{hid}"
            if key in state:
                continue
            state[key] = {"title": title, "url": url}
            if not first:
                calm.append((1, f"HACKATHON: {title[:55]}", body + ". Apps fill fast.", url, key))
    except Exception as e:  # noqa: BLE001
        print(f"  x alerts: hackathon check failed: {e}")

    # 3c. GT Engage events hosted with/for top firms (info sessions, tech talks) or hackathons
    try:
        firm_re = re.compile(r"\b(jane street|citadel|hudson river|hrt|two sigma|d\.? ?e\.? shaw|sig\b|susquehanna|optiver|imc\b|"
                             r"five rings|jump trading|akuna|point72|millennium|google|deepmind|openai|anthropic|nvidia|meta\b|"
                             r"apple|microsoft|amazon|hackathon|hack day|datathon|career fair)\b", re.I)
        first = baseline("alert::gtev::")
        for e in digest_local_events(config, filters):
            if not firm_re.search(f"{e['title']} {e.get('company','')}"):
                continue
            excl = _excluded_company(f"{e.get('company', '')} {e['title']}", filters)
            if excl:
                _drop(f"excluded-company:{excl}", e["title"])
                continue
            key = f"alert::gtev::{e['id']}"
            if key in state:
                continue
            state[key] = {"title": e["title"], "url": e["url"]}
            if not first:
                (queue if firm_tier(e["title"]) == 0 else calm).append((1, f"Near you: {e['title'][:55]}", f"{e.get('starts_full','')[:16].replace('T',' ')}Z at {e.get('location','')[:40]}.", e["url"], key))
    except Exception as e:  # noqa: BLE001
        print(f"  x alerts: local events check failed: {e}")

    # 4. deadline reminders
    for o in opps:
        if (o.get("status") or "").lower() in ("applied", "prepared", "dismissed", "done") or not o.get("deadline"):
            continue
        if _hidden_season(o, filters) or _excluded_company(o.get("name"), filters):
            continue
        d = _days_to(o["deadline"], today)
        if d is None or d < 0:
            continue
        for thr in (3, 1):
            if d <= thr:
                key = f"alert::due{thr}::{o['id']}"
                if key not in state:
                    state[key] = {"title": o["name"]}
                    when = "TODAY" if d == 0 else ("tomorrow" if d == 1 else f"in {d} days")
                    (queue if _opp_is_loud(o) else calm).append((0, f"DUE {when}: {o['name'][:55]}", f"Deadline {o['deadline']}. Not marked applied yet.",
                                  o.get("apply_url") or o.get("url"), key))
                    # A due date is the most apply-now item there is, and a DUE key
                    # fires once: lead rank 0 so it never lands in the "+N more" batch.
                    # (abroad or not: a deadline always leads)
                    prio[key] = (0, -1) + alert_priority({"location": o.get("location")}, False, o.get("name") or "")[2:]
                break

    # 5. new top-firm / big-tech roles in the 2028 cycle, one push each.
    #    Keyed alert::role::<normalized url> so the hourly sweep and the fast
    #    poll never double-buzz. Each path has its own silent baseline marker
    #    (they see different source sets, so a shared one would flood).
    try:
        path = "sweep"
        if roles is None and cfg.get("role_check_in_fast_poll", True):
            roles, path = alerts_role_check(config, filters, state=state), "fast"
            checked.update(roles=roles, roles_complete=not POLL_TIMEOUTS.get("roles"))
        if roles is not None:
            mark = f"alertbase::role::{path}"
            first = mark not in state
            state[mark] = {"at": today.isoformat()}
            rkey = lambda j: f"alert::role::{_role_key(j)}"   # noqa: E731
            fresh = _fresh_boards(roles, state, "role", rkey)
            # a role also reported by an already-known board is not baseline material
            vouched = {rkey(j) for j in roles if not (_job_boards(j) and _job_boards(j) <= fresh)}
            pre, n_held, n_base, n_wait, n_f27 = [], 0, 0, 0, 0
            # 2026-12-07 role-key change (see _role_key_legacy): on each path's
            # first run with the new keys, a role already known under its old
            # key is recorded silently instead of buzzing again.
            mig = f"alertbase::rolekey2::{path}"
            migrating = mig not in state
            n_mig = 0
            tmark = f"alertbase::terms::{path}"
            terms_silent = tmark not in state
            n_again = 0
            for j in _dedup_prefer_dated(roles):
                if j.get("pagewatch") or j.get("bypass_filters"):
                    continue
                comp = _display_company(j)
                if not _is_top_firm(comp):
                    continue
                key = rkey(j)
                prev = state.get(key)
                rec = {"title": f"{comp}: {j.get('title','')}", "url": j.get("url", ""), "seen": today.isoformat(),
                       "last": today.isoformat(), "terms": [t for t in (_role_term(j),) if t]}
                if isinstance(prev, dict) and not first and (
                        _back_after_gap(prev, today) or _names_new_term(prev, j, terms_silent)):
                    rec["terms"] = sorted(set(prev.get("terms") or []) | set(rec["terms"]))
                    pre.append((j, key, rec))
                    n_again += 1
                    continue
                if prev is not None:
                    # held only because its JD could not be read: decide again
                    # (the JD is retried every JD_RETRY_DAYS); anything else is final
                    if isinstance(prev, dict) and prev.get("held") and prev.get("jd") == "unread":
                        pre.append((j, key, {k: v for k, v in prev.items() if k not in ("held", "jd")}))
                    # held under an older Fall 2027 rule: decide again under the current one
                    elif isinstance(prev, dict) and prev.get("held") == "fall-2027" and prev.get("f27v") != F27_RULE:
                        pre.append((j, key, {k: v for k, v in prev.items() if k not in ("held", "f27v")}))
                    continue
                if migrating and f"alert::role::{_role_key_legacy(j)}" in state:
                    state[key] = dict(rec, baseline=True, migrated=True)
                    n_mig += 1
                    continue
                if first or key not in vouched:
                    state[key] = dict(rec, baseline=True)
                    if not first:
                        n_base += 1
                    continue
                pre.append((j, key, rec))
            # Roles with no description: read the real posting's grad window
            # BEFORE deciding (2026-12-08: an undated Amazon / Workday listing
            # can turn out to be the 2027 cycle, or a dated 2028 one). Usually
            # already done upstream and cached (jd::), so this is cheap.
            kept, dropped = _verify_with_jd([c[0] for c in pre], filters, state=state)
            keep_ids = {id(j) for j in kept}
            cand = []
            for j, key, rec in pre:
                if id(j) not in keep_ids:
                    state[key] = dict(rec, dropped=j.get("_cycle_why") or "grad-window")
                elif j.get("_jd_pending"):
                    n_wait += 1   # JD unread (budget / transient error): decide next run, record nothing
                elif not _cycle_alertable(j.get("_cycle", "undated"), filters, today) \
                        and firm_tier(_display_company(j)) != 0:
                    # Tier-1 quant with no year pushes now (2026-12-26): Citadel never
                    # writes the year, and holding it until June would bury a 2028
                    # opening. None of the 32 roles held so far was tier-1.
                    if not (state.get(key) or {}).get("held"):
                        n_held += 1
                    state[key] = dict(rec, held="undated", **({"jd": "unread"} if j.get("_jd_unread") else {}))
                elif fall27_rank(j) and not fall27_pushes(j, _display_company(j)):
                    # Fall 2027 pushes at tier-1 quant anywhere and at any other
                    # top firm in NYC / Chicago / California / a hub city
                    # (fall27_pushes, 2026-12-09). The rest stay in OPEN_ROLES.md
                    # (no push, Discord or email), recorded once per rule version.
                    state[key] = dict(rec, held="fall-2027", f27v=F27_RULE)
                    n_f27 += 1
                else:
                    cand.append((j, key, rec))
            cand.sort(key=lambda c: (alert_priority(c[0], True, _display_company(c[0])),
                                     _display_company(c[0]).lower(), (c[0].get("title") or "").lower()))
            for j, key, rec in cand:
                state[key] = rec
                comp = _display_company(j)
                why = {"grad-window": "grad window fits May 2029", "title": "term in the title",
                       "terms": "tracker term label", "body-cycle": "term in the JD", "body-year": "year in the JD",
                       "start-date": "start date in the JD",
                       "off-cycle-no-year": "off-cycle, no year posted",
                       "no-year": "no year posted, so check which summer it is"}.get(j.get("_cycle_why"), "target cycle")
                queue.append((0, _short_alert_title(comp, j.get("title", ""), j.get("_term")),
                              f"{comp}: {j.get('title','')}. {(j.get('location') or 'location n/a')[:60]}. "
                              f"{why}. Tap to open the posting and apply today.",
                              j.get("url"), key, "rotating_light,briefcase",
                              f"{j.get('title', '')} · {(j.get('location') or 'location n/a')[:120]}"))
                prio[key] = alert_priority(j, True, comp)
            state[mig] = {"at": today.isoformat()}
            state.setdefault(tmark, {"at": today.isoformat()})
            print(f"Role alerts ({path}): {len(roles)} candidate(s), {len(cand)} new"
                  + (" [baseline, silent]" if first else "")
                  + (f", {n_mig} re-keyed silently (role-key migration)" if n_mig else "")
                  + (f", {n_base} on newly added board(s) recorded silently ({', '.join(sorted(fresh))})" if n_base else "")
                  + (f", {n_again} known one(s) reopened or newly dated" if n_again else "")
                  + (f", {n_held} undated held" if n_held else "")
                  + (f", {n_f27} Fall 2027 outside the hub cities listed only" if n_f27 else "")
                  + (f", {len(dropped)} dropped after JD check" if dropped else "")
                  + (f", {n_wait} waiting for their JD" if n_wait else ""))
            # Only boards whose roles THIS path processed: the sweep's own loop,
            # or the fast poll's shared cache. (A board the sweep never reached
            # but the programs poll did must not count as role-baselined.)
            _mark_boards(state, "role", _SWEEP_OK if path == "sweep" else _BOARD_OK, today.isoformat())
    except Exception as e:  # noqa: BLE001
        print(f"  x alerts: role check failed: {e}")

    # 6. a 2028 tracker repo appeared
    try:
        queue.extend(check_tracker_repos(config, state))
    except Exception as e:  # noqa: BLE001
        print(f"  x alerts: tracker probe failed: {e}")

    _hold_quiet(state, calm, today.isoformat())

    # 7. a firm we can no longer see, and the daily sign of life (fast poll only)
    try:
        if checked["roles"] is not None:
            boards = _role_boards(config)
            blind, back = check_blind_firms(boards, _BOARD_OK, state, today)
            link = "https://github.com/%s/blob/main/%s" % (
                os.environ.get("GITHUB_REPOSITORY", "Alex-Epstein/internship-watcher"), NEW_AT_TOP_FILE)
            if blind:
                queue.append((1, f"CAN'T SEE: {', '.join(b.split(' (since')[0] for b in blind)}"[:90],
                              f"Their job boards stopped loading: {', '.join(blind)}. "
                              "Check their careers pages by hand until I say they're back.", link, "alert::blindmsg"))
            if back:
                queue.append((1, f"BACK UP: {', '.join(back)}"[:90],
                              "Their job boards load again. Anything you were waiting to apply to there can go in now.",
                              link, "alert::backmsg"))
            bundled = send_heartbeat(state, filters, sum(_board_id(f) in _BOARD_OK for f in boards), len(boards)) or []
    except Exception as e:  # noqa: BLE001
        print(f"  x alerts: health check failed: {type(e).__name__}: {e}")

    if not queue:
        print("Alerts: nothing new.")
        _sms_alerts(state, filters, [])   # still deliver texts held overnight
        _email_alerts(state, bundled)     # the daily bundle, and an email a failed send held
        return checked
    # abroad last of all (after every US item, whatever its urgency), then
    # urgency, then the ranking (alert_priority)
    def qkey(q):
        p = prio.get(q[4], PRIO_DEFAULT)
        return (p[0], q[0]) + p[1:]
    queue.sort(key=qkey)
    send, rest = queue[:cap], queue[cap:]
    if rest:
        repo = os.environ.get("GITHUB_REPOSITORY", "Alex-Epstein/internship-watcher")
        _push_or_hold(state, f"+{len(rest)} more opportunities", "; ".join(t for _, t, *_ in rest)[:400],
                      f"https://github.com/{repo}/blob/main/OPEN_ROLES.md", "default", "bell", filters)
    # Phones list the newest notification on top, so the pushes go out in
    # reverse: the best item is sent last and sits on top of the stack.
    # Discord and the email read top-down and keep the queue order.
    for item in reversed(send):
        rank, title, body, url, key = item[:5]
        tags = item[5] if len(item) > 5 else "rotating_light"
        _push_or_hold(state, title, body, url, "urgent" if rank == 0 else "high", tags, filters)
    # the same urgent (rank-0) items also go out as a text (email-to-SMS;
    # skipped for Verizon, whose gateway is gone) and to the Discord webhook,
    # the urgent overflow as one "+N more" message (any hour, see send_discord)
    _sms_alerts(state, filters, [(it[1], it[3]) for it in send if it[0] == 0])
    try:
        _discord_alerts([it for it in send if it[0] == 0], [it for it in rest if it[0] == 0])
    except Exception as e:  # noqa: BLE001 -- never lose the state save; type only (no URL)
        print(f"  ! discord alerts failed: {type(e).__name__}")
    # the email: every item of this run's queue, batched ones included, any hour
    emailed = _email_alerts(state, queue + bundled, today.isoformat())
    print(f"Alerts: {len(send)} sent" + (f", {len(rest)} batched" if rest else "")
          + (f", {len(queue)} emailed" if emailed else ""))
    return checked


# ---------------- NEW_AT_TOP_FIRMS.md: every new posting at a top firm ---------------- #
# Gotcha #18 (2026-12-13): "Explore HRT" (Greenhouse wehrtyou 8447676), a
# rolling, travel-paid sophomore program, sat on HRT's board for 2 days. Every
# poll saw it and dropped it: no internship word, no PROGRAM_TITLE_RE word.
# Keyword gates can't foresee every odd name, so this file lists EVERY posting
# first seen in the last 7 days on a top-firm board, whatever the gates did, and
# a scheduled Claude task (new-postings-judge, outside this repo) reads the
# rows that were not pushed with real judgment.
#
# First-seen state is one compact record per board, `seen7::<board id>`:
#   {"base": "<8-hex hashes, space separated>", "new": {hash: "YYYY-MM-DD"}, "n": max count}
# `base` = postings known for 8+ days (or there when the board was first seen),
# `new` = postings first seen in the last 8 days with that date. A posting is
# never "new" twice: known hashes only leave `base` when the record of a
# full-list board (Greenhouse, Lever, Ashby...: the API returns every posting)
# is compacted after growing past twice its largest poll. Paged search boards
# (Workday, Amazon, Eightfold, SIG...) show a capped window that slides, so
# they are never compacted (review 2026-12-13: Snap and Uber sit exactly at
# their page caps). A board's first poll is a silent baseline, and so is a poll
# where more than half the postings (and over 50) are unknown at once (a
# truncated first poll, a role-key or URL change), except postings whose own
# board date (Greenhouse first_published, Ashby publishedAt, Lever createdAt)
# is within the window. A board that fails a run keeps its rows from the
# previous file, so the file does not flap with flaky boards.
NEW_AT_TOP_FILE = "NEW_AT_TOP_FIRMS.md"
NEW_AT_TOP_PREFIX = "seen7::"
NEW_AT_TOP_DAYS = 7          # rows shown
NEW_AT_TOP_KEEP_DAYS = 8     # a hash moves from `new` to `base` after this
NEW_AT_TOP_STALE_DAYS = 90   # a board record untouched this long is dropped
NEW_AT_TOP_SOFT_CAP = 400    # over this many rows, leave out obvious senior full-time titles
NEW_AT_TOP_HARD_CAP = 800    # then the oldest rows go (counted in the file)
NEW_AT_TOP_MASS_NEW = 50     # this many unknown postings at once (and over half the poll): silent
# full-list board APIs (every live posting each poll): safe to compact
_FULL_LIST_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters", "workable", "deshaw", "pinpoint")
NEW_AT_TOP_STAMP = "_Last changed: "
# Boards that belong to a firm (not trackers or aggregators that list many firms).
NEW_AT_TOP_ATS = tuple(a for a in ROLE_ATS if a not in ("github_json", "openquant"))
_TOP_POLLS = {}   # board id -> (firm, jobs): every successful top-firm board poll this process
_SENIOR_RE = re.compile(
    r"\b(?:senior|sr\.?|staff|principal|director|manager|head of|vp|vice president|"
    r"lead|leader|chief|distinguished|partner|executive)\b", re.I)
_STUDENT_RE = re.compile(
    r"\b(?:intern|interns|internship|student|students|university|campus|graduate|grad|new grad|"
    r"early career|early talent|program|programme|summer|co-?op|apprentice|fellow|fellowship|"
    r"scholar|scholarship|insight|discovery|explore|academy|freshman|sophomore|junior)\b", re.I)


def _new_top_board(f):
    """A firm board whose postings NEW_AT_TOP_FIRMS.md tracks (pure)."""
    return (f.get("ats") in NEW_AT_TOP_ATS and not _is_digest_source(f)
            and _is_top_firm(f.get("company") or f.get("name", "")))


def _note_top_poll(f, jobs):
    """Remember a successful poll of a top-firm board for NEW_AT_TOP_FIRMS.md."""
    try:
        if _new_top_board(f):
            _TOP_POLLS[_board_id(f)] = (f, list(jobs))
    except Exception:  # noqa: BLE001 -- bookkeeping must never break a poll
        pass


def _posting_hash(j):
    import hashlib
    return hashlib.sha1(_role_key(j).encode("utf-8")).hexdigest()[:8]


def update_seen7(state, polls, today):
    """Record first-seen dates for the postings of every polled top-firm board
    in `state` (mutated). `polls` = {board id: (firm, jobs)}. Returns
    {(board id, hash): first-seen ISO date} for postings first seen within
    NEW_AT_TOP_KEEP_DAYS (pure apart from `state`)."""
    import datetime as _dt
    t = today.isoformat()
    keep_from = (today - _dt.timedelta(days=NEW_AT_TOP_KEEP_DAYS)).isoformat()
    show_from = (today - _dt.timedelta(days=NEW_AT_TOP_DAYS - 1)).isoformat()
    firsts = {}
    for bid, (f, jobs) in polls.items():
        key = NEW_AT_TOP_PREFIX + bid
        hashes = {}
        for j in jobs:
            if (j.get("url") or j.get("title")):
                hashes.setdefault(_posting_hash(j), j)
        if not hashes:
            continue   # an empty poll says nothing (a broken board returns [])
        def dated(hs):
            """Of hashes `hs`, those the board itself dates inside the window."""
            return {h: hashes[h]["posted"] for h in hs
                    if re.fullmatch(r"\d{4}-\d\d-\d\d", str(hashes[h].get("posted") or ""))
                    and show_from <= hashes[h]["posted"] <= t}
        rec = state.get(key)
        if not isinstance(rec, dict):
            # first poll of this board: silent, except postings the board itself dates recently
            new = dated(hashes)
            state[key] = {"base": " ".join(sorted(set(hashes) - set(new))), "new": new,
                          "n": len(hashes), "at": t}
        else:
            base = set((rec.get("base") or "").split())
            new = dict(rec.get("new") or {})
            n = int(rec.get("n") or 0)
            changed = False
            unknown = [h for h in hashes if h not in base and h not in new]
            if len(unknown) > NEW_AT_TOP_MASS_NEW and len(unknown) > len(hashes) / 2:
                # a mass of "new" postings is a truncated earlier poll or a key change,
                # not a hiring wave: silent like a first poll (board dates still count)
                d = dated(unknown)
                print(f"  ! {NEW_AT_TOP_FILE}: {f.get('name', bid)}: {len(unknown)} of {len(hashes)} postings "
                      f"unknown at once, recorded silently ({len(d)} board-dated in the window kept)")
                base |= set(unknown) - set(d)
                new.update(d)
                unknown = []
                changed = True
            for h in unknown:
                new[h] = t
                changed = True
            for h, d in list(new.items()):
                if d < keep_from:
                    base.add(h)
                    del new[h]
                    changed = True
            if len(hashes) > n:
                n, changed = len(hashes), True
            if (f.get("ats") in _FULL_LIST_ATS and len(base) + len(new) > 2 * n + 100
                    and len(hashes) >= 0.8 * n):
                base &= set(hashes)   # compaction: forget postings long gone
                new = {h: d for h, d in new.items() if h in hashes}
                changed = True
            if changed:
                state[key] = {"base": " ".join(sorted(base)), "new": new, "n": n, "at": t}
        for h, d in state[key]["new"].items():
            if h in hashes and d >= show_from:
                firsts[(bid, h)] = d
    # boards gone from config (or failing for months): drop their records
    stale = (today - _dt.timedelta(days=NEW_AT_TOP_STALE_DAYS)).isoformat()
    for k in [k for k, v in state.items() if k.startswith(NEW_AT_TOP_PREFIX)
              and isinstance(v, dict) and (v.get("at") or "") < stale]:
        if k[len(NEW_AT_TOP_PREFIX):] not in polls:
            del state[k]
    return firsts


def _gate_verdict(j, firm_name, filters):
    """Why the role gates drop this posting, '' when it passes them all
    (pure: drops are captured, not counted, and `j` is not modified)."""
    jj = dict(j)
    jj.setdefault("company", _display_company(jj, firm_name))
    _DROP_CAPTURE.append([])
    try:
        if _excluded_job(jj, firm_name, filters) or not is_relevant(jj, filters):
            return (_DROP_CAPTURE[-1] or ["not-relevant"])[0]
        if not _is_us_location(jj.get("location")):
            return "non-US"
        if filters.get("target_cycle_only", True) and not _is_target_cycle(jj, filters):
            return (_DROP_CAPTURE[-1] or ["not-target-cycle"])[0]
        return ""
    finally:
        _DROP_CAPTURE.pop()


def posting_action(j, f, filters, state):
    """What the watcher did with a top-firm posting, for NEW_AT_TOP_FIRMS.md
    (pure). Returns (pushed?, text)."""
    url = (j.get("url") or "").strip()
    labelled = bool(f.get("program_board") or j.get("program"))
    prog = state.get(f"alert::prog::{url.lower()}") if url else None
    if isinstance(prog, dict):
        return (False, "program, recorded silently (board baseline)") if prog.get("baseline") else (True, "PUSHED as program")
    role = state.get(f"alert::role::{_role_key(j)}")
    if isinstance(role, dict):
        if role.get("dropped"):
            return False, f"dropped after JD check: {role['dropped']}"
        if role.get("held"):
            return False, f"held ({role['held']}), listed in OPEN_ROLES.md"
        if role.get("baseline"):
            return False, "role, recorded silently (baseline)"
        return True, "PUSHED as role"
    firm_name = f.get("name", "")
    excl = _excluded_company(_display_company(j, firm_name), filters)
    if excl:
        return False, f"dropped: excluded-company:{excl}"
    if _is_program_posting(j.get("title", ""), j.get("metadata", ""), labelled=labelled):
        if f.get("ats") not in PROGRAM_ATS:
            return False, "program-like title; the programs sweep does not poll this board"
        return False, "program title, not pushed yet"
    if f.get("program_board"):
        return False, "dropped: program-board exclusion"
    why = _gate_verdict(j, firm_name, filters)
    if why:
        return False, f"dropped: {why}"
    return False, "passed the role gates, not pushed (JD check pending or undated)"


def new_at_top_rows(polls, firsts, filters, state):
    """Rows for NEW_AT_TOP_FIRMS.md (pure): one per posting first seen in the
    window, deduped by role key across boards."""
    rows, seen = [], set()
    for bid, (f, jobs) in polls.items():
        for j in jobs:
            h = _posting_hash(j)
            d = firsts.get((bid, h))
            if not d:
                continue
            rk = _role_key(j)
            if rk in seen:
                continue
            seen.add(rk)
            pushed, action = posting_action(j, f, filters, state)
            labels = " | ".join(x for x in (j.get("department"), j.get("metadata")) if x)
            labels = re.sub(r"[\[\]']", "", labels)
            rows.append({"date": d, "firm": _canonical_company(_display_company(j, f.get("name", ""))),
                         "title": j.get("title", ""), "location": j.get("location", ""),
                         "url": (j.get("url") or "").strip(), "labels": labels[:80],
                         "pushed": pushed, "action": action})
    # not pushed first, then newest first, then firm tier and name
    rows.sort(key=lambda r: (firm_tier(r["firm"]), r["firm"].lower(), r["title"].lower()))
    rows.sort(key=lambda r: r["date"], reverse=True)
    rows.sort(key=lambda r: r["pushed"])
    return rows


def _obvious_senior(title):
    return bool(_SENIOR_RE.search(title or "")) and not _STUDENT_RE.search(title or "")


def _cell(s):
    return " ".join(_md(s).split())   # one line: a newline in a title would break the table


def render_new_at_top(rows, stamp, failed=(), today=None, cap=NEW_AT_TOP_SOFT_CAP, hard_cap=NEW_AT_TOP_HARD_CAP):
    """NEW_AT_TOP_FIRMS.md body (pure). `rows` must be in display order
    (not pushed first, newest first); a row with `_line` is carried over
    verbatim from the previous file (its board was not polled this run)."""
    n_senior = n_cut = 0
    if len(rows) > cap:
        kept = [r for r in rows if r["pushed"] or not _obvious_senior(r["title"])]
        n_senior = len(rows) - len(kept)
        rows = kept
    if len(rows) > hard_cap:
        # oldest go first, pushed before not pushed
        order = sorted(range(len(rows)), key=lambda i: (not rows[i]["pushed"], rows[i]["date"]))
        cut = set(order[:len(rows) - hard_cap])
        n_cut = len(cut)
        rows = [r for i, r in enumerate(rows) if i not in cut]
    todo = [r for r in rows if not r["pushed"]]
    done = [r for r in rows if r["pushed"]]

    def table(rs):
        out = ["| First seen | Firm | Title | Location | Board labels | Watcher |",
               "|---|---|---|---|---|---|"]
        for r in rs:
            if r.get("_line"):
                out.append(r["_line"])
                continue
            title = f"[{_cell(r['title'])}]({r['url']})" if r["url"] else _cell(r["title"])
            out.append(f"| {r['date']} | {_cell(r['firm'])} | {title} | {_cell(r['location'][:60])} | "
                       f"{_cell(r['labels'])} | {_cell(r['action'])} |")
        return out

    lines = ["# New postings at top firms (last 7 days)", "",
             "Every posting first seen in the last 7 days on a top-firm job board the watcher polls "
             "(quant + big tech), whatever the keyword gates decided. The watcher only pushes what its "
             "gates recognize; odd names (\"Explore HRT\", gotcha #18) slip through them, so the rows that "
             "were NOT pushed are read by a scheduled Claude judge. Titles and links are public postings.", "",
             f"{NEW_AT_TOP_STAMP}{stamp}. {len(rows)} posting(s): {len(todo)} not pushed, {len(done)} pushed."
             + (f" {n_senior} obvious senior / staff / manager full-time title(s) left out (over {cap} rows)."
                if n_senior else "")
             + (f" {n_cut} oldest row(s) left out (over {hard_cap})." if n_cut else ""), ""]
    if failed:
        lines += [f"Boards not polled this run (their rows are carried over from the previous run): "
                  f"{', '.join(sorted(failed))}.", ""]
    lines += [f"## Not pushed: judge these ({len(todo)})", ""] + (table(todo) if todo else ["None."]) + [""]
    lines += [f"## Already pushed ({len(done)})", ""] + (table(done) if done else ["None."]) + [""]
    return "\n".join(lines)


_NEW_ROW_RE = re.compile(r"^\| (\d{4}-\d\d-\d\d) \| ([^|]*) \| (.*?)\((https?://[^)\s]*)\)")


def carried_rows(prev_text, firms, have_urls, show_from):
    """Rows of the previous NEW_AT_TOP_FIRMS.md for `firms` (display names of
    boards not polled this run), still inside the window and not already
    listed (pure). Kept verbatim so a flaky board doesn't flap the file."""
    out, pushed = [], False
    for ln in (prev_text or "").splitlines():
        if ln.startswith("## "):
            pushed = ln.startswith("## Already pushed")
            continue
        m = _NEW_ROW_RE.match(ln)
        if not m:
            continue
        date, firm, url = m.group(1), m.group(2).strip(), m.group(4)
        if firm in firms and date >= show_from and url not in have_urls:
            out.append({"date": date, "firm": firm, "title": m.group(3).strip(" ["), "location": "", "url": url,
                        "labels": "", "pushed": pushed, "action": "", "_line": ln})
            have_urls.add(url)
    return out


def write_new_at_top(state, filters, config, path=None, polls=None, today=None):
    """Update first-seen state and rewrite NEW_AT_TOP_FIRMS.md when its
    content (not the stamp) changed. Returns True when written."""
    import datetime as _dt
    # a snapshot: a timed-out _poll_boards worker may still add a board later
    polls = dict(_TOP_POLLS if polls is None else polls)
    today = today or _dt.date.today()
    firsts = update_seen7(state, polls, today)
    if not path:
        return False
    rows = new_at_top_rows(polls, firsts, filters, state)
    expected = {_board_id(f): f for f in config.get("firms", [])
                if f.get("enabled", True) and _new_top_board(f)}
    failed = [f.get("name", "") for bid, f in expected.items() if bid not in polls]
    try:
        with open(path, encoding="utf-8") as fh:
            prev = fh.read()
    except OSError:
        prev = ""
    if failed and prev:
        firms = {_canonical_company(_display_company({}, f.get("company") or f.get("name", "")))
                 for bid, f in expected.items() if bid not in polls}
        show_from = (today - _dt.timedelta(days=NEW_AT_TOP_DAYS - 1)).isoformat()
        extra = carried_rows(prev, firms, {r["url"] for r in rows}, show_from)
        if extra:
            rows = rows + extra
            rows.sort(key=lambda r: (firm_tier(r["firm"]), r["firm"].lower(), r["title"].lower()))
            rows.sort(key=lambda r: r["date"], reverse=True)
            rows.sort(key=lambda r: r["pushed"])
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    body = render_new_at_top(rows, stamp, failed, today)

    def strip(text):
        return "\n".join(ln for ln in text.splitlines() if not ln.startswith(NEW_AT_TOP_STAMP)).strip()
    if prev and strip(prev) == strip(body):
        print(f"{path} unchanged ({len(rows)} row(s)).")
        return False
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body.rstrip("\n") + "\n")
    print(f"{path} written: {len(rows)} new posting(s) at top firms, {sum(not r['pushed'] for r in rows)} not pushed"
          + (f"; {len(failed)} board(s) not polled" if failed else ""))
    return True


def _new_at_top_safe(state, filters, config):
    """Both the hourly sweep and the alerts poll, after run_alerts (so this
    run's push decisions are in state). Never fatal."""
    try:
        write_new_at_top(state, filters, config, path=_new_at_top_path())
    except Exception as e:  # noqa: BLE001 -- a render bug must never lose the state save
        print(f"  x {NEW_AT_TOP_FILE} update failed: {type(e).__name__}: {str(e)[:120]}")


def _new_at_top_path():
    """NEW_AT_TOP_FIRMS.md normally; in DRY_RUN only when NEW_AT_TOP_PATH names a scratch file."""
    p = os.environ.get("NEW_AT_TOP_PATH")
    return p or (None if DRY_RUN else NEW_AT_TOP_FILE)


def alerts_only():
    """Fast path (~1-2 min) run every ~30 min: poll boards/pages/feeds, push,
    text and email Alex (run_alerts). No full internship sweep. State saved
    like any other run."""
    config = load_json(CONFIG_FILE, None) or {}
    filters = config.get("filters", {})
    state = load_json(SEEN_FILE, {}) or {}
    _jd_budget_init(config)
    checked = run_alerts(config, filters, state) or {}
    prune_jd_cache(state)
    # The "+N more" push links to OPEN_ROLES.md, and GitHub fires only a few
    # hourly sweeps a day, so this fast poll refreshes it too (2026-12-07: the
    # file was 5 h stale and still showed pre-gate roles). Only from a complete
    # role check, or a timed-out board would silently shrink the list.
    out_path = _open_roles_path()
    if out_path and checked.get("roles") is not None:
        if checked.get("roles_complete") and checked.get("programs_ok"):
            import datetime as _dt
            try:
                write_open_roles(checked["roles"], filters, checked["programs"],
                                 _recent_page_changes(state, _dt.date.today()), path=out_path, state=state)
            except Exception as e:  # noqa: BLE001 -- a render bug must never lose the state save
                print(f"  x {OPEN_ROLES_FILE} write failed: {e}")
        else:
            print(f"{OPEN_ROLES_FILE} not rewritten (role or program poll incomplete this run).")
    _new_at_top_safe(state, filters, config)
    try:
        probe_greenhouse_boards(config, state)
    except Exception as e:  # noqa: BLE001 -- a probe bug must never lose the state save
        print(f"  x board probe failed: {e}")
    _print_drop_summary()
    if not DRY_RUN:
        save_json(SEEN_FILE, state)
    print(f"Alerts-only run done; state {len(state)} keys.")


_ALERT_STATE_PREFIXES = ("alert::", "alertbase::", "alertpw::")
_PENDING_KEYS = ("alert::sms_pending", "alert::email_pending", PUSH_PENDING)


def merge_remote_alert_state(state, remote=None):
    """The hourly sweep loads seen_jobs.json at its start and decides alerts
    ~20 min later; a fast ALERTS_ONLY run may have pushed, texted and emailed
    in between and committed its state. Before run_alerts, take the latest
    committed alert records (they are newer than ours) and any jd:: records we
    lack, so the same item is never pushed or emailed twice. In Actions only
    (or with `remote` given, for tests); best effort, never fatal."""
    if remote is None:
        if DRY_RUN or os.environ.get("GITHUB_ACTIONS") != "true":
            return 0
        import subprocess
        try:
            subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True, timeout=60, capture_output=True)
            sha = subprocess.run(["git", "rev-parse", "origin/main"], check=True, timeout=60,
                                 capture_output=True, text=True).stdout.strip()
            out = subprocess.run(["git", "show", f"{sha}:{SEEN_FILE}"], check=True, timeout=60,
                                 capture_output=True).stdout
            remote = json.loads(out)
            # save_state.py merges alert records against this snapshot, so a
            # record we only copied here never overrides a newer one the alerts
            # loop commits before our save (2026-12-12).
            with open(os.path.join(".git", "alert-merge-base"), "w") as f:
                f.write(sha)
        except Exception as e:  # noqa: BLE001
            print(f"  ! remote alert-state merge skipped: {str(e)[:100]}")
            return 0
    n = 0
    for k, v in remote.items():
        newer_jd = k.startswith(JD_PREFIX) and (k not in state or _jd_rank(v) > _jd_rank(state.get(k)))
        if (k.startswith(_ALERT_STATE_PREFIXES) and state.get(k) != v) or newer_jd:
            state[k] = v
            n += 1
    for k in _PENDING_KEYS:   # sent and cleared by the other run since we loaded
        if k in state and k not in remote:
            del state[k]
            n += 1
    if n:
        print(f"Merged {n} newer alert record(s) from the committed state (a fast poll ran meanwhile)")
    return n


def _print_drop_summary():
    if DROP_COUNTS:
        top = sorted(DROP_COUNTS.items(), key=lambda kv: -kv[1])
        print("Filter drops this run: "
              + ", ".join(f"{k}={v}" for k, v in top[:16]))
        for k, _ in top[:8]:
            print(f"    e.g. {k}: " + " | ".join(DROP_SAMPLES[k]))
    if NOTE_COUNTS:
        print("Kept but doubtful (logged, not dropped): "
              + ", ".join(f"{k}={v} e.g. {' | '.join(NOTE_SAMPLES[k])}" for k, v in NOTE_COUNTS.items()))


def main():
    if os.environ.get("ALERTS_ONLY") == "1":
        alerts_only()
        return
    if os.environ.get("DIGEST_MODE") == "1":
        send_weekly_digest()
        return

    config = load_json(CONFIG_FILE, None)
    if not config:
        print(f"ERROR: {CONFIG_FILE} is missing or invalid.", file=sys.stderr)
        sys.exit(1)
    probs = validate_config(config)
    if probs:
        print("CONFIG PROBLEMS:\n  " + "\n  ".join(probs[:30]), file=sys.stderr)
        if any("unknown ats" in p or "missing or empty" in p for p in probs):
            sys.exit(2)

    filters = config.get("filters", {})
    top_only = bool(filters.get("top_firms_only"))
    fall_only = bool(filters.get("fall_2027_only"))
    cycle_only = bool(filters.get("target_cycle_only"))
    narrowed = top_only or fall_only or cycle_only
    if narrowed:
        print(f"NARROWED SWEEP: top_firms_only={top_only} target_cycle_only={cycle_only}"
              f" fall_2027_only={fall_only} ({len(TOP_FIRMS)} firms on the top list)")
    seen = load_json(SEEN_FILE, {}) or {}
    first_run = len(seen) == 0
    _jd_budget_init(config)
    # Switching the cycle gate makes every open role "unseen" at once (logged
    # as a baseline; run_alerts' own per-path baseline keeps the phone quiet).
    mode_mark = "mode::target_cycle_2028" if cycle_only else None
    mode_baseline = bool(mode_mark) and not first_run and mode_mark not in seen

    current = {}        # key -> job (everything relevant right now)
    grouped_new = {}    # firm -> [jobs] (relevant AND not seen before)
    sigs_this_run = {}     # company|title|location -> gkey, for cross-source dedup

    # Hard ceiling on the whole sweep. If we blow through it, stop polling and
    # send what we have -- an email with most of the roles beats no email.
    run_budget = int(os.environ.get("RUN_BUDGET_SECONDS", "1500"))
    started = time.time()
    sweep_complete = True
    n_pw_skipped = 0

    for firm in config.get("firms", []):
        if not firm.get("enabled", True):
            continue
        # In narrowed mode the competition/program sources are Sunday's job --
        # polling them hourly would spam the role email with page-change pings.
        # RSS discovery feeds too: their items are news, not roles ("Google News"
        # even matches the big-tech list), and the digest owns them.
        if narrowed and (_is_digest_source(firm) or firm.get("ats") == "rss"):
            continue
        # Events-only boards hold programs, not roles: the programs sweep (digest
        # section 4, PROGRAM OPEN pushes, OPEN_ROLES programs list) owns them.
        if firm.get("program_board"):
            print(f"  - {firm.get('name', '?')}: program board, left to the programs sweep")
            continue
        # A watched page has no company, so the top-firm gate below judges it by
        # its config name and drops every non-top one. Don't fetch those at all
        # (audit 2026-12-10: 133 such pages, minutes of every sweep).
        if top_only and firm.get("ats") == "pagewatch" and not _is_top_firm(firm.get("company") or firm.get("name", "")):
            n_pw_skipped += 1
            continue
        if time.time() - started > run_budget:
            print("  ! run budget hit -- skipping remaining sources this run")
            sweep_complete = False
            break
        name = firm.get("name", "?")
        fetcher = FETCHERS.get(firm.get("ats"))
        if not fetcher:
            print(f"  - {name}: skipped (unknown ats '{firm.get('ats')}')")
            continue
        if top_only and firm.get("ats") == "autodiscover":
            firm = dict(firm, top_only=True)
        try:
            jobs = fetcher(firm)
        except Exception as e:  # noqa: BLE001 -- skip any firm that errors, never crash
            print(f"  x {name} skipped: {e}")
            continue
        bid = _board_id(firm)
        _SWEEP_OK.add(bid)
        _note_top_poll(firm, jobs)
        for j in jobs:
            j["_board"] = bid
            if firm.get("company"):
                j.setdefault("company", firm["company"])

        relevant = [j for j in jobs if j.get("bypass_filters")
                    or (not _excluded_job(j, name, filters) and is_relevant(j, filters))]
        # US-only (Alex, 2026-07-22): drop clearly-non-US roles from everything
        # downstream (email, TOP_PICKS, OPEN_ROLES). Keep bypass alerts as-is.
        us_relevant = [j for j in relevant
                       if j.get("bypass_filters") or _is_us_location(j.get("location"))]
        n_drop = len(relevant) - len(us_relevant)
        relevant = us_relevant

        # Top-firm / cycle narrowing. Applied to bypass items too -- otherwise a
        # pagewatch alert would sail past the gates.
        n_nontop = n_notfall = n_not2028 = n_jd = 0
        if top_only:
            kept = [j for j in relevant if _is_top_firm(j.get("company") or name)]
            n_nontop = len(relevant) - len(kept)
            relevant = kept
        if fall_only:
            # A top firm's careers page changing is worth knowing even though a
            # "Page changed" alert carries no cycle text, so pagewatch is exempt.
            kept = [j for j in relevant
                    if j.get("pagewatch") or _is_fall_2027(j)]
            n_notfall = len(relevant) - len(kept)
            relevant = kept
        if cycle_only:
            # Target-cycle gate (2026-12-06: Fall 2027 through Fall 2028). Pagewatch exempt.
            kept = [j for j in relevant if j.get("pagewatch") or _is_target_cycle(j, filters)]
            n_not2028 = len(relevant) - len(kept)
            # Roles with no description (tracker rows, Workday, Amazon-tracker
            # links...) get their real JD's grad window checked (DRW trap;
            # Amazon "Graduation Year: Winter 2027 or Spring/Summer 2028").
            # Cached in state as jd::, so each posting is fetched about once.
            kept, dropped = _verify_with_jd(kept, filters, state=seen)
            n_jd = len(dropped)
            relevant = kept
        for j in relevant:
            # Direct-board fetchers carry no company; role pushes need one.
            j.setdefault("company", _display_company(j, name))
            j["clearance"] = is_clearance(j, filters)
        n_clear = sum(1 for j in relevant if j["clearance"])
        print(f"  ok {name}: {len(jobs)} jobs, {len(relevant)} relevant"
              + (f" ({n_clear} clearance/US-citizen)" if n_clear else "")
              + (f" [-{n_drop} non-US]" if n_drop else "")
              + (f" [-{n_nontop} not-top-firm]" if n_nontop else "")
              + (f" [-{n_notfall} not-fall-2027]" if n_notfall else "")
              + (f" [-{n_not2028} not-target-cycle]" if n_not2028 else "")
              + (f" [-{n_jd} after JD check: 2027 grad window / non-US / PhD-only]" if n_jd else ""))
        for j in relevant:
            url = (j.get("url") or "").strip().lower()
            gkey = url if url else f"{name}:{j['id']}"
            # Pagewatch is a CHANGE detector: fold the content digest into the
            # key so an edited page counts as new. Keyed by URL alone it would
            # alert exactly once ever and then go silent forever.
            if j.get("pagewatch"):
                gkey = _pw_key(url, j["id"])
            # secondary dedup: same company+title+location from a different URL
            sig = "|".join([
                (j.get("company") or name).lower().strip(),
                (j.get("title") or "").lower().strip(),
                (j.get("location") or "").lower().strip(),
            ])
            if gkey in current or (not j.get("bypass_filters") and sig in sigs_this_run):
                kept = (current.get(gkey) or current.get(sigs_this_run.get(sig, "")) or {}).get("job")
                if kept is not None and j.get("_board"):
                    # remember the co-reporter: a role a known board also lists
                    # is not baseline material for a brand-new board
                    kept["_boards"] = sorted(_job_boards(kept) | {j["_board"]})
                continue
            sigs_this_run[sig] = gkey
            current[gkey] = {"src": name, "job": j}
            if gkey not in seen:
                grouped_new.setdefault(name, []).append(j)
        time.sleep(0.3)  # be polite between firms
    if n_pw_skipped:
        print(f"  - {n_pw_skipped} watched page(s) of non-top firms not fetched (top_firms_only)")

    # Remember everything currently relevant (merge so closed roles stay "seen")
    new_seen = dict(seen)
    for gkey, rec in current.items():
        # keep extra fields (a page's `changed` stamp) on keys seen before
        new_seen[gkey] = dict(seen.get(gkey) or {}, title=rec["job"]["title"], url=rec["job"].get("url", ""))
    import datetime as _dt
    today = _dt.date.today()
    n_pages = _mark_page_changes(current, seen, new_seen, today.isoformat())
    if n_pages:
        print(f"Watched pages changed this run: {n_pages}")

    if mode_mark:
        new_seen[mode_mark] = {"title": "2028 cycle gate switched on", "url": ""}
    # 2026-12-08: no per-sweep role email any more. It listed every new
    # relevant role, undated ones included (Amazon / NVIDIA interns whose JDs
    # said 2027 grads), while the phone held them back. The email now comes
    # from run_alerts and carries exactly the push-worthy items (same gates as
    # the pushes). Everything relevant is still listed in OPEN_ROLES.md.
    total_new = sum(len(v) for v in grouped_new.values())
    print(f"New relevant roles this run: {total_new}" + (" (first run: baseline)" if first_run or mode_baseline else "")
          + ". Listed in OPEN_ROLES.md; push-worthy ones are pushed and emailed by the alerts step.")
    n_pruned = prune_jd_cache(new_seen, today)
    if n_pruned:
        print(f"JD cache: {n_pruned} stale jd:: record(s) pruned")

    # Only rewrite the snapshot after a FULL sweep -- a budget-truncated run
    # would shrink the file to just the sources it reached.
    out_path = _open_roles_path()
    if sweep_complete and out_path:
        try:
            programs = sweep_firm_programs(config)   # cached: run_alerts reuses these polls
        except Exception as e:  # noqa: BLE001
            programs = []
            print(f"  x programs sweep for {OPEN_ROLES_FILE} failed: {e}")
        try:
            write_open_roles([rec["job"] for rec in current.values()], filters, programs,
                             _recent_page_changes(new_seen, today), path=out_path, state=new_seen)
        except Exception as e:  # noqa: BLE001 -- a render bug must never lose the state save
            print(f"  x {OPEN_ROLES_FILE} write failed: {e}")
        if not DRY_RUN:
            write_top_picks(current, filters)
    else:
        print(f"{OPEN_ROLES_FILE} not rewritten ({'partial sweep' if not sweep_complete else 'dry run; set OPEN_ROLES_PATH to preview'}).")

    # NOTE: the weekly digest is NOT triggered from here. It runs as its own
    # scheduled job via DIGEST_MODE=1 (see send_weekly_digest). Firing it from
    # inside the sweep too would double-email on any Sunday 13:00 UTC run.

    merge_remote_alert_state(new_seen)
    try:
        run_alerts(config, filters, new_seen,
                   roles=[rec["job"] for rec in current.values()])
    except Exception as e:  # noqa: BLE001 -- an alert bug must never lose the state save
        print(f"  x alerts failed: {e}")

    _new_at_top_safe(new_seen, filters, config)
    _print_drop_summary()
    if DRY_RUN:
        print(f"DRY RUN: state not saved ({len(new_seen)} key(s) would be).")
        return
    save_json(SEEN_FILE, new_seen)
    print(f"State saved: {len(new_seen)} known role(s).")


if __name__ == "__main__":
    main()
