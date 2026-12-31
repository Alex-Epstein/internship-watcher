"""Pure-function regression tests. No network. Run: python -m pytest -q"""
import datetime as dt
import json
import re
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import watcher as w  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json")))
FILTERS = CFG["filters"]


# ---------------- config / data integrity ----------------
def test_config_validates():
    probs = w.validate_config(CFG)
    assert probs == [], "\n".join(probs)


def test_opportunities_validate():
    opps = json.load(open(os.path.join(ROOT, "opportunities.json")))["opportunities"]
    probs = w.validate_opportunities(opps)
    assert probs == [], "\n".join(probs)


def test_every_firm_routes_to_a_fetcher():
    for f in CFG["firms"]:
        assert f.get("ats") in w.FETCHERS, f["name"]


# ---------------- hourly sweep gates ----------------
def test_us_location_gate():
    keep = ["New York, NY", "Radnor, PA", "", "Albuquerque, New Mexico", "Indianapolis, Indiana", "London / New York", "Remote - US"]
    drop = ["Europe", "Munich", "Singapore", "Mexico, Monterrey", "Toronto", "CAD Remote – ON", "Suzhou - Jiangsu, China"]
    assert all(w._is_us_location(x) for x in keep)
    assert not any(w._is_us_location(x) for x in drop)


def test_fall_2027_gate():
    yes = [("Fall 2027 Software Engineer Intern", ""), ("Fall Analyst Program", ""), ("Software Engineer Intern", "We hire each fall 2027 cohort")]
    no = [("Fall 2026 Software Engineer Intern", ""), ("Summer 2027 Software Engineering Intern", ""), ("Waterfall Data Engineer Intern", ""), ("Software Engineer Intern", "prices fall when vol spikes in 2027")]
    assert all(w._is_fall_2027({"title": t, "content": c}) for t, c in yes)
    assert not any(w._is_fall_2027({"title": t, "content": c}) for t, c in no)


def test_top_firm_gate():
    assert all(w._is_top_firm(c) for c in ["Citadel", "Jane Street", "Google DeepMind", "OpenAI", "Walleye Capital", "PDT Partners",
                                           "janestreet", "wehrtyou", "drweng", "SIG", "IMC Trading", "Meta", "Big Tech: Apple"])
    assert not any(w._is_top_firm(c) for c in ["eulerity", "acds", "harman", "Stevens Capital Management",
                                               "Simcorp", "Metaview", "Sigma Computing"])
    assert w._is_quant_firm("Two Sigma") and not w._is_quant_firm("Google")


# ---------------- target-cycle gate (2026-12-06: Fall 2027 through Fall 2028) ----------------
def _cyc(title, content="", terms=""):
    return w._target_cycle({"title": title, "content": content.lower(), "terms": terms}, FILTERS)[0]


def test_cycle_drw_trap_grad_window_beats_summer_2028_label():
    # Simplify tags DRW's QR intern "Summer 2028", but the JD wants Dec 2027 - Aug 2028 grads
    drw = "<li>Bachelor's degree, graduating between December 2027 and August 2028</li>"
    assert _cyc("Quantitative Research Intern", drw, terms="summer 2028") is None
    assert _cyc("Quantitative Research Intern, Summer 2028", drw) is None
    assert _cyc("Quant Intern", "graduate by August 2028. GPA of 3.5") is None
    # "graduating in 2028" may mean Dec 2028: unsure -> kept (held as undated), logged
    assert _cyc("Trader Intern", "students graduating in 2028. Experience in a programming language") == "undated"


def test_cycle_offcycle_survives_a_short_grad_window():
    drw = "graduating between december 2027 and august 2028"
    # tracker labels alone don't rescue it (2026-12-09: DRW QR tagged Winter / Spring / Summer 2028)
    assert _cyc("Quantitative Research Intern", drw, terms="winter 2028 spring 2028 summer 2028") is None
    assert _cyc("Quantitative Research Intern", drw, terms="fall 2027, summer 2028") is None
    # the JD's own off-cycle term phrase still does
    assert _cyc("Quantitative Research Intern", "our winter 2028 off-cycle program. " + drw) == "dated"
    assert _cyc("Off-Cycle Quant Research Intern", drw) == "offcycle"
    assert _cyc("Quant Trader Intern, Fall 2027", drw) == "dated"


def test_cycle_every_term_fall_2027_through_fall_2028():
    for t in ["Software Engineering Intern, Summer 2028", "Software Engineer Intern - Fall 2027",
              "Quant Trading Intern (Fall 2028)", "SWE Co-op Winter 2028", "Summer 2027 & 2028 Quant Intern",
              "2028 Investment Associate Intern", "Off-Cycle Intern 2027"]:
        assert _cyc(t) == "dated", t
    for t in ["Software Engineer Intern - Summer 2027", "Spring 2027 SWE Co-op", "Quant Intern 2027", "Fall 2026 Intern"]:
        assert _cyc(t) is None, t


def test_cycle_spring_2028_coop_and_offcycle_titles_survive_every_filter():
    for t in ["Software Engineering Co-op (Spring 2028)", "Software Engineer Intern - Fall 2027",
              "Quantitative Trader Intern (6-month off-cycle)", "Software Engineering Intern, Summer 2028"]:
        job = {"title": t, "location": "New York, NY", "content": ""}
        assert w.is_relevant(job, FILTERS), t
        assert _cyc(t) in ("dated", "offcycle"), t


def test_cycle_summer_2027_title_with_2028_return_offer_mention():
    assert _cyc("Software Engineer Intern - Summer 2027", "Strong interns get return offers for Summer 2028.") is None
    assert _cyc("Software Engineer Intern", "This Summer 2027 internship can lead to a Summer 2028 return.") is None


def test_cycle_optiver_style_grad_winter_2028_to_spring_2029():
    assert _cyc("Software Engineer Intern", "For students graduating Winter 2028 - Spring 2029.") == "dated"
    assert _cyc("Quantitative Trader Intern", "graduation date between Dec 2028 and June 2029") == "dated"
    assert _cyc("SWE Intern", "class of 2029") == "dated"


def test_cycle_undated_is_kept_but_held_until_june():
    assert _cyc("Software Engineer Intern") == "undated"           # gotcha #1: never require a year
    assert _cyc("SWE Intern", "graduating in 2027 or later") == "undated"  # open-ended window says nothing
    assert _cyc("Fall Co-op, Software") == "offcycle"
    assert w._cycle_alertable("undated", FILTERS, dt.date(2027, 5, 31)) is False
    assert w._cycle_alertable("undated", FILTERS, dt.date(2027, 6, 1)) is True
    assert w._cycle_alertable("dated", FILTERS, dt.date(2026, 12, 6)) is True
    assert w._cycle_alertable("offcycle", FILTERS, dt.date(2026, 12, 6)) is True


def test_cycle_tracker_terms():
    assert _cyc("SWE Intern", terms="winter 2028 spring 2028 summer 2028") == "dated"   # Palantir on Simplify
    assert _cyc("SWE Intern", terms="fall 2027") == "dated"
    assert _cyc("SWE Intern", terms="summer 2027") is None
    assert _cyc("SWE Intern", terms="2027") is None                                       # repo cycle_year
    assert _cyc("SWE Intern", terms="n/a") == "undated"


def test_cycle_gate_logs_its_drops():
    before = w.DROP_COUNTS.get("not-target-cycle:grad-window", 0)
    assert not w._is_target_cycle({"title": "QR Intern", "content": "graduating between december 2027 and august 2028"}, FILTERS)
    assert w.DROP_COUNTS["not-target-cycle:grad-window"] == before + 1


def test_short_alert_title():
    assert w._short_alert_title("Citadel", "Software Engineering Intern", "Fall 2028") == "OPEN: Citadel SWE Intern Fall 2028"
    assert w._short_alert_title("Jane Street", "Quantitative Trader Internship - Summer 2028", "Summer 2028") == \
        "OPEN: Jane Street Quant Trader Intern - Summer 2028"


def test_role_key_dedups_tracker_and_board_urls():
    a = {"url": "https://jobs.lever.co/palantir/e0010393-c300-446f-bf67-fa2ef067f16f/apply?source=Simplify"}
    b = {"url": "https://jobs.lever.co/palantir/e0010393-c300-446f-bf67-fa2ef067f16f"}
    assert w._role_key(a) == w._role_key(b)
    assert w._role_key({"url": "https://job-boards.greenhouse.io/drweng/jobs/1"}) == w._role_key({"url": "https://boards.greenhouse.io/drweng/jobs/1"})


# ---------------- program-posting detector ----------------
def test_program_posting_detector():
    assert w._is_program_posting("LINK 2027: Software Development Intensive Program")
    assert w._is_program_posting("FutureFocus: Quants 2027")
    assert w._is_program_posting("Something", "Employment Type: Intern | Early Engagement")
    assert w._is_program_posting("Explore HRT")   # gh 8447676, live 12/11, missed until 12/13
    assert w._is_program_posting("Jane Street Preview 2027")
    assert w._is_program_posting("Akuna Sneak Peek: Trading")
    for junk in ["Summer Intern 2027 - Software Developer", "Junior Software Developer (C++)", "Programs Lead, ISV",
                 "Software Engineer, Insights", "Program Coordinator, Investment", "Chief Engineers, Advanced Aircraft Programs",
                 "Dean of Students, Academy of Math and Programming (AMP)", "Career Kickstarter: Women in Tech 2027",
                 "Talent Acquisition Programs and Data Partner"]:   # Cohere staff job, pushed as a program 2026-12-21
        assert not w._is_program_posting(junk), junk


# ---------------- pagewatch keying ----------------
def test_pw_key_roundtrip_with_hash_fragment_urls():
    u = "https://x.com/jobs?req=1#job"
    assert w._pw_url(w._pw_key(u, "abc")) == u
    assert w._pw_key(u, "abc").startswith(w.PW_PREFIX)


# ---------------- whereabouts calendar ----------------
def test_region_classifier():
    cases = {"Madrid, Spain": "europe", "St. Gallen, Switzerland": "europe", "Turku, Varsinais-Suomi": "europe",
             "Secaucus NJ": "us", "Miami, FL": "us", "Heafey Hall": "us", "Toronto": "us",
             "New delhi, New delhi": "other", "Online": "online", "": "online"}
    for loc, exp in cases.items():
        assert w._loc_region(loc) == exp, loc
    assert w._loc_region("anything", mlh_region="EMEA") == "europe"
    assert w._loc_region("anything", mlh_region="APAC") == "other"


def test_alex_calendar():
    f = {"whereabouts": [{"from": "2027-01-20", "to": "2027-05-20", "region": "europe", "label": "Madrid"},
                         {"from": "2027-06-07", "to": "2027-08-14", "region": "us", "label": "NYC"}], "default_region": "us"}
    assert w._alex_region(f, dt.date(2027, 3, 1))[0] == "europe"
    assert w._alex_region(f, dt.date(2027, 7, 1))[0] == "us"
    assert w._alex_region(f, dt.date(2026, 11, 1))[0] == "us"
    assert w._event_visible(f, "europe", "2027-02-12")[0] is True
    assert w._event_visible(f, "us", "2027-03-12")[0] is False
    assert w._event_visible(f, "europe", "2026-11-06")[0] is False
    assert w._event_visible(f, "online", "2027-03-12")[0] is True
    assert w._event_visible(f, "other", "2027-03-12")[0] is False
    assert w._event_visible(f, "us", "garbage")[0] is True  # unknown date -> assume now (US)


# ---------------- devpost helpers ----------------
def test_devpost_prize_and_date():
    h = {"prize_amount": "$<span data-currency-value>12,500</span>", "submission_period_dates": "Jan 25 - Feb 11, 2027"}
    assert w._dp_prize(h) == ("$", 12500)
    assert w._dp_start_iso({"dates": h["submission_period_dates"]}) == "2027-01-25"
    assert w._dp_prize({"prize_amount": "₹ <span data-currency-value>55,000</span>"})[0] == "₹"


# ---------------- dedup ----------------
def test_norm_name_dedups_editions():
    assert w._norm_name("HackRPI 2026: In the Clouds") == w._norm_name("HackRPI")
    assert w._norm_name("Sheridan Datathon 2026") == w._norm_name("Sheridan Datathon")
    assert w._norm_name("HackMIT") != w._norm_name("HackGT")


# ---------------- rss parsing on a fixture (requests stubbed) ----------------
def test_fetch_rss_parses_rss_and_atom(monkeypatch):
    rss = b"""<?xml version="1.0"?><rss><channel><item><title>Big Hackathon with prizes</title>
      <link>https://ex.com/a</link><description>&lt;b&gt;students&lt;/b&gt; welcome</description></item>
      <item><title>Unrelated news</title><link>https://ex.com/b</link><description>x</description></item></channel></rss>"""
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Datathon travel grant</title>
      <link href="https://ex.com/c"/><summary>cash prize</summary></entry></feed>"""
    class R:
        def __init__(self, c): self.content = c; self.text = c.decode()
        def raise_for_status(self): pass
    for payload, expect_url in ((rss, "https://ex.com/a"), (atom, "https://ex.com/c")):
        monkeypatch.setattr(w.requests, "get", lambda *a, **k: R(payload))
        out = w.fetch_rss({"name": "RSS: t", "url": "https://ex.com/feed", "watch_keywords": ["hackathon", "datathon"]})
        assert [o["url"] for o in out] == [expect_url]
        assert out[0]["rss"] and out[0]["bypass_filters"]


# ---------------- digest source routing ----------------
def test_digest_source_routing():
    assert w._is_digest_source({"name": "Hackathon: X", "ats": "pagewatch"})
    assert w._is_digest_source({"name": "Quant SPA: Y", "ats": "pagewatch", "digest": True})
    assert not w._is_digest_source({"name": "Quant SPA: Y", "ats": "pagewatch"})
    assert not w._is_digest_source({"name": "Hackathon: X", "ats": "pagewatch", "digest": False})


# ---------------- luma parsing tolerates nulls (CI caught a None host name 2026-12-05) ----------------
def test_fetch_luma_tolerates_null_fields(monkeypatch):
    import json as _j
    data = {"props": {"pageProps": {"initialData": {"data": {"events": [
        {"api_id": "x1", "hosts": [{"name": None}, None, {"name": "AI Tinkerers"}],
         "event": {"api_id": "evt-1", "name": None, "url": "abc", "start_at": "2026-12-10T23:00:00.000Z",
                   "location_type": "offline", "geo_address_info": None}}]}}}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + _j.dumps(data) + "</script>"
    class R:
        text = html
        def raise_for_status(self): pass
    monkeypatch.setattr(w.requests, "get", lambda *a, **k: R())
    out = w.fetch_luma({"name": "Luma: Atlanta", "url": "https://lu.ma/atlanta", "region": "us", "city": "Atlanta"})
    assert len(out) == 1 and out[0]["url"] == "https://lu.ma/abc"
    assert isinstance(out[0]["company"], str) and isinstance(out[0]["title"], str)


# ---------------- role pushes: silent baseline, then one push per role ----------------
def test_role_alerts_baseline_then_per_role(monkeypatch):
    sent = []
    monkeypatch.setattr(w, "notify", lambda title, body, url=None, **k: sent.append((title, url, k)))
    for name in ("sweep_firm_programs", "_load_opps", "digest_mlh", "digest_hackathons"):
        monkeypatch.setattr(w, name, lambda *a, **k: [])
    monkeypatch.setattr(w, "digest_local_events", lambda *a, **k: [])
    monkeypatch.setattr(w, "check_tracker_repos", lambda *a, **k: [])
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    filters = dict(FILTERS, target_cycle=dict(FILTERS["target_cycle"], undated_alert_from="2099-01-01"))
    old = {"title": "Software Engineer Intern", "company": "Jane Street", "url": "https://x/1", "_cycle": "undated", "content": "x"}
    state = {}
    w.run_alerts(cfg, filters, state, roles=[old])
    assert sent == [] and "alertbase::role::sweep" in state            # first run: silent baseline
    new = {"title": "Software Engineering Intern, Summer 2028", "company": "Citadel", "location": "NYC",
           "url": "https://y/2", "_cycle": "dated", "_cycle_why": "title-year", "content": "x"}
    held = {"title": "SWE Intern", "company": "Google", "url": "https://y/3", "_cycle": "undated", "content": "x"}
    other = {"title": "SWE Intern, Summer 2028", "company": "Acme Corp", "url": "https://y/4", "_cycle": "dated", "content": "x"}
    w.run_alerts(cfg, filters, state, roles=[old, new, held, other])
    assert len(sent) == 1 and sent[0][1] == "https://y/2" and sent[0][0].startswith("OPEN: Citadel SWE Intern")
    assert sent[0][2]["priority"] == "urgent" and "rotating_light" in sent[0][2]["tags"]   # ntfy priority 5
    w.run_alerts(cfg, filters, state, roles=[old, new, held, other])
    assert len(sent) == 1                                                 # once per role


# ---------------- SIG careers API (2026-12-07) ----------------
SIG_FIXTURE = {
    "slug": "11203", "req_id": "11203",
    "title": "Discovery Programme: Quantitative Trading & Quantitative Strategy Development (On-site - Dublin or London)",
    "description": "Overview A two-day program.", "qualifications": "First or second year students.",
    "full_location": "Dublin, Ireland", "city": "Dublin", "country": "Ireland",
    "categories": [{"name": "Student Discovery Program"}], "tags1": ["Discovery Program"],
    "tags2": ["Student Discovery Program"], "tags3": ["Discovery Program 2027"],
}


def test_sig_job_normalizer():
    j = w._sig_job(SIG_FIXTURE)
    assert j["id"] == "11203" and j["company"] == "SIG"
    assert j["url"] == "https://careers.sig.com/jobs/11203?lang=en-us"
    assert j["location"] == "Dublin, Ireland" and j["program"] is True
    assert "two-day program" in j["content"] and "Student Discovery Program" in j["metadata"]
    # the title alone would be killed by the staff-role filter ("strategy"); the category label rescues it
    assert not w._is_program_posting(j["title"], j["metadata"])
    assert w._is_program_posting(j["title"], j["metadata"], labelled=j["program"])
    us = w._sig_job({"slug": "10820", "title": "Quantitative Research Internship", "full_location": "New York, New York",
                     "country": "United States", "tags3": ["June 2028 Start"], "tags2": ["Interns"]})
    assert us["location"] == "New York, New York, United States" and w._is_us_location(us["location"])
    assert us["terms"] == "summer 2028" and us["program"] is False
    assert _cyc(us["title"], terms=us["terms"]) == "dated"               # start tag drives the cycle gate
    assert w._sig_job({"slug": "1", "title": "x", "tags3": ["December 2027 Start"]})["terms"] == "winter 2028"
    assert w._sig_job({"slug": "2", "title": "x", "tags3": ["Flexible Start"]})["terms"] == ""
    assert w._sig_job({"title": "no id"}) is None and w._sig_job(None) is None


def test_fetch_sig_pages_and_dedups(monkeypatch):
    pages = {1: [{"data": dict(SIG_FIXTURE, slug=str(i))} for i in range(100)],
             2: [{"data": dict(SIG_FIXTURE, slug=str(i))} for i in range(95, 150)]}
    calls = []

    class R:
        def __init__(self, p): self.p = p
        def raise_for_status(self): pass
        def json(self): return {"jobs": pages.get(self.p, []), "totalCount": 150}
    monkeypatch.setattr(w.requests, "get", lambda url, params=None, **k: calls.append(params) or R(params["page"]))
    out = w.fetch_sig({"name": "Quant: SIG", "ats": "sig", "url": w.SIG_API})
    assert len(out) == 150 and len(calls) == 2                          # stops at totalCount, dedups by slug
    monkeypatch.setattr(w.requests, "get", lambda *a, **k: R(99))
    try:
        w.fetch_sig({"name": "Quant: SIG", "ats": "sig"})
        raise AssertionError("empty API must raise, not silently return []")
    except RuntimeError:
        pass


def test_program_board_postings_skip_the_staff_title_filter():
    for t in ["LDN BRIDGE 2027 - Sales", "NY FTTP 2027", "HKG WiSE January 2027", "Discovery Program: Operations (On-site)"]:
        assert w._is_program_posting(t, labelled=True), t
    for t in ["PhD Discovery Summit (On-site)", "Talent Community", "Technology Recruiter - Campus"]:
        assert not w._is_program_posting(t, labelled=True), t


# ---------------- per-board alert baseline: a newly added board never floods ----------------
def _stub_alert_feeds(monkeypatch, progs):
    sent = []
    monkeypatch.setattr(w, "notify", lambda title, body, url=None, **k: sent.append((title, url)))
    monkeypatch.setattr(w, "sweep_firm_programs", lambda *a, **k: [dict(p) for p in progs])
    for name in ("_load_opps", "digest_mlh", "digest_hackathons", "digest_local_events", "check_tracker_repos"):
        monkeypatch.setattr(w, name, lambda *a, **k: [])
    return sent


def test_program_alerts_new_board_is_a_silent_baseline(monkeypatch):
    old_board, new_board, empty_board = "greenhouse:fiveringsllc", "greenhouse:jshiddenevents", "greenhouse:fiveringsevents"
    monkeypatch.setattr(w, "_BOARD_OK", {old_board, new_board, empty_board})
    link = {"company": "Five Rings", "title": "LINK 2027", "url": "https://gh/fr/1", "_board": old_board}
    js = [{"company": "Jane Street", "title": f"LDN INSIGHT 2027 - {i}", "url": f"https://gh/js/{i}",
           "_board": new_board, "apply_url": "https://janestreet.com/programs"} for i in range(13)]
    state = {"alert::prog::https://gh/fr/1": {"title": "LINK 2027"}}       # boards polled before this existed
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    sent = _stub_alert_feeds(monkeypatch, [link] + js)
    w.run_alerts(cfg, FILTERS, state)
    assert sent == []                                                     # 13 live postings: no buzz
    assert all(f"alert::prog::https://gh/js/{i}" in state for i in range(13))
    assert new_board in state["alertbase::boards::prog"]["ids"] and empty_board in state["alertbase::boards::prog"]["ids"]
    qt = {"company": "Five Rings", "title": "QT Connect 2028", "url": "https://gh/fr/2", "_board": old_board}
    js_new = dict(js[0], title="NY INSIGHT 2028", url="https://gh/js/99", location="New York")
    first_on_empty = {"company": "Five Rings", "title": "LINK 2028", "url": "https://gh/fre/1", "_board": empty_board}
    hk = dict(js[0], title="HKG FTTP 2028", url="https://gh/js/98", location="Hong Kong")
    ldn = dict(js[0], title="LDN INSIGHT 2028", url="https://gh/js/97", location="London")
    sent = _stub_alert_feeds(monkeypatch, [link, qt, first_on_empty, js_new, hk, ldn] + js)
    w.run_alerts(cfg, FILTERS, state)
    assert sorted(u for _, u in sent) == ["https://gh/fr/2", "https://gh/fre/1"] + ["https://janestreet.com/programs"] * 3
    assert all(t.startswith("PROGRAM OPEN:") for t, _ in sent)
    # 2026-12-09: programs abroad push too (Hong Kong, London), never held; ranked
    # last, so they are pushed first (the phone shows the last push on top)
    assert "held" not in state["alert::prog::https://gh/js/98"]
    assert {t for t, _ in sent[:2]} == {"PROGRAM OPEN: Jane Street HKG FTTP 2028", "PROGRAM OPEN: Jane Street LDN INSIGHT 2028"}


def test_role_alerts_new_board_is_a_silent_baseline(monkeypatch):
    sig, simplify = "sig:https://careers.sig.com/api/jobs", "github_json:simplify"
    monkeypatch.setattr(w, "_BOARD_OK", set())
    monkeypatch.setattr(w, "_SWEEP_OK", {sig, simplify})
    sent = _stub_alert_feeds(monkeypatch, [])
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}

    def role(n, board, company="SIG"):
        return {"title": f"Quantitative Research Intern {n}, Summer 2028", "company": company, "location": "NYC",
                "url": f"https://careers.sig.com/jobs/{n}?lang=en-us", "_cycle": "dated", "_cycle_why": "title",
                "content": "x", "_board": board}
    state = {"alertbase::role::sweep": {"at": "2026-12-06"}, "alertbase::boards::role": {"ids": [simplify]},
             "alert::role::careers.sig.com/jobs/2": {"title": "recorded earlier via a tracker"}}
    # SIG's first poll: its open 2028 roles stay silent (one already being in state
    # does not make SIG "known"), except one Simplify also reports (vouched, even
    # though SIG's copy wins the dedup)
    w.run_alerts(cfg, FILTERS, state, roles=[role(1, sig), role(2, sig), role(3, sig), role(3, simplify), role(5, sig)])
    assert [u for _, u in sent] == ["https://careers.sig.com/jobs/3?lang=en-us"]
    assert sig in state["alertbase::boards::role"]["ids"]
    w.run_alerts(cfg, FILTERS, state, roles=[role(1, sig), role(2, sig), role(3, sig), role(4, sig)])
    assert [u for _, u in sent][-1] == "https://careers.sig.com/jobs/4?lang=en-us" and len(sent) == 2


def test_fresh_boards_pure():
    items = [{"_board": "a", "k": "x1"}, {"_board": "b", "k": "x2"}, {"_board": "c", "k": "x3"}, {"k": "x4"},
             {"_board": "c", "_boards": ["d"], "k": "x5"}]
    key = lambda i: f"k::{i['k']}"  # noqa: E731
    # migration run (no registry yet): a board with an item already in state is a pre-existing board
    assert w._fresh_boards(items, {"k::x2": 1}, "prog", key) == {"a", "c", "d"}
    # after that only the registry counts: one item recorded earlier (via a tracker) proves nothing
    assert w._fresh_boards(items, {"alertbase::boards::prog": {"ids": ["a"]}, "k::x2": 1}, "prog", key) == {"b", "c", "d"}


# ---------------- monthly Greenhouse board probe + pagewatch count mode ----------------
def test_probe_candidates():
    cfg = {"firms": [{"name": "Quant: Five Rings", "ats": "greenhouse", "token": "fiveringsllc"},
                     {"name": "Quant: HRT (talent community)", "ats": "greenhouse", "token": "hrttalentcommunity"},
                     {"name": "Quant: Jane Street (events board)", "ats": "greenhouse", "token": "janestreetevents"},
                     {"name": "Optiver (US)", "ats": "greenhouse", "token": "optiverus"},
                     {"name": "Akuna Capital", "ats": "greenhouse", "token": "akunacapital"},
                     {"name": "Big Tech: Stripe", "ats": "greenhouse", "token": "stripe"}]}
    c = set(w._probe_candidates(cfg))
    assert {"fiveringsevents", "hrtcampus", "optiveruscampusevents", "akunacapitalevents", "janestreethiddenevents"} <= c
    assert "janestreetevents" not in c and "hrttalentcommunity" not in c   # already configured
    assert not any(x.startswith("stripe") for x in c)                      # quant firms only


def test_pagewatch_count_mode_sees_new_entries(monkeypatch):
    def page(html):
        class R:
            text = html
            def raise_for_status(self): pass
        monkeypatch.setattr(w.requests, "get", lambda *a, **k: R())
    f = {"name": "Program: list", "url": "https://x/list", "watch_keywords": ["2027", "applications open"], "watch_counts": True}
    page("<p>Updated Nov 8</p><li>A 2027 Applications open</li>")
    a = w.fetch_pagewatch(f)[0]["id"]
    page("<p>Updated Nov 20</p><li>A 2027 Applications open</li>")
    assert w.fetch_pagewatch(f)[0]["id"] == a                              # date-only edit: no alert
    page("<p>Updated Nov 20</p><li>A 2027 Applications open</li><li>B 2027 Applications open</li>")
    assert w.fetch_pagewatch(f)[0]["id"] != a                              # new entry: alert
    presence = dict(f, watch_counts=False)                                 # default mode is unchanged:
    b = w.fetch_pagewatch(presence)[0]["id"]                               # same keyword set, same hash
    page("<li>A 2027 Applications open</li>")
    assert w.fetch_pagewatch(presence)[0]["id"] == b


def test_pagewatch_retries_as_html_on_404_406(monkeypatch):
    # Audit 2026-12-10: YC events / Startup School / GJ Open answered the JSON
    # Accept header with 404/406 and failed every run.
    calls = []

    def get(url, headers=None, **k):
        calls.append(headers["Accept"])
        class R:
            status_code = 406 if headers["Accept"] == "application/json" else 200
            text = "<p>Applications open 2027</p>"
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise w.requests.HTTPError(str(self.status_code))
        return R()
    monkeypatch.setattr(w.requests, "get", get)
    f = {"name": "Program: x", "url": "https://x/p", "watch_keywords": ["2027"]}
    assert w.fetch_pagewatch(f)[0]["id"]
    assert calls[0] == "application/json" and calls[1].startswith("text/html")


def test_workday_sends_applied_facets(monkeypatch):
    # NVIDIA (audit 2026-12-10): the worker-type facet returns interns newest
    # first; a search_text "intern" sorted 1117 hits by relevance.
    sent = []

    class R:
        def raise_for_status(self): pass
        def json(self): return {"total": 1, "jobPostings": [{"title": "SWE Intern", "externalPath": "/job/x"}]}
    monkeypatch.setattr(w.requests, "post", lambda url, json=None, **k: sent.append(json) or R())
    f = {"host": "n.wd5.myworkdayjobs.com", "tenant": "n", "site": "S",
         "applied_facets": {"workerSubType": ["abc"]}}
    assert len(w.fetch_workday(f)) == 1
    assert sent[0]["appliedFacets"] == {"workerSubType": ["abc"]} and sent[0]["searchText"] == ""
    w.fetch_workday({"host": "n.wd5.myworkdayjobs.com", "tenant": "n", "site": "S"})
    assert sent[1]["appliedFacets"] == {}


def _fake_429s(monkeypatch, codes, headers=None):
    """requests.post answering `codes` in turn (the last one forever); returns
    the sleeps. time.time() moves only when the code sleeps."""
    clock, sleeps, left = [0.0], [], list(codes)

    class R:
        def __init__(self, code): self.status_code, self.headers = code, headers or {}
        def raise_for_status(self):
            if self.status_code >= 400:
                raise w.requests.HTTPError(str(self.status_code))
        def json(self): return {"total": 1, "jobPostings": [{"title": "SWE Intern", "externalPath": "/job/x"}]}

    def sleep(s):
        sleeps.append(s)
        clock[0] += s
    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    monkeypatch.setattr(w.time, "sleep", sleep)
    monkeypatch.setattr(w.requests, "post", lambda *a, **k: R(left.pop(0) if len(left) > 1 else left[0]))
    return sleeps


_WD = {"host": "n.wd5.myworkdayjobs.com", "tenant": "n", "site": "S"}


def test_workday_429_is_retried(monkeypatch):
    # NVIDIA loaded in 1 of 400 saves: one refusal threw the board away
    sleeps = _fake_429s(monkeypatch, [429, 429, 200])
    assert len(w.fetch_workday(_WD)) == 1 and sleeps == [3, 8]


def test_workday_429_retry_is_bounded_and_still_fails_loudly(monkeypatch):
    sleeps = _fake_429s(monkeypatch, [429])
    with pytest.raises(w.requests.HTTPError):
        w.fetch_workday(_WD)
    assert sum(sleeps) <= w.RETRY_DEADLINE and len(sleeps) == 3
    sleeps = _fake_429s(monkeypatch, [429], {"Retry-After": "600"})   # too long to wait: give up now
    with pytest.raises(w.requests.HTTPError):
        w.fetch_workday(_WD)
    assert sleeps == []


def test_workday_other_errors_are_not_retried(monkeypatch):
    sleeps = _fake_429s(monkeypatch, [404])
    with pytest.raises(w.requests.HTTPError):
        w.fetch_workday(_WD)
    assert sleeps == []


def test_role_baseline_marks_only_boards_this_path_processed(monkeypatch):
    b = "greenhouse:hrtcampus"
    monkeypatch.setattr(w, "_BOARD_OK", {b})          # polled OK by the programs sweep only
    monkeypatch.setattr(w, "_SWEEP_OK", set())        # the sweep loop never reached it (run budget)
    sent = _stub_alert_feeds(monkeypatch, [])
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    state = {"alertbase::role::sweep": {"at": "2026-12-06"}, "alertbase::boards::role": {"ids": []}}
    w.run_alerts(cfg, FILTERS, state, roles=[])
    assert b not in state["alertbase::boards::role"]["ids"]
    monkeypatch.setattr(w, "_SWEEP_OK", {b})
    roles = [{"title": f"SWE Intern {i}, Summer 2028", "company": "Hudson River Trading", "location": "NYC",
              "url": f"https://gh/hrtcampus/{i}", "_cycle": "dated", "content": "x", "_board": b} for i in range(5)]
    w.run_alerts(cfg, FILTERS, state, roles=roles)
    assert sent == [] and b in state["alertbase::boards::role"]["ids"]     # its first real poll: silent


# ---------------- OPEN_ROLES.md (2026-12-07: it showed 24 junk entries) ----------------
# The file Alex's phone push opens listed pagewatch "Page changed - check Quant
# SPA: AQR..." notices as roles under "## Quant SPA: ..." headings, plus
# Summer-2027 "2027" interns (Amazon AWS Database, Databricks) from before the
# target-cycle gate. Only the hourly sweep wrote it, and GitHub barely fires it.
def _junk_run():
    page = {"id": "abc", "title": "Page changed - check Quant SPA: AQR Capital Management (may mean applications opened)",
            "url": "https://careers.aqr.com/jobs/department/university-jobs", "pagewatch": True, "bypass_filters": True,
            "company": "Quant SPA: AQR Capital Management"}
    amazon_2027 = {"title": "Software Development Engineer Intern, AWS Database - 2027 (US)", "location": "Seattle, WA",
                   "url": "https://www.amazon.jobs/en/jobs/10565667", "company": "Amazon (AWS / Robotics / all)"}
    databricks_2027 = {"title": "Software Engineering Intern (2027)", "location": "San Francisco, California",
                       "url": "https://databricks.com/x?gh_jid=1", "company": "Databricks"}
    js = {"title": "Software Engineer Intern - Summer 2028", "location": "New York", "company": "janestreet",
          "url": "https://job-boards.greenhouse.io/janestreet/jobs/1"}
    js_board_dup = {"title": "Software Engineer Intern - Summer 2028", "location": "New York", "company": "Quant: Jane Street",
                    "url": "https://job-boards.greenhouse.io/janestreet/jobs/1"}
    citadel_undated = {"title": "Software Engineer Intern", "location": "Chicago", "company": "Citadel",
                       "url": "https://www.citadel.com/careers/details/software-engineer-intern-us/"}
    not_top = {"title": "Software Engineer Intern - Summer 2028", "company": "Acme Robotics", "url": "https://acme.example/1"}
    sig_sauer = {"title": "Software Engineering Intern 2028", "company": "SIG SAUER", "url": "https://sigsauer.example/1"}
    return [page, amazon_2027, databricks_2027, js, js_board_dup, citadel_undated, not_top, sig_sauer]


def test_open_roles_lists_only_gated_top_firm_roles():
    kept = w.open_roles_roles(_junk_run(), FILTERS)
    titles = {(j["_display"], j["title"]) for j in kept}
    assert titles == {("Jane Street", "Software Engineer Intern - Summer 2028"), ("Citadel", "Software Engineer Intern")}
    assert len(kept) == 2   # the board + tracker copies of the Jane Street role collapse to one
    assert w.DROP_COUNTS.get("not-target-cycle:title-year", 0) >= 2   # the 2027 interns are counted, not silent
    assert w.DROP_COUNTS.get("open-roles:not-top-firm", 0) >= 2


def test_open_roles_layout_has_no_junk(tmp_path):
    pages = [{"name": "AQR", "url": "https://careers.aqr.com/jobs/department/university-jobs", "changed": "2026-12-06"}]
    progs = [{"company": "Quant: Jane Street (hidden events board)", "title": "JSIP 2027", "location": "New York",
              "url": "https://job-boards.greenhouse.io/jshiddenevents/jobs/9"}]
    out = tmp_path / "OPEN_ROLES.md"
    assert w.write_open_roles(_junk_run(), FILTERS, progs, pages, path=str(out))
    md = out.read_text()
    for junk in ("Page changed - check", "Quant SPA:", "Quant:", "Page:", "AWS Database", "Databricks",
                 "(AWS / Robotics / all)", "Acme", "SIG SAUER", "—"):
        assert junk not in md, junk
    assert "| Jane Street | [Software Engineer Intern - Summer 2028](https://job-boards.greenhouse.io/janestreet/jobs/1) | Summer 2028 |" in md
    assert md.count("janestreet/jobs/1)") == 1                                  # board + tracker copies: one row
    assert "## Programs and events on firm job boards (1)" in md and "| Jane Street | [JSIP 2027](" in md
    assert md.index("## Roles with a target term") < md.index("## Programs and events") < md.index("## No year posted")
    assert md.rstrip().splitlines()[-1].startswith("- [AQR](")   # changed pages last, as a plain list
    # same content again: not rewritten (the fast poll would commit every run otherwise)
    assert not w.write_open_roles(_junk_run(), FILTERS, progs, pages, path=str(out))


def test_page_change_stamps_only_real_changes():
    today = dt.date(2026, 12, 7)
    old = w._pw_key("https://www.bridgewater.com/working-at-bridgewater", "aaaa")
    new = w._pw_key("https://www.bridgewater.com/working-at-bridgewater", "bbbb")
    first = w._pw_key("https://peak6.com/careers/", "cccc")
    job = lambda u: {"title": "Page changed", "url": u, "pagewatch": True}   # noqa: E731
    current = {new: {"src": "Quant SPA: Bridgewater", "job": job("https://www.bridgewater.com/working-at-bridgewater")},
               first: {"src": "Quant SPA: Peak6", "job": job("https://peak6.com/careers/")}}
    seen = {old: {"title": "x", "url": "u"}}
    new_seen = dict(seen, **{k: {"title": "t", "url": v["job"]["url"]} for k, v in current.items()})
    assert w._mark_page_changes(current, seen, new_seen, today.isoformat()) == 1   # a first fingerprint is a baseline
    recent = w._recent_page_changes(new_seen, today)
    assert [p["name"] for p in recent] == ["Bridgewater"]
    assert w._recent_page_changes(new_seen, today + dt.timedelta(days=8)) == []


def test_canonical_company_and_false_positives():
    cases = {"Quant SPA: AQR Capital Management": "AQR", "janestreet": "Jane Street", "wehrtyou": "Hudson River Trading",
             "Amazon (AWS / Robotics / all)": "Amazon", "Big Tech: Google (careers search, US interns)": "Google",
             "Susquehanna International Group (SIG)": "SIG", "mavensecuritiesholdingltd": "Maven Securities",
             "Firm SPA: Bloomberg": "Bloomberg", "Page: Microsoft Careers": "Microsoft"}
    for raw, want in cases.items():
        assert w._canonical_company(raw) == want, raw
    for c in ["SIG SAUER", "Apple Bank", "applebank", "Cohere Health", "Coherent", "Sierra Space", "Sierra Nevada Corporation",
              "Upscale AI", "upscale-ai", "artefactlinkedin", "Windstar Cruises", "Uber Freight"]:
        assert not w._is_top_firm(c), c
    for c in ["Sierra", "Cohere", "Apple", "Uber", "Vatic Labs", "Da Vinci Derivatives (Amsterdam quant)"]:
        assert w._is_top_firm(c), c
    # an alias list with no short names must not match everything
    assert not w._firm_matcher(["jane street"])("Acme")


# ---------------- non-ATS careers sites added 2026-12-07 (fixtures, no network) ----------------
class _Resp:
    def __init__(self, text="", data=None):
        self.text, self._d = text, data
    def raise_for_status(self): pass
    def json(self): return self._d


def test_fetch_deshaw_reads_embedded_json_and_skips_internal(monkeypatch):
    page = ('"regularJobs":[{"data":{"id":5731,"displayName":"Proprietary Trading Intern (New York) \\u2013 Summer 2027",'
            '"jobUrl":"Proprietary-Trading-Intern-New-York-Summer-2027-5731","activeOnJobsListing":true,"x":1}}],'
            '"internalJobs":[{"data":{"id":6167,"displayName":"Proprietary Trading Intern (New York) \\u2013 Summer 2028",'
            '"jobUrl":"Proprietary-Trading-Intern-New-York-Summer-2028-6167","activeOnJobsListing":false}}]')
    monkeypatch.setattr(w.requests, "get", lambda *a, **k: _Resp(page))
    out = w.fetch_deshaw({"url": "https://www.deshaw.com/careers"})
    assert [(j["title"], j["location"]) for j in out] == [("Proprietary Trading Intern (New York) – Summer 2027", "New York")]
    assert out[0]["url"] == "https://www.deshaw.com/careers/proprietary-trading-intern-new-york-summer-2027-5731"


def test_fetch_eightfold_pages_v2_and_pcsx(monkeypatch):
    calls = []

    def get(url, params=None, **k):
        calls.append((url, dict(params)))
        if "pcsx" in url:
            pos = [{"id": 1, "name": "Research Intern", "locations": ["United States, Washington, Redmond"], "positionUrl": "/careers/job/1"}]
            return _Resp(data={"data": {"positions": pos if params["start"] == 0 else [], "count": 1}})
        pos = [{"id": params["start"] + i, "name": f"2028 Quant Intern {i}", "location": "New York",
                "canonicalPositionUrl": f"https://mlp.eightfold.ai/careers/job/{params['start'] + i}"} for i in range(10)]
        return _Resp(data={"positions": pos if params["start"] < 20 else [], "count": 20})
    monkeypatch.setattr(w.requests, "get", get)
    v2 = w.fetch_eightfold({"host": "mlp.eightfold.ai", "domain": "mlp.com", "microsite": "campus-site"})
    assert len(v2) == 20 and calls[0][1]["microsite"] == "campus-site" and len(calls) == 2
    ms = w.fetch_eightfold({"api": "pcsx", "host": "apply.careers.microsoft.com", "domain": "microsoft.com", "query": "intern"})
    assert ms[0]["url"] == "https://apply.careers.microsoft.com/careers/job/1" and "Redmond" in ms[0]["location"]


def test_fetch_icims_and_avature_parse_cards(monkeypatch):
    card = ('<li class="iCIMS_JobCardItem"><a href="https://careers-x.icims.com/jobs/1694/quant-dev/job?in_iframe=1" class="iCIMS_Anchor">'
            '<h3 >Quantitative Developer Intern</h3></a><div class="col-xs-12 description">Build things.</div>'
            '<dd class="iCIMS_JobHeaderData"><span >US-NY-New York</span></dd></li>')
    seen_ua = []
    monkeypatch.setattr(w.requests, "get", lambda url, params=None, headers=None, **k:
                        seen_ua.append(headers["User-Agent"]) or _Resp(card if params["pr"] == 0 else ""))
    out = w.fetch_icims({"host": "careers-x.icims.com"})
    assert out == [{"id": "1694", "title": "Quantitative Developer Intern", "location": "US-NY-New York",
                    "url": "https://careers-x.icims.com/jobs/1694/quant-dev/job", "content": "build things."}]
    assert "Windows" not in seen_ua[0]   # iCIMS 405s the default Windows UA
    art = ('<article class="article article--result" id="a1"><h3><a class="link" href="https://careers.twosigma.com/careers/'
           'JobDetail/New-York-Quantitative-Researcher-Intern-2028-Summer/14500">Quantitative Researcher - Intern [2028 Summer]</a></h3>'
           '<span class="paragraph_inner-span">United States - NY New York</span></article>')
    monkeypatch.setattr(w.requests, "get", lambda url, params=None, **k: _Resp(art if not params else art))
    ts = w.fetch_avature({"url": "https://careers.twosigma.com/careers/OpenRoles"})
    assert len(ts) == 1 and ts[0]["id"] == "14500" and ts[0]["location"] == "United States - NY New York"
    assert w._target_cycle(dict(ts[0]), FILTERS)[0] == "dated"


def test_offseason_tracker_rows_get_their_season():
    md = ("| Company | Role | Location | Apply |\n|---|---|---|---|\n"
          "| **Jane Street** | Software Engineer Fall Co-op | New York | [Apply](https://job-boards.greenhouse.io/janestreet/jobs/1) |\n"
          "| **Jane Street** | Software Engineer Spring Co-op | New York | [Apply](https://job-boards.greenhouse.io/janestreet/jobs/2) |\n")
    import types
    orig = w.requests.get
    w.requests.get = lambda *a, **k: types.SimpleNamespace(text=md, raise_for_status=lambda: None)
    try:
        rows = w.fetch_github_md({"url": "u", "cycle_year": "2027"})
    finally:
        w.requests.get = orig
    assert [r["terms"] for r in rows] == ["fall 2027", "spring 2027"]
    assert [w._target_cycle(r, FILTERS)[0] for r in rows] == ["dated", None]   # Spring 2027 is not a target


# ---------------- role keys (2026-12-07): ids that live in the query string ----------------
def test_role_key_keeps_query_ids_and_shares_greenhouse_amazon_ids():
    k = lambda u: w._role_key({"url": u})   # noqa: E731
    # the old key collapsed every Jump / HRT / Squarepoint role into one, so only the first could ever buzz
    assert k("https://www.jumptrading.com/hr/job?gh_jid=8052338") != k("https://www.jumptrading.com/hr/job?gh_jid=8052339")
    assert k("https://www.squarepoint-capital.com/open-opportunities?id=243853&gh_jid=243853") != \
        k("https://www.squarepoint-capital.com/open-opportunities?id=243854&gh_jid=243854")
    # one Greenhouse job, three links: board, firm careers page, embed
    assert k("https://job-boards.greenhouse.io/databricks/jobs/6866538002") == \
        k("https://databricks.com/company/careers/open-positions/job?gh_jid=6866538002") == \
        k("https://boards.greenhouse.io/embed/job_app?token=6866538002")
    # one Amazon job, three links (the OPEN_ROLES preview listed 10529525 twice)
    assert k("https://www.amazon.jobs/jobs/10529525/apply") == k("https://amazon.jobs/en/jobs/10529525/sde-intern") == \
        k("https://www.amazon.jobs/en/jobs/10529525/software-development-engineer-intern-co-op-robotics-2027")
    # ids in the path: the query is still ignored
    assert k("https://www.metacareers.com/jobs/4529244430625751?ref=simplify") == k("https://www.metacareers.com/jobs/4529244430625751")


def test_role_key_migration_is_silent_once_per_path(monkeypatch):
    sent = []
    monkeypatch.setattr(w, "notify", lambda title, body, url=None, **k: sent.append((title, url)))
    for name in ("sweep_firm_programs", "_load_opps", "digest_mlh", "digest_hackathons", "digest_local_events", "check_tracker_repos"):
        monkeypatch.setattr(w, name, lambda *a, **k: [])
    monkeypatch.setattr(w, "_verify_with_jd", lambda jobs, f, **k: (jobs, []))
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    job = lambda n: {"title": f"Quant Research Intern, Summer 2028 #{n}", "company": "Jump Trading", "location": "Chicago",  # noqa: E731
                     "url": f"https://www.jumptrading.com/hr/job?gh_jid={n}", "_cycle": "dated", "content": "x"}
    # production state before the fix: one collapsed key, a sweep baseline, no migration marker
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alert::role::jumptrading.com/hr/job": {"baseline": True}}
    w.run_alerts(cfg, FILTERS, state, roles=[job(1), job(2)])
    assert sent == [] and "alertbase::rolekey2::sweep" in state          # known roles re-keyed, no buzz
    w.run_alerts(cfg, FILTERS, state, roles=[job(1), job(2), job(3)])
    assert [u for _, u in sent] == ["https://www.jumptrading.com/hr/job?gh_jid=3"]   # a genuinely new Jump role buzzes now


def _md_rows(monkeypatch, md, **cfg):
    import types
    monkeypatch.setattr(w.requests, "get", lambda *a, **k: types.SimpleNamespace(text=md, raise_for_status=lambda: None))
    return w.fetch_github_md(dict({"url": "u"}, **cfg))


def test_github_md_maps_columns_by_header_and_term_column(monkeypatch):
    md = ("| Status | Organization | Role | Location | Application |\n|---|---|---|---|---|\n"
          "| ✅ **[OPEN]** | Five Rings | LINK 2027 Intensive | New York | [Apply](https://job-boards.greenhouse.io/fiveringsllc/jobs/5) |\n\n"
          "| Company | Role | Location | Season / Term | Link |\n|---|---|---|---|---|\n"
          "| Jane Street | SWE Co-op | New York | Winter 2028 | [Apply](https://job-boards.greenhouse.io/janestreet/jobs/6) |\n"
          "| Jane Street | SWE Co-op | New York | Spring 2027 | [Apply](https://job-boards.greenhouse.io/janestreet/jobs/7) |\n\n"
          "| Firm | Notes | Timing |\n|---|---|---|\n"
          "| Citadel | [Discover Citadel](https://www.citadel.com/x) | rolling |\n")
    rows = _md_rows(monkeypatch, md)
    assert [(r["company"], r["title"], r["location"], r["terms"]) for r in rows] == [
        ("Five Rings", "LINK 2027 Intensive", "New York", ""),             # the status cell is no longer the company
        ("Jane Street", "SWE Co-op", "New York", "winter 2028"),
        ("Jane Street", "SWE Co-op", "New York", "spring 2027"),
        ("Citadel", "Discover Citadel", "rolling", "")]                    # unknown header: back to company/title/location
    assert [w._target_cycle(dict(r), FILTERS)[0] for r in rows[1:3]] == ["dated", None]


def test_github_md_sections_heading_terms_and_repeats(monkeypatch):
    md = ("# List\n## New this week\n| Firm | Role | Location |\n|---|---|---|\n"
          "| Citadel | Quant Trader | NYC | [a](https://citadel.com/1) |\n"
          "## Summer 2027 internships\n| Firm | Role | Location | Link |\n|---|---|---|---|\n"
          "| Citadel | Quant Trader | NYC | [a](https://citadel.com/1) |\n"
          "## Summer 2028 internships\n| Firm | Role | Location | Link |\n|---|---|---|---|\n"
          "| Bridgewater | Investment Associate | NYC | [a](https://bw.com/2) |\n"
          "## Open to sophomores\n| Firm | Role | Location | Link |\n|---|---|---|---|\n"
          "| Citadel | Quant Trader | NYC | [a](https://citadel.com/1) |\n"
          "## Full-time roles\n| Firm | Role | Location | Link |\n|---|---|---|---|\n"
          "| Citadel | Quant Researcher | NYC | [a](https://citadel.com/3) |\n")
    rows = _md_rows(monkeypatch, md, start_at="^## Summer 2027", stop_at="^## Full-time", heading_terms=True, mark_intern=True)
    assert [(r["title"], r["terms"]) for r in rows] == [("Quant Trader Internship", "summer 2027"),
                                                        ("Investment Associate Internship", "summer 2028")]


def test_us_gate_catches_latam_balkans_africa():
    # Databricks "Belgrade" and Uber's Chile / Colombia interns reached OPEN_ROLES before 2026-12-07
    assert not any(w._is_us_location(x) for x in ["Belgrade, Serbia", "Santiago, Chile", "Medellín, Colombia",
                                                  "Lima, Peru", "Lagos, Nigeria", "Abu Dhabi"])
    assert all(w._is_us_location(x) for x in ["Lima, Ohio", "Athens, GA", "Panama City, FL", "Chicago, IL"])


def test_us_gate_state_codes_need_capitals_and_position():
    # WorldQuant "Beijing OR Shanghai" passed as Oregon before 2026-12-09
    assert not any(w._is_us_location(x) for x in ["Beijing OR Shanghai", "Shanghai or Beijing", "London or Paris",
                                                  "Hong Kong, China; Singapore"])
    assert all(w._is_us_location(x) for x in ["Portland, OR", "Portland OR", "Denver, CO; London", "Toronto, ON; Austin, TX",
                                              "Lima, OH 45801", "Shanghai; Seattle, WA", "London, UK | New York, NY"])


def test_fetch_oracle_hcm_pages(monkeypatch):
    calls = []

    def get(url, params=None, **k):
        calls.append(params["finder"])
        off = int(re.search(r"offset=(\d+)", params["finder"]).group(1))
        reqs = [{"Id": str(off + i), "Title": f"2028 Software Engineering Intern {off + i}", "PrimaryLocation": "San Francisco, CA",
                 "secondaryLocations": [{"Name": "New York, NY"}]} for i in range(25 if off == 0 else 5)]
        return _Resp(data={"items": [{"TotalJobsCount": 30, "requisitionList": reqs}]})
    monkeypatch.setattr(w.requests, "get", get)
    out = w.fetch_oracle_hcm({"host": "x.fa.ocs.oraclecloud.com", "site": "CX_1", "keyword": "intern"})
    assert len(out) == 30 and len(calls) == 2 and "keyword=intern" in calls[0]
    assert out[0]["url"] == "https://x.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/0"
    assert out[0]["location"] == "San Francisco, CA; New York, NY"


# ---------------- SMS via Verizon's email-to-SMS gateway (2026-12-07) ----------------
def test_sms_text_fits_160_and_keeps_the_link():
    t = w.sms_text("OPEN: Citadel SWE Intern Fall 2028", "https://www.citadel.com/careers/details/software-engineer-intern-us/")
    assert t == "OPEN: Citadel SWE Intern Fall 2028 https://www.citadel.com/careers/details/software-engineer-intern-us/"
    long_url = "https://www.jumptrading.com/hr/job?gh_jid=8052338&gh_src=" + "x" * 150
    t = w.sms_text("OPEN: Jump Trading Quant Research Intern – Summer 2028", long_url)
    assert len(t) <= 160 and t.isascii() and t.endswith("boards.greenhouse.io/embed/job_app?token=8052338")
    t = w.sms_text("PROGRAM OPEN: " + "Very Long Program Name " * 10, "https://careers.example.com/" + "p" * 200)
    assert len(t) <= 160
    assert w._short_url("https://www.squarepoint-capital.com/open-opportunities?id=243853&utm=x") == \
        "squarepoint-capital.com/open-opportunities?id=243853"


def test_sms_quiet_hours_hold_then_one_morning_text(monkeypatch):
    import datetime as _d
    sent = []
    monkeypatch.setenv("SMS_TO", "x@vtext.example")
    monkeypatch.setattr(w, "send_sms", lambda text: sent.append(text) or True)
    state = {}
    night, morning = _d.datetime(2026, 12, 8, 2, 0), _d.datetime(2026, 12, 8, 8, 5)
    w._sms_alerts(state, FILTERS, [("OPEN: Citadel SWE Intern Fall 2028", "https://citadel.com/a")], local=night)
    w._sms_alerts(state, FILTERS, [("OPEN: Jane Street QR Intern Summer 2028", "https://janestreet.com/b")], local=night)
    assert sent == [] and len(state[w.SMS_PENDING]["items"]) == 2        # nothing texted at 2am
    w._sms_alerts(state, FILTERS, [], local=morning)
    assert len(sent) == 1 and sent[0].startswith("2 overnight alerts: OPEN: Citadel") and len(sent[0]) <= 160
    assert w.SMS_PENDING not in state
    w._sms_alerts(state, FILTERS, [("OPEN: HRT Algo Dev Intern Summer 2028", "https://hrt.com/c")], local=morning)
    assert sent[-1] == "OPEN: HRT Algo Dev Intern Summer 2028 https://hrt.com/c"
    monkeypatch.delenv("SMS_TO")
    w._sms_alerts(state, FILTERS, [("x", "y")], local=morning)
    assert len(sent) == 2                                                  # inert without the secret


# ---------------- 2026-12-08: email == phone, JD check for more boards, non-CS titles ----------------
# Alex got "[Internship Watcher] 4 new role(s) just opened": Amazon SWE Intern
# (JD: "Graduation Year: Winter 2027 or Spring/Summer 2028"), Amazon Applied
# Scientist Intern, Prime Air Flight Sciences / Vehicle Design, Amazon ASIC
# Engineer Intern, and NVIDIA Software Engineering Intern ("2 Locations" =
# Yerevan). The phone held all four as undated; the sweep email sent them anyway.
AMZN_SWE_JD = ("<p>Are you a student with Winter 2027 graduation dates? Join us.</p>"
               "<br/>- Graduation Year: Winter 2027 or Spring/Summer 2028<br/>- Experience with Java")


def test_non_cs_titles_dropped_cs_titles_kept():
    drop = ["ASIC Engineer Intern", "Applied Scientist Intern, Prime Air Flight Sciences \u2014 Vehicle Design, Modeling, & Test",
            "Hardware Engineering Intern", "FPGA Engineer Intern", "Electrical Engineering Intern - Summer 2028",
            "Chip Design Intern", "Thermal Engineering Intern", "Quantum Hardware Intern", "RF Systems Intern",
            "Physical Design Intern, 2028", "Data Center Technician Intern",
            "Control Engineer Intern, AWS Data Center Controls Deployment & Services team",
            "Industrial Development Engineer Intern/Co-op, ROBOTICS - 2027",
            "Associate Delivery Consultant Intern, National Security, AWS Professional Services"]
    keep = ["Embedded Software Engineer Intern", "ML Systems Intern", "Applied Scientist Intern",
            "Software Engineering Intern, Hardware Platforms", "Machine Learning Intern - Silicon",
            "Quantitative Research Intern", "Software Engineer Intern, Low Latency Systems", "Data Science Intern",
            "Systems Software Engineer Intern, Autonomous Vehicles", "Quant Trader Intern",
            "Software Development Engineer in Test Intern", "Flight Software Intern",
            "Embodied AI Intern - Advanced Manufacturing", "Research Intern - Data Center and AI Networking",
            # review 2026-12-08: SWE-family titles that name hardware must stay
            "Site Reliability Engineering Intern - Data Center Infrastructure", "Infrastructure Engineer Intern, Data Center Automation",
            "Security Engineer Intern, Hardware Security", "Platform Engineer Intern - Hardware Acceleration",
            "Backend Engineer Intern - Industrial IoT", "Algorithm Engineer Intern - Chip Placement",
            "Reinforcement Learning Research Intern, Chip Design", "NLP Research Intern - Materials"]
    w.DROP_COUNTS.clear()
    for t in drop:
        assert not w.is_relevant({"title": t, "content": ""}, FILTERS), t
    for t in keep:
        assert w.is_relevant({"title": t, "content": ""}, FILTERS), t
    assert w.DROP_COUNTS.get("non-cs-domain:asic") == 1 and w.DROP_COUNTS.get("non-cs-domain:vehicle design") == 1
    assert not w._non_cs_title("electrical and computer engineering intern", FILTERS)   # rescued here; title_require_any decides


def test_grad_window_date_before_graduation_word():
    wins, _ = w._grad_windows(w._plain(AMZN_SWE_JD))
    assert ((2027, 12), (2027, 12)) in wins and ((2027, 12), (2028, 8)) in wins
    # the "Winter 2027" there is a graduation date, not the role's (off-cycle) term
    assert w._target_cycle({"title": "Software Engineering Intern", "content": AMZN_SWE_JD}, FILTERS)[0] is None
    ok = "Graduation Year: Winter 2028 or Spring/Summer 2029. Students with December 2028 graduation dates."
    assert w._target_cycle({"title": "Software Engineering Intern", "content": ok}, FILTERS)[:2] == ("dated", "grad-window")
    # Amazon's general intern JDs: "expected degree conferral date between October 2027 - September 2029"
    amzn = "fall 2027 (start august/september). expected degree conferral date between october 2027 \u2013 september 2029"
    assert w._target_cycle({"title": "Software Development Engineer Intern", "content": amzn,
                            "terms": "summer 2027 fall 2027"}, FILTERS)[:2] == ("dated", "grad-window")
    # a window that closes before Fall 2027 starts fits no target term, off-cycle labels or not
    gone = "students graduating between december 2026 and june 2027"
    assert w._target_cycle({"title": "Off-Cycle Quant Intern", "content": gone, "terms": "fall 2027"}, FILTERS)[0] is None


def test_jd_supported_and_workday_detail_url(monkeypatch):
    nv = "https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226"
    snap = "https://wd1.myworkdaysite.com/en-US/recruiting/snapchat/snap/job/Los-Angeles/Software-Engineer-Intern_R1"
    for u in (nv, snap, "https://www.amazon.jobs/en/jobs/10622153/software-engineering-intern",
              "https://job-boards.greenhouse.io/janestreet/jobs/123", "https://jobs.lever.co/palantir/0f7cd6c6-6c1e-4b54-9a0c-1d2f3e4a5b6c",
              "https://jobs.ashbyhq.com/openai/0f7cd6c6-6c1e-4b54-9a0c-1d2f3e4a5b6c", "https://jobs.smartrecruiters.com/LinkedIn3/744000012345678"):
        assert w._jd_supported(u), u
    assert not w._jd_supported("https://www.metacareers.com/jobs/4529244430625751")
    calls = []

    class R:
        status_code, ok = 200, True
        def __init__(self, url): calls.append(url)
        def json(self):
            return {"jobPostingInfo": {"jobDescription": "<p>Graduating in 2027.</p>", "location": "Armenia, Yerevan",
                                       "additionalLocations": ["Armenia, Remote"]}}
    monkeypatch.setattr(w.requests, "get", lambda url, **k: R(url))
    out = w._fetch_jd(nv)
    assert calls[-1] == ("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/nvidiaexternalcareersite"
                         "/job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226")
    assert out["status"] == "ok" and out["loc"] == "Armenia, Yerevan; Armenia, Remote"
    w._fetch_jd(snap)
    assert calls[-1] == "https://wd1.myworkdaysite.com/wday/cxs/snapchat/snap/job/Los-Angeles/Software-Engineer-Intern_R1"


def _fake_jd(monkeypatch, table):
    calls = []

    def fetch(url):
        calls.append(url)
        return table[url]
    monkeypatch.setattr(w, "_fetch_jd", fetch)
    monkeypatch.setattr(w, "JD_BUDGET", {"seconds": 30.0, "fetches": 50})
    monkeypatch.setattr(w, "_JD_TRIED", set())
    return calls


def test_verify_with_jd_amazon_workday_cache_and_budget(monkeypatch):
    amzn = "https://www.amazon.jobs/en/jobs/10622153/software-engineering-intern"
    nv = "https://nvidia.wd5.myworkdayjobs.com/en-US/x/job/Armenia-Yerevan/Software-Engineering-Intern_JR1"
    good = "https://nvidia.wd5.myworkdayjobs.com/en-US/x/job/US-CA-Santa-Clara/Software-Engineering-Intern_JR2"
    calls = _fake_jd(monkeypatch, {
        amzn: {"status": "ok", "text": AMZN_SWE_JD, "loc": "San Francisco, California, USA"},
        nv: {"status": "ok", "text": "<p>Build CUDA tools.</p>", "loc": "Armenia, Yerevan; Armenia, Remote"},
        good: {"status": "ok", "text": "<p>Students graduating between December 2028 and June 2029.</p>", "loc": "US, CA, Santa Clara"}})
    jobs = lambda: [{"title": "Software Engineering Intern", "company": "Amazon", "url": amzn, "content": ""},  # noqa: E731
                    {"title": "Software Engineering Intern", "company": "nvidia", "url": nv, "location": "2 Locations", "content": ""},
                    {"title": "Software Engineering Intern", "company": "nvidia", "url": good, "location": "2 Locations", "content": ""}]
    w.DROP_COUNTS.clear()
    state = {}
    kept, dropped = w._verify_with_jd(jobs(), FILTERS, state=state)
    assert [j["url"] for j in kept] == [good] and kept[0]["_cycle"] == "dated" and kept[0]["location"] == "US, CA, Santa Clara"
    assert {j["url"] for j in dropped} == {amzn, nv}
    assert w.DROP_COUNTS.get("not-target-cycle:jd-grad-window") == 1 and w.DROP_COUNTS.get("non-US:jd-location") == 1
    assert "graduation year: winter 2027" in state["jd::amazon:10622153"]["t"]
    kept2, dropped2 = w._verify_with_jd(jobs(), FILTERS, state=state)       # cached: no new fetches
    assert len(calls) == 3 and [j["url"] for j in kept2] == [good] and len(dropped2) == 2
    j = {"title": "Software Engineering Intern", "company": "nvidia", "url": good.replace("JR2", "JR3"), "content": ""}
    kept3, _ = w._verify_with_jd([j], FILTERS, state={}, budget=0)          # over budget: kept, waits
    assert kept3 == [j] and j["_jd_pending"] and len(calls) == 3


def test_verify_with_jd_one_try_per_run_then_settles(monkeypatch):
    u = "https://job-boards.greenhouse.io/citadel/jobs/9"
    calls = _fake_jd(monkeypatch, {u: {"status": "retry", "text": "", "loc": ""}})
    state = {}
    job = lambda: {"title": "SWE Intern", "company": "Citadel", "url": u, "content": ""}  # noqa: E731
    for n in range(1, w.JD_MAX_TRIES):
        w._JD_TRIED.clear()                                                # a new run
        for _ in range(2):                                                 # sweep + run_alerts in one run
            j = job()
            w._verify_with_jd([j], FILTERS, state=state)
            assert j.get("_jd_pending") and state["jd::greenhouse:9"]["fail"] == n
        assert len(calls) == n                                             # one fetch per run
        state["jd::greenhouse:9"]["ft"] -= w.JD_FAIL_SPACING               # the next run is hours later
    w._JD_TRIED.clear()
    j = job()
    kept, _ = w._verify_with_jd([j], FILTERS, state=state)
    assert kept == [j] and j.get("_jd_unread") and not j.get("_jd_pending")   # last miss: goes ahead, marked unread


def test_jd_digest_keeps_every_grad_window_and_the_gate_agrees():
    bullets = "".join(f"<li>Experience with tool {i} and systems design in production</li>" for i in range(8))
    ugly = ("<p>Join our Summer 2028 internship class.</p><ul>" + bullets
            + "<li>Bachelor's degree, graduating between December 2027 and August 2028</li></ul>")
    years = "".join(f"<p>In {2000 + i} we opened office number {i}.</p>" for i in range(12)) + \
        "<p>Students graduating between December 2027 and August 2028.</p>"
    for jd in (ugly, years, AMZN_SWE_JD, "<p>Summer 2028 SWE intern. Graduating May 2029 or later.</p>"):
        for terms in ("summer 2028", "winter 2028 spring 2028 summer 2028", ""):
            full = w._target_cycle({"title": "Quantitative Research Intern", "content": jd, "terms": terms}, FILTERS)
            dig = w._target_cycle({"title": "Quantitative Research Intern", "content": w._jd_digest(jd), "terms": terms}, FILTERS)
            assert full == dig, (jd[:40], terms, full, dig)
    assert w._target_cycle({"title": "QR Intern", "content": w._jd_digest(ugly), "terms": "summer 2028"}, FILTERS)[0] is None


def test_failed_refetch_keeps_the_cached_verdict(monkeypatch):
    u = "https://job-boards.greenhouse.io/drweng/jobs/9"
    _fake_jd(monkeypatch, {u: {"status": "gone", "text": "", "loc": ""}})
    old = (dt.date.today() - dt.timedelta(days=w.JD_TTL_DAYS + 1)).isoformat()
    state = {"jd::greenhouse:9": {"d": old, "t": "graduating between december 2027 and august 2028", "loc": "Chicago"}}
    j = {"title": "Quantitative Research Intern", "company": "DRW", "url": u, "content": "", "terms": "summer 2028"}
    kept, dropped = w._verify_with_jd([j], FILTERS, state=state)
    assert dropped == [j] and kept == [] and "fail" not in state["jd::greenhouse:9"]


def test_reverse_grad_regex_does_not_eat_the_roles_own_term():
    for body in ("Join our Summer 2028 graduate and undergraduate internship program",
                 "<li>Internship term: Summer 2028</li><li>Graduate students are welcome</li>",
                 "This Summer 2028 grad-level internship", "The internship runs May 2028 - August 2028 Graduates of the program get offers"):
        assert w._target_cycle({"title": "Software Engineer Intern", "content": body}, FILTERS)[0] == "dated", body
    assert w._grad_windows("open to december 2027 graduates or later")[0] == [((2027, 12), (9999, 12))]
    assert w.prune_jd_cache({"jd::x": {"d": "garbage"}, "jd::y": {"d": 5}, "jd::z": {"d": dt.date.today().isoformat()}}) == 2


def _alert_env(monkeypatch, progs=()):
    pushed, emails = [], []
    monkeypatch.setattr(w, "notify", lambda title, body, url=None, **k: pushed.append((title, url)) or True)
    monkeypatch.setattr(w, "sweep_firm_programs", lambda *a, **k: list(progs))
    for name in ("_load_opps", "digest_mlh", "digest_hackathons", "digest_local_events", "check_tracker_repos"):
        monkeypatch.setattr(w, name, lambda *a, **k: [])
    monkeypatch.setenv("SMTP_USERNAME", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setenv("EMAIL_TO", "alex@example.com")
    monkeypatch.setattr(w, "_smtp_deliver", lambda msg, to: emails.append(msg))
    monkeypatch.setattr(w, "JD_BUDGET", {"seconds": 30.0, "fetches": 50})
    return pushed, emails


def _email_links(msg):
    import base64
    html = base64.b64decode(msg.get_payload()[0].get_payload()).decode()
    return re.findall(r"href='([^']+)'", html), html


def test_email_carries_exactly_the_push_set_and_never_repeats(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    cfg = {"alerts": {"max_per_run": 1}, "firms": []}
    filters = dict(FILTERS, target_cycle=dict(FILTERS["target_cycle"], undated_alert_from="2099-01-01"))
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}}
    role = lambda n, comp, title, cyc="dated": {"title": title, "company": comp, "location": "New York, NY",  # noqa: E731
                                                "url": f"https://example.com/{n}", "_cycle": cyc, "content": "x"}
    roles = [role(1, "Stripe", "Software Engineer Intern, Summer 2028"),
             role(2, "Citadel", "Quantitative Research Intern, Fall 2027"),
             role(3, "Amazon", "Software Engineering Intern", "undated"),     # held: neither channel
             role(4, "Acme Corp", "SWE Intern, Summer 2028")]                  # not a top firm: neither
    w.run_alerts(cfg, filters, state, roles=roles)
    assert len(emails) == 1
    links, html = _email_links(emails[0])
    assert sorted(links[:-1]) == ["https://example.com/1", "https://example.com/2"]   # last link: OPEN_ROLES.md
    assert links[-1].endswith("/OPEN_ROLES.md") and "Tap to open" not in html
    assert emails[0]["Subject"].startswith("[Watcher] OPEN: Citadel Quant Research Intern") and emails[0]["Subject"].endswith("(+1 more)")
    # phone: 1 individual push (cap 1) + the "+1 more" batch: the same two roles.
    # The batch goes first so the best push lands on top of the phone's list.
    assert pushed[0][0] == "+1 more opportunities" and pushed[-1][1] == "https://example.com/2"
    assert state["alert::role::example.com/1"]["emailed"] and state["alert::role::example.com/3"]["held"] == "undated"
    w.run_alerts(cfg, filters, state, roles=roles)
    assert len(emails) == 1                                                    # emailed once, never again
    # a held-over item that was already emailed, plus the same key twice: nothing new to send
    state[w.EMAIL_PENDING] = {"items": [{"t": "OPEN: x", "b": "", "u": "https://example.com/1", "k": "alert::role::example.com/1"}]}
    assert w._email_alerts(state, [(0, "OPEN: x", "", "https://example.com/1", "alert::role::example.com/1")]) is False
    state.pop(w.EMAIL_PENDING)
    state["alert::due1::z"] = {"title": "z"}
    item = (0, "DUE tomorrow: z", "", "https://z", "alert::due1::z")
    state[w.EMAIL_PENDING] = {"items": [{"t": item[1], "b": "", "u": item[3], "k": item[4]}]}
    assert w._email_alerts(state, [item]) and len(emails) == 2
    assert _email_links(emails[1])[0].count("https://z") == 1               # once, not twice


def test_unread_jd_waits_then_held_role_is_redecided_once_readable(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    u = "https://job-boards.greenhouse.io/citadel/jobs/77"
    table = {u: {"status": "retry", "text": "", "loc": ""}}
    calls = _fake_jd(monkeypatch, table)
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}}
    role = lambda: {"title": "Software Engineer Intern", "company": "Stripe", "location": "Chicago",  # noqa: E731
                    "url": u, "_cycle": "undated", "content": ""}
    w.run_alerts(cfg, FILTERS, state, roles=[role()])
    assert "alert::role::greenhouse:77" not in state and len(calls) == 1      # JD unread: nothing recorded yet
    for _ in range(w.JD_MAX_TRIES):
        state["jd::greenhouse:77"]["ft"] -= w.JD_FAIL_SPACING                # the next run is hours later
        w._JD_TRIED.clear()
        w.run_alerts(cfg, FILTERS, state, roles=[role()])
    assert state["alert::role::greenhouse:77"]["held"] == "undated" and state["alert::role::greenhouse:77"]["jd"] == "unread"
    table[u] = {"status": "ok", "text": "<p>Students graduating between December 2028 and June 2029.</p>", "loc": "Chicago"}
    state["jd::greenhouse:77"]["d"] = "2000-01-01"                            # retry window passed
    w._JD_TRIED.clear()
    w.run_alerts(cfg, FILTERS, state, roles=[role()])
    assert [x for _, x in pushed] == [u] and len(emails) == 1                 # readable now: dated, both channels
    assert "jd" not in state["alert::role::greenhouse:77"] and state["alert::role::greenhouse:77"]["emailed"]


def test_email_includes_program_pushes_and_retries_a_failed_send(monkeypatch):
    prog = {"company": "Five Rings", "title": "LINK 2028", "url": "https://gh/fr/9", "location": "New York", "_board": "gh:fr"}
    pushed, emails = _alert_env(monkeypatch, progs=[prog])
    monkeypatch.setattr(w, "_BOARD_OK", {"gh:fr"})
    state = {"alert::prog::https://gh/fr/1": {"title": "old"}, "alertbase::boards::prog": {"ids": ["gh:fr"]}}
    boom = {"n": 0}

    def flaky(msg, to):
        boom["n"] += 1
        if boom["n"] == 1:
            raise OSError("smtp down")
        emails.append(msg)
    monkeypatch.setattr(w, "_smtp_deliver", flaky)
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    w.run_alerts(cfg, FILTERS, state, roles=[])
    assert [u for _, u in pushed] == ["https://gh/fr/9"] and emails == [] and w.EMAIL_PENDING in state
    w.run_alerts(cfg, FILTERS, state, roles=[])                                # nothing new: the held email goes out
    assert len(emails) == 1 and emails[0]["Subject"] == "[Watcher] PROGRAM OPEN: Five Rings LINK 2028"
    assert w.EMAIL_PENDING not in state and state["alert::prog::https://gh/fr/9"]["emailed"]


def test_the_four_bs_roles_from_dec_8_reach_neither_channel(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    amzn = "https://www.amazon.jobs/en/jobs/10622153/software-engineering-intern"
    nv = "https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226"
    _fake_jd(monkeypatch, {
        amzn: {"status": "ok", "text": AMZN_SWE_JD, "loc": "San Francisco, California, USA"},
        nv: {"status": "ok", "text": "<p>Work on CUDA libraries.</p>", "loc": "Armenia, Yerevan; Armenia, Remote"}})
    four = [{"title": "Software Engineering Intern", "company": "Amazon", "location": "San Francisco, CA", "url": amzn, "content": ""},
            {"title": "Applied Scientist Intern, Prime Air Flight Sciences \u2014 Vehicle Design, Modeling, & Test",
             "company": "Amazon (AWS / Robotics / all)", "location": "Seattle, Washington, USA",
             "url": "https://www.amazon.jobs/en/jobs/10623992/applied-scientist-intern", "content": "no year here"},
            {"title": "ASIC Engineer Intern", "company": "Amazon", "location": "Cupertino, CA",
             "url": "https://amazon.jobs/en/jobs/10532796/asic-engineer", "content": ""},
            {"title": "Software Engineering Intern", "company": "nvidia", "location": "2 Locations", "url": nv, "content": ""}]
    # the sweep's gates, in main()'s order
    relevant = [j for j in four if w.is_relevant(j, FILTERS) and w._is_us_location(j["location"])
                and w._is_top_firm(j["company"]) and w._is_target_cycle(j, FILTERS)]
    assert [j["url"] for j in relevant] == [amzn, nv]                          # ASIC + Prime Air: non-CS title
    kept, dropped = w._verify_with_jd(relevant, FILTERS, state={})
    assert kept == [] and len(dropped) == 2                                   # 2027 grad window; Yerevan
    # the fast path / run_alerts' own JD check: same two content-less roles, fresh state
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}}
    again = [dict(four[0], content="", _cycle="undated"), dict(four[3], content="", location="2 Locations", _cycle="undated")]
    for j in again:
        j.pop("_jd", None)
    monkeypatch.setattr(w, "_JD_TRIED", set())
    w.run_alerts({"alerts": {"max_per_run": 6}, "firms": []}, FILTERS, state, roles=again)
    assert pushed == [] and emails == []
    assert state["alert::role::amazon:10622153"]["dropped"] == "grad-window"
    assert state["alert::role::" + w._role_key(again[1])]["dropped"] == "jd-location"


def test_merge_remote_alert_state_takes_newer_records():
    local = {"alert::role::a": {"title": "a", "baseline": True}, "alert::email_pending": {"items": [1]},
             "jd::x": {"d": "2026-12-08", "t": "local"}, "https://role/1": {"title": "r"}}
    remote = {"alert::role::a": {"title": "a", "baseline": True}, "alert::role::b": {"title": "b", "emailed": "2026-12-08"},
              "alertpw::https://p": {"h": "new", "sent": "2026-12-08"}, "jd::x": {"d": "2026-12-01", "t": "remote"},
              "jd::y": {"d": "2026-12-08", "t": "y"}, "https://role/2": {"title": "not merged"}}
    assert w.merge_remote_alert_state(local, remote=remote) == 4
    assert local["alert::role::b"]["emailed"] and local["alertpw::https://p"]["h"] == "new"
    assert local["jd::x"]["t"] == "local" and local["jd::y"]["t"] == "y"
    assert "alert::email_pending" not in local and "https://role/2" not in local


# ---------------- 2026-12-08: Verizon gateway gone, Discord webhook, role scope ----------------
def test_verizon_email_to_text_is_skipped_other_carriers_still_send(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(w, "_smtp_deliver", lambda msg, to: sent.append(to))
    monkeypatch.setattr(w, "_SMS_DEAD_LOGGED", [])
    monkeypatch.setattr(w, "DRY_RUN", False)
    monkeypatch.setenv("SMTP_USERNAME", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    for gw in ("5550001111@vtext.com", "5550001111@VZWPIX.com"):
        monkeypatch.setenv("SMS_TO", gw)
        assert w.send_sms("OPEN: x https://a") is False
    state = {w.SMS_PENDING: {"items": [{"t": "OPEN: old", "u": ""}]}}
    w._sms_alerts(state, FILTERS, [("OPEN: y", "https://b")], local=dt.datetime(2026, 12, 8, 9, 0))
    assert sent == [] and w.SMS_PENDING not in state                      # nothing mailed, nothing held
    out = capsys.readouterr().out
    assert out.count("Verizon email-to-text is decommissioned; SMS skipped") == 1 and "5550001111" not in out
    monkeypatch.setenv("SMS_TO", "5550001111@tmomail.net")                  # other carriers keep working
    assert w.send_sms("OPEN: x https://a") and sent == [["5550001111@tmomail.net"]]


def test_discord_payload_builder():
    p = w.discord_payload("OPEN: Citadel SWE Intern Fall 2028", "Software Engineer Intern · New York, NY",
                          "https://www.citadel.com/careers/details/swe-intern/")
    assert p == {"content": "**OPEN: Citadel SWE Intern Fall 2028**\nSoftware Engineer Intern · New York, NY\n"
                            "https://www.citadel.com/careers/details/swe-intern/", "allowed_mentions": {"parse": []}}
    # posting titles are third-party text: markdown escaped, and no mention can ping
    p = w.discord_payload("OPEN: Acme *Quant* Intern @everyone", "a_b · NYC")
    assert p["content"] == "**OPEN: Acme \\*Quant\\* Intern @everyone**\na\\_b · NYC" and p["allowed_mentions"] == {"parse": []}
    p = w.discord_payload("OPEN: X", "y" * 5000, "https://x.example/1")
    assert len(p["content"]) <= 2000 and p["content"].startswith("**OPEN: X**\ny") and p["content"].endswith("...\nhttps://x.example/1")
    b = w.discord_batch_payload(["OPEN: A", "PROGRAM OPEN: B"], "https://github.com/r/blob/main/OPEN_ROLES.md")
    assert b["content"] == "**+2 more**\n- OPEN: A\n- PROGRAM OPEN: B\nhttps://github.com/r/blob/main/OPEN_ROLES.md"
    b = w.discord_batch_payload([f"OPEN: {'z' * 80} {i}" for i in range(60)], "https://l")
    assert len(b["content"]) <= 2000 and "\n- ...and " in b["content"] and b["content"].endswith("\nhttps://l")
    # line 2: a queue item's 7th field, else its body minus the 'Tap to open' sentence
    assert w._queue_detail((0, "t", "Deadline 2026-12-10. Tap to open the posting.", "u", "k")) == "Deadline 2026-12-10."
    assert w._queue_detail((0, "t", "b", "u", "k", "tags", "Title · Loc")) == "Title · Loc"


def test_discord_every_urgent_alert_once_any_hour_overflow_batched_url_never_printed(monkeypatch, capsys):
    pushed, emails = _alert_env(monkeypatch)
    posts = []

    class R:
        status_code = 204
    monkeypatch.setattr(w.requests, "post", lambda url, json=None, **k: posts.append((url, json)) or R())
    monkeypatch.setattr(w, "DRY_RUN", False)
    monkeypatch.setattr(w, "_local_now", lambda f: (None, dt.datetime(2026, 12, 9, 3, 0), -5))   # 3am: Discord still sends
    hook = "https://discord.com/api/webhooks/123456/s3cr3t-T0KEN"
    monkeypatch.setenv("DISCORD_WEBHOOK", hook)
    cfg = {"alerts": {"max_per_run": 2}, "firms": []}
    state = {f"alertbase::{k}::{p}": {"at": "2026-12-07"} for k in ("role", "rolekey2") for p in ("sweep", "fast")}
    role = lambda n, comp, title: {"title": title, "company": comp, "location": "New York, NY",  # noqa: E731
                                   "url": f"https://example.com/{n}", "_cycle": "dated", "content": "x"}
    roles = [role(1, "Stripe", "Software Engineer Intern, Summer 2028"),
             role(2, "Citadel", "Software Engineer Intern, Fall 2028"),
             role(3, "Jane Street", "Quantitative Researcher Intern, Summer 2028")]
    w.run_alerts(cfg, FILTERS, state, roles=roles)
    msgs = [j["content"] for _, j in posts]
    assert all(u == hook for u, _ in posts) and len(msgs) == 3              # 2 individual + one "+1 more"
    assert msgs[0] == ("**OPEN: Citadel SWE Intern, Fall 2028**\nSoftware Engineer Intern, Fall 2028 · New York, NY\n"
                       "https://example.com/2")
    assert msgs[1].startswith("**OPEN: Jane Street Quant Research Intern, Summer 2028**\n")
    assert msgs[2].startswith("**+1 more**\n- OPEN: Stripe SWE Intern, Summer 2028\nhttps://github.com/") \
        and msgs[2].endswith("/OPEN_ROLES.md")
    # the fast poll sees the same roles plus one new one: only the new one goes out (same alert:: keys)
    monkeypatch.setattr(w, "alerts_role_check", lambda *a, **k: roles + [role(4, "Two Sigma", "Quantitative Researcher Intern, Fall 2027")])
    w.run_alerts(cfg, FILTERS, state)
    assert len(posts) == 4 and posts[3][1]["content"].startswith("**OPEN: Two Sigma Quant Research Intern, Fall 2027**")
    w.run_alerts(cfg, FILTERS, state)
    assert len(posts) == 4
    # a network error's message carries the URL: logged by type only
    def boom(url, **k):
        raise w.requests.ConnectionError(f"Max retries exceeded with url: {url}")
    monkeypatch.setattr(w.requests, "post", boom)
    assert w.send_discord(w.discord_payload("OPEN: x")) is False
    out = capsys.readouterr().out
    assert "s3cr3t" not in out and "ConnectionError" in out
    # not a Discord webhook URL: refused; DRY_RUN: printed, not posted; unset: inert
    monkeypatch.setenv("DISCORD_WEBHOOK", "https://evil.example/api/webhooks/1/x")
    assert w.send_discord(w.discord_payload("OPEN: x")) is False
    monkeypatch.setenv("DISCORD_WEBHOOK", hook)
    monkeypatch.setattr(w, "DRY_RUN", True)
    assert w.send_discord(w.discord_payload("OPEN: y", "T · L", "https://u")) is True
    assert "DRY RUN discord -> **OPEN: y** | T · L | https://u" in capsys.readouterr().out
    monkeypatch.delenv("DISCORD_WEBHOOK")
    assert w._discord_alerts([(0, "OPEN: z", "", "https://z", "k")]) == 0


def test_technical_roles_pass_quant_research_trading_dev_ml():
    keep = ["Quantitative Researcher Intern", "Quant Trader Intern", "Trading Intern (Quant)", "Quantitative Trader Intern",
            "Quantitative Trading Intern", "Quant Developer Intern", "Quantitative Developer Intern", "Research Engineer Intern",
            "Machine Learning Research Intern", "Computer Vision Intern", "AI Research Intern", "Algorithmic Trading Intern",
            "Salesforce Developer Intern",                      # the old substring 'sales' dropped this
            # technical roles on finance-named teams (review 2026-12-08): a title_business_keep word keeps them
            "Quant Research Intern - Capital Markets", "Software Engineer Intern, Sales Technology",
            "Machine Learning Intern, Sales AI", "Software Engineering Intern - Wealth Management Technology",
            "Software Engineer Intern (Capital Markets)", "Quantitative Equity Research Intern",
            "Systematic Equity Research Intern (Quant)", "Quant Developer Intern, Private Equity Tech"]
    w.DROP_COUNTS.clear()
    for t in keep:
        job = {"title": t, "content": "<p>Summer 2028 internship in New York.</p>", "location": "New York, NY"}
        assert w.is_relevant(job, FILTERS), (t, dict(w.DROP_COUNTS))
        assert w._target_cycle(job, FILTERS)[:2] == ("dated", "body-cycle"), t


def test_investment_and_finance_business_titles_drop():
    drop = {"2028 Investment Associate Intern": "investment associate",          # Bridgewater
            "2028 Investment Associate Intern - Hackathon Immersion": "investment associate",
            "Investment Analyst Intern": "investment analyst", "Investment Banking Summer Intern": "investment banking",
            "Private Equity Intern": "private equity", "Equity Research Intern": "equity research",
            "Wealth Management Intern": "wealth", "Sales Intern": "sales", "Sales & Trading Intern": "sales",
            "Capital Markets Intern": "capital markets", "Hedge Fund Associate Intern": "hedge fund associate",
            "2028 Investment Associate Intern - Macro Research in Markets Immersion": "investment associate",
            "2028 Point72 Academy Investment Analyst Summer Internship Program - US": "investment analyst",
            "Software Sales Intern": "sales", "AI Sales Intern": "sales", "Sales Engineer Intern": "sales"}
    w.DROP_COUNTS.clear()
    for t, term in drop.items():
        assert not w.is_relevant({"title": t, "content": "Summer 2028"}, FILTERS), t
        assert w._business_title(t.lower(), FILTERS) == term, t
    assert w.DROP_COUNTS["business:investment associate"] == 3 and w.DROP_COUNTS["business:sales"] == 5
    assert "investment associate" not in FILTERS["title_require_any"]
    assert w._business_title("software engineer intern, wealthfront", FILTERS) is None


def test_phd_titles_drop():
    w.DROP_COUNTS.clear()
    for t in ["PhD Research Intern", "Ph.D. Software Engineer Intern", "Quantitative Researcher Intern, PhD",
              "Doctoral Intern - Computer Vision", "Postdoc Intern - Machine Learning", "Postdoctoral Research Intern"]:
        assert not w.is_relevant({"title": t, "content": ""}, FILTERS), t
    assert all(k.startswith("excluded:") for k in w.DROP_COUNTS)


# Amazon's "Robotics Applied Scientist II Intern/Co-op (2027)" (amazon.jobs 10604778),
# trimmed: every title gate passes, the JD wants current PhD students.
AMZN_AS2_JD = ("robotics applied scientist ii intern/co-op (2027)<br/><br/>are you passionate about robotics and research? "
               "we’re looking for current phd students with a passion for robotic research and applications to join us "
               "in 2027 as robotics applied scientist ii interns/co-ops. internship positions are available for multiple "
               "locations, durations (3 to 6+ months), and year-round start dates (winter, spring, summer, fall).<br/>"
               "- are 18 years of age or older<br/>- are enrolled in a phd in engineering, technology, computer science, "
               "machine learning, robotics, operations research, statistics, mathematics or equivalent quantitative field"
               "<br/>- experience programming in python, c++, or similar language")


def test_degree_only_reads_phd_and_masters_requirements():
    cases = {AMZN_AS2_JD: "phd",
             "Currently enrolled in a PhD program in CS.": "phd", "PhD candidate in machine learning.": "phd",
             "Doctoral candidates in statistics.": "phd", "Current Ph.D. students in robotics.": "phd",
             "Doctoral candidates who hold a Bachelor's degree in CS.": "phd",      # a credential, not undergrads
             "Pursuing a PhD; must have completed a bachelor's degree in math.": "phd",
             "Master's students only.": "masters", "Currently pursuing a Master’s degree in CS.": "masters",
             "Currently pursuing a Master's or PhD in CS.": "masters",
             "Currently enrolled in a full-time PhD program.": "phd", "Enrolled in an accredited PhD program.": "phd",
             "Currently in a PhD program.": "phd", "Currently enrolled in a graduate (MS/PhD) program.": "phd",
             "Currently enrolled in a full-time master's program.": "masters",
             "Work with senior and staff engineers. Currently enrolled in a PhD program.": "phd",
             # undergraduates welcome, or the PhD line points elsewhere: kept
             "Open to BS/MS/PhD students in CS.": None, "Pursuing a Bachelor's, Master's, or PhD in CS.": None,
             "Undergraduate and PhD students are welcome.": None, "Pursuing a B.S. in Computer Science.": None,
             "Rising sophomores and juniors, MS students welcome.": None,
             "Graduating in 2029. PhD students should apply to our PhD Research Intern posting instead.": None,
             "PhD students are not eligible for this role.": None,
             "Our team includes PhD researchers and engineers.": None, "": None,
             # review 2026-12-08: more ways a JD takes undergraduates
             "Open to juniors, seniors, and PhD students.": None, "College students and PhD candidates.": None,
             "Currently pursuing a B.A. or Ph.D.": None, "Penultimate-year students or PhD students.": None,
             "Rising junior or senior, or pursuing a master's degree.": None,
             "Class of 2029 students and MS candidates.": None, "Pursuing a BS or PhD in CS.": None,
             "Graduating Dec 2028 to Jun 2029. Masters students in a one-year program may apply.": None,
             "You have a bachelor's in progress, or you are pursuing a PhD.": None}
    for text, want in cases.items():
        assert w._degree_only(text) == want, text[:60]


def test_phd_only_jd_drops_amazon_robotics_as2_in_every_path(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    u = "https://amazon.jobs/en/jobs/10604778/2027-applied-science-internship-robotics-united-states"
    calls = _fake_jd(monkeypatch, {u: {"status": "ok", "text": AMZN_AS2_JD, "loc": "North Reading, Massachusetts, USA"}})
    job = lambda: {"title": "Robotics Applied Scientist 2 Intern - Robotics", "company": "Amazon",  # noqa: E731
                   "location": "Seattle, WA", "url": u, "content": "", "terms": "fall 2027"}
    assert w.is_relevant(job(), FILTERS) and w._is_target_cycle(job(), FILTERS)   # the title alone passes
    w.DROP_COUNTS.clear()
    state = {}
    kept, dropped = w._verify_with_jd([job()], FILTERS, state=state)
    assert kept == [] and dropped[0]["_cycle_why"] == "phd-only" and w.DROP_COUNTS["jd-degree:phd-only"] == 1
    assert state["jd::amazon:10604778"]["deg"] == "phd"
    kept, dropped = w._verify_with_jd([job()], FILTERS, state=state)           # cached verdict, no refetch
    assert len(calls) == 1 and kept == [] and len(dropped) == 1
    # a board role that came with its description is checked without a fetch
    gh = {"title": "Quantitative Researcher Intern", "company": "Citadel", "url": "https://job-boards.greenhouse.io/citadel/jobs/1",
          "content": "<p>Summer 2028.</p><p>Currently enrolled in a PhD program in mathematics.</p>"}
    ok = dict(gh, url="https://job-boards.greenhouse.io/citadel/jobs/2",
              content="<p>Summer 2028.</p><p>Pursuing a Bachelor's, Master's or PhD in mathematics.</p>")
    kept, dropped = w._verify_with_jd([gh, ok], FILTERS, state=state)
    assert kept == [ok] and dropped == [gh] and gh["_cycle_why"] == "phd-only" and len(calls) == 1
    # a JD cached before the degree check existed is read once more
    state["jd::amazon:10604778"].pop("deg")
    w._JD_TRIED.clear()
    w._verify_with_jd([job()], FILTERS, state=state)
    assert len(calls) == 2 and state["jd::amazon:10604778"]["deg"] == "phd"
    # run_alerts (its JD read is cached by now): recorded as dropped, never pushed or emailed
    st = dict(state, **{"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}})
    w.run_alerts({"alerts": {"max_per_run": 6}, "firms": []}, FILTERS, st, roles=[dict(job(), _cycle="dated")])
    assert pushed == [] and emails == [] and st["alert::role::amazon:10604778"]["dropped"] == "phd-only"


def test_jd_record_from_before_the_degree_check_is_reread_never_marked_clean_unread(monkeypatch):
    u = "https://amazon.jobs/en/jobs/10604778/2027-applied-science-internship-robotics-united-states"
    table = {u: {"status": "retry", "text": "", "loc": ""}}
    calls = _fake_jd(monkeypatch, table)
    old = {"d": dt.date.today().isoformat(), "t": "fall 2027", "loc": "Seattle"}          # no "deg": pre-check record
    job = lambda: {"title": "Robotics Applied Scientist 2 Intern - Robotics", "company": "Amazon",  # noqa: E731
                   "location": "Seattle, WA", "url": u, "content": ""}
    state = {"jd::amazon:10604778": dict(old)}
    j = job()
    kept, _ = w._verify_with_jd([j], FILTERS, state=state)
    assert len(calls) == 1 and kept == [j] and not j.get("_jd_pending")    # old verdict used this run
    assert state["jd::amazon:10604778"] == old                              # transient miss: still no "deg"
    j = job()
    kept, _ = w._verify_with_jd([j], FILTERS, state=state, budget=0)        # over budget: same, nothing pending
    assert kept == [j] and not j.get("_jd_pending") and len(calls) == 1
    table[u] = {"status": "ok", "text": AMZN_AS2_JD, "loc": "North Reading, Massachusetts, USA"}
    w._JD_TRIED.clear()                                                    # next run: readable, learns the degree
    kept, dropped = w._verify_with_jd([job()], FILTERS, state=state)
    assert kept == [] and dropped[0]["_cycle_why"] == "phd-only" and state["jd::amazon:10604778"]["deg"] == "phd"
    # a posting that is gone settles with no degree verdict (moot)
    state = {"jd::amazon:10604778": dict(old)}
    table[u] = {"status": "gone", "text": "", "loc": ""}
    w._JD_TRIED.clear()
    w._verify_with_jd([job()], FILTERS, state=state)
    assert state["jd::amazon:10604778"]["deg"] == ""
    # the sweep takes a fast-poll record that knows the degree over its own that doesn't
    local = {"jd::a": dict(old), "jd::b": dict(old, deg="")}
    w.merge_remote_alert_state(local, remote={"jd::a": dict(old, deg="phd"), "jd::b": dict(old, deg="phd")})
    assert local["jd::a"]["deg"] == "phd" and local["jd::b"]["deg"] == ""


def test_discord_survives_odd_429_bodies_and_retries_5xx(monkeypatch, capsys):
    monkeypatch.setattr(w, "DRY_RUN", False)
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    monkeypatch.setenv("DISCORD_WEBHOOK", "https://discord.com/api/webhooks/1/s3cr3t")
    seq = []

    class R:
        def __init__(self, code, body):
            self.status_code, self.body = code, body
        def json(self):
            if isinstance(self.body, Exception):
                raise self.body
            return self.body
    for script, want, n in (([R(429, {"retry_after": None}), R(429, ["x"]), R(204, None)], True, 3),
                            ([R(503, None), R(502, ValueError("not json")), R(204, None)], True, 3),
                            ([R(500, None)] * 3, False, 3), ([R(400, None)], False, 1)):
        it = iter(script)
        seq.clear()
        monkeypatch.setattr(w.requests, "post", lambda url, **k: seq.append(1) or next(it))
        assert w.send_discord(w.discord_payload("OPEN: x")) is want and len(seq) == n
    assert "s3cr3t" not in capsys.readouterr().out

# alert channel check marker (2026-12-09): commits tagged [ntfy-check] send a test push, a test text and a test Discord message


# ---------------- technical roles pass (2026-12-08) ----------------
# The user: "anything technical: SWE, big tech, ML, CV, quant dev, quant
# research, quant trading... researcher/scientist roles are fine if they only
# need a bachelor's". Each title must survive every role gate at a top firm in
# a target cycle: is_relevant (intern word, business, non-CS, domain, exclude),
# top firm, US, target cycle.
TECHNICAL_TITLES = [
    "Data Scientist Intern", "Data Engineer Intern", "Data Science Intern",
    "Quantitative Analyst Intern", "Quantitative Strategist Intern", "Strats Analyst Intern", "Strats Intern",
    "Desk Strategist Intern", "Trading Strategist Intern", "Summer Analyst - Strats",
    "Applied Scientist Intern", "Research Engineer Intern", "Research Scientist Intern",
    "Machine Learning Engineer Intern", "AI Engineer Intern", "Applied AI Engineer Intern",
    "Site Reliability Engineering Intern", "Site Reliability Engineer Intern", "Infrastructure Engineering Intern",
    "Platform Engineering Intern", "Security Engineering Intern", "Security Engineer Intern",
    "Trading Systems Developer Intern", "Execution Developer Intern", "Low-latency Developer Intern",
    "Low Latency Developer Intern", "Low-Latency Software Engineer Intern", "Low Latency C++ Intern",
    "Production Engineer Intern", "Member of Technical Staff Intern",
    "Technology Analyst Intern", "Tech Analyst Intern",
    "Forward Deployed Engineer Intern", "Forward Deployed Engineer, Internship",
    "Forward Deployed Software Engineer - Internship",
    "Quantitative Developer Intern", "Quant Developer Intern", "Quant Researcher Intern", "Quantitative Researcher Intern",
]


def _gates(title, company="Citadel", location="New York, NY", content="<p>Summer 2028 internship in New York.</p>"):
    job = {"title": title, "company": company, "location": location, "content": content}
    return (w.is_relevant(dict(job), FILTERS) is True and w._is_top_firm(company)
            and w._is_us_location(location) and w._is_target_cycle(job, FILTERS))


@pytest.mark.parametrize("title", TECHNICAL_TITLES)
def test_technical_title_passes_every_gate_at_top_firms(title):
    for comp in ("Jane Street", "Citadel Securities", "Google", "OpenAI"):
        w.DROP_COUNTS.clear()
        assert _gates(title, comp), (title, comp, dict(w.DROP_COUNTS))


def test_newly_passing_titles_are_the_ones_that_used_to_drop():
    # before 2026-12-08 these dropped as no-domain-match / no-intern-word
    for t in ("Strats Analyst Intern", "Desk Strategist Intern", "Summer Analyst - Strats", "Technology Analyst Intern",
              "Tech Analyst Intern", "Forward Deployed Engineer Intern", "Low Latency C++ Intern",
              "Production Engineer Intern", "Member of Technical Staff Intern"):
        assert _gates(t), t
    for word in ("strats", "desk strat", "technology analyst", "tech analyst", "forward deployed", "low latency",
                 "production engineer", "technical staff"):
        assert word in FILTERS["title_require_any"], word
    assert "summer analyst" in FILTERS["title_keywords"]
    assert "strategist" not in FILTERS["title_require_any"]   # bare: lets Growth / Ads / Portfolio Strategist in


NON_TECHNICAL_TITLES = {
    # non-technical strategists at big tech / quant firms (review 2026-12-08)
    "Strategist Intern": "no-domain-match", "Growth Strategist Intern": "no-domain-match",
    "Ads Strategist Intern": "no-domain-match", "Portfolio Strategist Intern": "no-domain-match",
    "Client Strategist Intern": "no-domain-match", "Account Strategist Intern": "no-domain-match",
    "Content Strategist Intern": "no-domain-match", "Partner Strategist Intern": "no-domain-match",
    "Deployment Strategist, Internship - US Government": "no-domain-match",
    "Marketing Strategist Intern": "no-domain-match",
    "HR Technology Analyst Intern": "business:hr technology analyst",
    "Forward Deployed Engineer": "no-intern-word",                              # full-time
    "Strats Analyst": "no-intern-word", "Summer Analyst": "no-domain-match",
    "Investment Banking Summer Analyst": "business:investment banking",
    "Sales Intern": "business:sales", "Recruiting Coordinator Intern": "no-domain-match",
}


@pytest.mark.parametrize("title", sorted(NON_TECHNICAL_TITLES))
def test_non_technical_title_drops_and_is_logged(title):
    for comp in ("Google", "Citadel"):
        w.DROP_COUNTS.clear()
        assert not _gates(title, comp), (title, comp)
        assert w.DROP_COUNTS.get(NON_TECHNICAL_TITLES[title]) == 1, (title, dict(w.DROP_COUNTS))   # never silent


def test_strategist_titles_with_a_technical_word_still_pass():
    for t in ("Quantitative Investment Strategist Intern", "Trading Strategist Intern", "Desk Strats Intern"):
        assert _gates(t), t


def test_scientist_roles_pass_for_bachelors_phd_only_jd_drops():
    for t in ("Applied Scientist Intern", "Research Scientist Intern", "Research Engineer Intern"):
        assert _gates(t, "Amazon"), t
    assert w._degree_only("Currently pursuing a Bachelor's, Master's or PhD in CS. Summer 2028.") is None
    assert w._degree_only("Currently enrolled in a PhD program in machine learning.") == "phd"


# ---------------- ranking what the user sees (2026-12-08) ----------------
def test_firm_tier_location_and_cycle_ranks():
    tiers = {"Jane Street": 0, "janestreet": 0, "Citadel Securities": 0, "Quant: Hudson River Trading": 0,
             "Jump Trading": 0, "Two Sigma": 0, "D. E. Shaw": 0, "SIG": 0, "Optiver (US)": 0, "IMC": 0,
             "Five Rings": 0, "Tower Research": 0, "XTX Markets": 0,
             "DRW": 1, "Point72": 1, "Akuna Capital": 1, "Walleye Capital": 1, "The Voleon Group": 1,
             "Google DeepMind": 2, "Meta": 2, "OpenAI": 2, "Anthropic": 2, "NVIDIA": 2, "Apple": 2,
             "Microsoft": 2, "Amazon (AWS / Robotics / all)": 2, "Stripe": 2, "Palantir": 3,
             "Databricks": 3, "Coinbase": 3, "Acme Robotics": 3, "": 3}
    for comp, want in tiers.items():
        assert w.firm_tier(comp) == want, comp
    locs = {"New York, NY": 0, "Chicago, IL; New York": 0, "NYC": 0, "Chicago, IL": 1, "San Francisco, CA": 1,
            "Mountain View, CA": 1, "Seattle, WA": 1, "Redmond, WA": 1, "Boston, MA": 1, "Cambridge, MA": 1,
            "London, UK": 1, "Austin, TX": 2, "Bala Cynwyd, PA": 2, "": 2, None: 2}
    for loc, want in locs.items():
        assert w.loc_rank(loc) == want, loc
    cyc = lambda kind, term: w.cycle_rank({"_cycle": kind, "_term": term})   # noqa: E731
    # 2026-12-09: Winter / Spring 2028 above Fall 2028; Fall 2027 (and a co-op's bare 2027) below
    # off-cycle with no year; no year last
    assert [cyc("dated", "Summer 2028"), cyc("dated", "2028"), cyc("dated", "Spring 2028"), cyc("dated", "Winter 2028"),
            cyc("dated", "Fall 2028"), cyc("dated", None), cyc("offcycle", None), cyc("dated", "Fall 2027"),
            cyc("dated", "2027"), cyc("undated", None)] == [0, 1, 2, 2, 3, 3, 4, 5, 5, 6]


def test_alert_priority_orders_new_then_tier_then_location_then_cycle():
    def j(comp, loc, term, kind="dated"):
        return {"company": comp, "location": loc, "_term": term, "_cycle": kind, "title": f"{comp} {loc} {term}"}
    items = [
        (j("Acme", "Austin, TX", "Summer 2028"), True),
        (j("Jane Street", "New York, NY", "Summer 2028"), False),       # best firm, but not new
        (j("Google", "New York, NY", "Summer 2028"), True),
        (j("DRW", "Chicago, IL", "Summer 2028"), True),
        (j("Citadel", "Chicago, IL", "Summer 2028"), True),
        (j("Citadel", "New York, NY", "Fall 2027"), True),
        (j("Citadel", "New York, NY", "Summer 2028"), True),
        (j("Citadel", "Miami, FL", "Summer 2028"), True),
    ]
    order = [x["title"] for x, new in sorted(items, key=lambda t: w.alert_priority(t[0], t[1]))]
    # tier first, then location; Fall 2027 only sinks behind a 2028 term in the same city (2026-12-09, revised)
    assert order == ["Citadel New York, NY Summer 2028", "Citadel New York, NY Fall 2027", "Citadel Chicago, IL Summer 2028",
                     "Citadel Miami, FL Summer 2028", "DRW Chicago, IL Summer 2028", "Google New York, NY Summer 2028",
                     "Acme Austin, TX Summer 2028", "Jane Street New York, NY Summer 2028"]


def test_run_alerts_pushes_emails_and_discord_follow_the_priority(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    sent_discord = []
    monkeypatch.setattr(w, "_discord_alerts", lambda send, rest=(): sent_discord.extend(it[1] for it in send))
    cfg = {"alerts": {"max_per_run": 3}, "firms": []}
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}}
    role = lambda n, comp, title, loc: {"title": title, "company": comp, "location": loc, "content": "x",  # noqa: E731
                                        "url": f"https://example.com/{n}", "_cycle": "dated",
                                        "_term": title.rsplit(", ", 1)[1]}   # set by the cycle gate upstream
    roles = [role(1, "Databricks", "Software Engineer Intern, Summer 2028", "San Francisco, CA"),
             role(2, "Google", "Software Engineer Intern, Summer 2028", "New York, NY"),
             role(3, "DRW", "Quant Research Intern, Summer 2028", "Chicago, IL"),
             role(4, "Jane Street", "Quant Trader Intern, Fall 2027", "New York, NY"),
             role(5, "Jane Street", "Quant Trader Intern, Summer 2028", "London, UK; New York, NY"),
             role(6, "Citadel", "SWE Intern, Summer 2028", "Chicago, IL")]
    w.run_alerts(cfg, FILTERS, state, roles=roles)
    links, _ = _email_links(emails[0])
    # Jane Street's Fall 2027 NYC role ranks before Citadel's Summer 2028 Chicago one (NYC first; 2026-12-09, revised)
    want = ["https://example.com/5", "https://example.com/4", "https://example.com/6",
            "https://example.com/3", "https://example.com/2", "https://example.com/1"]
    assert links[:-1] == want                                       # email: best first
    assert emails[0]["Subject"].startswith("[Watcher] OPEN: Jane Street Quant Trader Intern, Summer 2028")
    # the top 3 get their own push; the batch goes first and the best push last,
    # so it sits on top of the phone's notification list
    assert pushed[0][0] == "+3 more opportunities"
    assert [u for _, u in pushed[1:]] == list(reversed(want[:3]))
    assert sent_discord[0] == "OPEN: Jane Street Quant Trader Intern, Summer 2028"   # Discord reads top-down


def test_open_roles_open_since_marks_old_rows_and_lists_new_first(tmp_path):
    today = dt.date.today()
    ago = lambda d: (today - dt.timedelta(days=d)).isoformat()   # noqa: E731
    role = lambda n, comp, title, loc: {"title": title, "company": comp, "location": loc,  # noqa: E731
                                        "url": f"https://job-boards.greenhouse.io/x/jobs/{n}"}
    roles = [role(1, "Jane Street", "Quant Trader Intern - Summer 2028", "New York, NY"),
             role(2, "Google", "Software Engineer Intern - Summer 2028", "New York, NY"),
             role(3, "Citadel", "Software Engineer Intern - Summer 2028", "Chicago, IL"),
             role(4, "Citadel", "Software Engineer Intern - Summer 2028", "New York, NY"),   # same role, 2nd city
             role(5, "DRW", "Quant Research Intern - Fall 2027", "Chicago, IL"),
             role(6, "Two Sigma", "Quant Research Intern - Summer 2028", "New York, NY")]
    state = {"alert::role::greenhouse:1": {"seen": ago(5)}, "alert::role::greenhouse:2": {"seen": ago(0)},
             "alert::role::greenhouse:3": {"seen": ago(9)}, "alert::role::greenhouse:4": {"seen": ago(1)},
             # recorded by a silent baseline yesterday: already open then, never "new"
             "alert::role::greenhouse:6": {"seen": ago(1), "baseline": True}}
    # role 5 has no record yet: first seen this run
    out = tmp_path / "OPEN_ROLES.md"
    assert w.write_open_roles(roles, FILTERS, [], [], path=str(out), state=state)
    rows = [ln for ln in out.read_text().splitlines() if ln.startswith("| ") and "](" in ln]
    firms = [r.split(" | ")[0].strip("| ") for r in rows]
    # new (DRW tier 1, Google tier 2) first; then the old tier-1 NYC rows, by name
    assert firms == ["DRW", "Google", "Citadel", "Jane Street", "Two Sigma"]
    assert f"{today.isoformat()} **new**" in rows[0] and f"{ago(0)} **new**" in rows[1]
    citadel = rows[2]                       # two cities, one row, oldest date wins, linked (NYC) city first
    assert "| New York, NY · Chicago, IL |" in citadel and f"{ago(9)} (open 9d)" in citadel
    assert "greenhouse.io/x/jobs/4)" in citadel
    assert f"{ago(5)} (open 5d)" in rows[3]
    assert "| Summer 2028 |" in rows[3] and "| Fall 2027 |" in rows[0]
    assert rows[4].endswith(f"| by {ago(1)} |") and "new" not in rows[4]
    assert w._since_cell((ago(4), True), today) == f"by {ago(4)} (open 4d+)"


def test_program_alert_records_carry_a_first_seen_date(monkeypatch):
    prog = {"company": "Jane Street", "title": "NY FTTP 2027", "location": "New York",
            "url": "https://job-boards.greenhouse.io/jshiddenevents/jobs/9", "_board": "b"}
    pushed, emails = _alert_env(monkeypatch, progs=[prog])
    state = {"alert::prog::https://old.example/1": {"title": "x", "url": "u"},
             "alertbase::boards::prog": {"ids": ["b"]}}
    monkeypatch.setattr(w, "_fresh_boards", lambda *a, **k: set())
    w.run_alerts({"alerts": {}, "firms": []}, FILTERS, state, roles=[])
    rec = state["alert::prog::" + prog["url"]]
    assert rec["seen"] == dt.date.today().isoformat()
    since = w.open_since([], state, dt.date.today(), [prog, {"url": "https://old.example/1"}])
    assert since[prog["url"]] == (dt.date.today().isoformat(), False) and since["https://old.example/1"] == ("", False)


def test_collapsed_row_ranks_on_every_city_not_the_three_shown():
    today = dt.date.today()
    cities = ["London, UK", "Austin, TX", "Denver, CO", "New York, NY", "Miami, FL"]
    roles = [{"title": "Software Engineer Intern - Summer 2028", "company": "Jane Street", "location": c,
              "url": f"https://job-boards.greenhouse.io/js/jobs/{i}"} for i, c in enumerate(cities)]
    roles.append({"title": "Software Engineer Intern - Summer 2028", "company": "Citadel", "location": "Chicago, IL",
                  "url": "https://job-boards.greenhouse.io/cit/jobs/9"})
    kept = w.open_roles_roles(roles, FILTERS)
    md = w.render_open_roles(kept, since={}, today=today)
    rows = [ln for ln in md.splitlines() if ln.startswith("| ") and "](" in ln]
    assert rows[0].startswith("| Jane Street |") and "| New York, NY · " in rows[0] and "+2 more" in rows[0]
    assert "jobs/3)" in rows[0]                                             # links the NYC posting
    assert w.render_open_roles(kept, since={w._role_key(roles[0]): "2026-12-01"}, today=today)   # plain ISO strings work


def test_due_reminder_is_never_batched_behind_new_roles(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    due = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    monkeypatch.setattr(w, "_load_opps", lambda: [{"id": "z", "name": "Zeta Hackathon", "deadline": due,
                                                    "type": "trading-competition", "url": "https://z.example", "location": "Online", "format": "online"}])
    cfg = {"alerts": {"max_per_run": 6}, "firms": []}
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"},
             "alert::opp::z": {"title": "Zeta Hackathon"}}
    roles = [{"title": f"Quant Trader Intern, Summer 2028 #{n}", "company": "Jane Street", "location": "New York, NY",
              "content": "x", "url": f"https://example.com/{n}", "_cycle": "dated", "_term": "Summer 2028"}
             for n in range(7)]
    w.run_alerts(cfg, FILTERS, state, roles=roles)
    individual = [t for t, _ in pushed if not t.startswith("+")]
    assert len(individual) == 6 and individual[-1] == "DUE tomorrow: Zeta Hackathon"   # sent last = top of the phone
    assert "alert::due3::z" in state                                        # recorded: fires once


# ---------------- 2026-12-09: grad year read as the term; PhD-only; preferences ----------------
# Pinterest "Software Engineer Intern, AI Enablement (USA)" (Greenhouse 8443043) was listed as 2028:
# its "2028" is a graduation year and its start dates are Summer 2027.
PINTEREST_JD = (
    "&lt;p&gt;We're looking for curious, collaborative interns to join our Software Engineering teams.&lt;/p&gt;"
    "&lt;p&gt;&lt;strong&gt;What we're looking for:&lt;/strong&gt;&lt;/p&gt;&lt;ul&gt;"
    "&lt;li&gt;Currently enrolled in a degree or education program working toward a Bachelor’s in Computer Science "
    "or a related technical field&lt;/li&gt;"
    "&lt;li&gt;On track to graduate with a Bachelor’s in Computer Science or a related technical field by June 2028&lt;/li&gt;"
    "&lt;li&gt;Ability to demonstrate an understanding of computer science fundamentals&lt;/li&gt;&lt;/ul&gt;"
    "&lt;p&gt;We offer 2 internship start dates:&lt;/p&gt;&lt;ul&gt;&lt;li&gt;May 17, 2027 - August 6, 2027&lt;/li&gt;"
    "&lt;li&gt;June 14, 2027 - September 3, 2027&lt;/li&gt;&lt;/ul&gt;"
    "&lt;p&gt;&lt;strong&gt;Relocation Statement:&lt;/strong&gt;&lt;/p&gt;&lt;ul&gt;&lt;li&gt;This position is remote "
    "and not eligible for relocation assistance.&lt;/li&gt;&lt;/ul&gt;")
PINTEREST_TITLE = "Software Engineer Intern, AI Enablement (USA)"


def test_pinterest_grad_by_june_2028_is_a_grad_window_not_the_term():
    body = w._plain(PINTEREST_JD)
    assert w._grad_windows(body)[0] == [((0, 0), (2028, 6))]          # "graduate with a Bachelor's ... by June 2028"
    assert w._start_terms(body) == [("summer", "2027")]               # both start dates are Summer 2027
    assert w._target_cycle({"title": PINTEREST_TITLE, "content": PINTEREST_JD}, FILTERS)[:2] == (None, "start-date")
    # even a tracker label can't save it: the JD's start dates name the term
    assert _cyc(PINTEREST_TITLE, PINTEREST_JD, terms="summer 2028") is None
    # without the start dates, the grad window (ends June 2028, nothing off-cycle) drops it
    no_dates = PINTEREST_JD.split("We offer 2")[0]
    assert w._target_cycle({"title": PINTEREST_TITLE, "content": no_dates}, FILTERS)[:2] == (None, "grad-window")
    # the cached JD digest gives the same verdict as the full JD
    assert w._target_cycle({"title": PINTEREST_TITLE, "content": w._jd_digest(PINTEREST_JD)}, FILTERS)[:2] == (None, "start-date")
    # and the gate drops it, logged
    w.DROP_COUNTS.clear()
    assert w._is_target_cycle({"title": PINTEREST_TITLE, "content": PINTEREST_JD}, FILTERS) is False
    assert w.DROP_COUNTS == {"not-target-cycle:start-date": 1}


def test_bare_year_in_a_degree_context_is_not_the_term():
    # before 2026-12-09 any bare "2028" in the body made a role "dated 2028"
    assert _cyc("Software Engineer Intern", "Candidates expecting to complete their degree in 2028.") == "undated"
    assert _cyc("Research Intern", "Expecting to attain a Ph.D. degree in December 2027, or anytime in 2028.") == "undated"
    assert _cyc("Software Engineer Intern", "This internship is for the 2028 season in New York.") == "dated"
    assert w._term_years("graduating in 2028. we hire for 2028 too") == {"2028"}


def test_start_dates_name_the_term():
    def cyc(content, title="Software Engineer Intern", terms=""):
        return w._target_cycle({"title": title, "content": content, "terms": terms}, FILTERS)
    assert cyc("Internship start dates: June 1, 2028 - August 21, 2028.")[::2] == ("dated", "Summer 2028")
    # Amazon: several periods; Summer 2028 is the one shown first when it is offered
    amzn = ("start dates for our internships in this posting include the following periods: 1. winter (starts "
            "january/february 2028) 2. summer (starts may/june 2028) 3. fall (starts august/september 2028) do you love data?")
    assert cyc(amzn)[::2] == ("dated", "Summer 2028")
    amzn27 = ("considered for summer 2027 internship roles. there may be additional openings that include the following "
              "periods: 1.winter 2027 (start january/february; end april/may) 2.fall 2027 (start august/september; end "
              "november/december) during the application process")
    assert cyc(amzn27)[::2] == ("dated", "Fall 2027")                 # the only target period it offers
    assert cyc(amzn27.replace("2.fall 2027 (start august/september; end november/december)", ""))[0] is None
    # a range's END date is not a start: June - September 2027 is a summer internship, not Fall 2027
    assert cyc("Program dates: June 1, 2027 - September 15, 2027.")[:2] == (None, "start-date")
    assert cyc("We are open to accepting interns who can start in summer 2027.", terms="Fall 2027")[:2] == (None, "start-date")
    # a full-time start date is not the internship's; the title still wins
    assert cyc("Return offers come with a full-time start date of July 2029.")[0] == "undated"
    assert cyc("Internship start date: May 2027.", title="Software Engineer Intern, Summer 2028")[::2] == ("dated", "Summer 2028")
    assert w._start_terms("start date: flexible; graduation date: may 2028") == []


def test_voleon_phd_only_research_intern_drops():
    voleon = ("<p>REQUIREMENTS</p><ul><li>Current graduate student in a quantitative discipline, expecting to attain a "
              "Ph.D. degree in December 2027, or anytime in 2028</li><li>Background in modern statistical methods and "
              "machine learning</li><li>Key contributions to multiple top tier publications</li></ul>")
    assert w._degree_only(voleon) == "phd"
    for t in ("Applicants should be expecting to receive a PhD in 2028.", "Currently completing a Ph.D. in statistics.",
              "Must be a current graduate student working on a doctorate or Ph.D. in physics.",
              "Expected to graduate with a PhD by June 2028."):
        assert w._degree_only(t) == "phd", t
    assert w._degree_only("Expected to complete a Master's degree in 2028.") == "masters"
    # undergraduates welcome: kept
    assert w._degree_only("Current undergraduate or graduate students expecting to attain a B.S., M.S. or Ph.D.") is None
    job = {"title": "Research Intern", "company": "The Voleon Group", "location": "Berkeley, CA",
           "url": "https://jobs.ashbyhq.com/voleon/e182a100-56cb-4949-9f33-3c26786b41d9", "content": voleon}
    w.DROP_COUNTS.clear()
    kept, dropped = w._verify_with_jd([job], FILTERS, state={})
    assert kept == [] and dropped[0]["_cycle_why"] == "phd-only" and w.DROP_COUNTS == {"jd-degree:phd-only": 1}


def test_jd_records_from_an_older_reader_are_read_again():
    today = dt.date.today()
    v1 = {"d": today.isoformat(), "t": "2028", "loc": "", "deg": ""}
    assert w._jd_settled(v1, today) is None and w._jd_pre_degree(v1)           # digest may hold a grad year
    v2 = dict(v1, v=w.JD_VERSION)
    assert w._jd_settled(v2, today) == v2 and not w._jd_pre_degree(v2)
    local = {"jd::a": dict(v1)}
    w.merge_remote_alert_state(local, remote={"jd::a": dict(v2, t="summer 2027")})
    assert local["jd::a"]["v"] == w.JD_VERSION
    w.merge_remote_alert_state(local, remote={"jd::a": dict(v1)})              # an older record never wins
    assert local["jd::a"]["v"] == w.JD_VERSION


def test_no_palantir_no_defense():
    hit = {"Palantir": "Palantir", "palantir": "Palantir", "andurilindustries": "Anduril",
           "Anduril Industries": "Anduril", "RTX (Raytheon)": "RTX / Raytheon", "Lockheed Martin": "Lockheed Martin",
           "Northrop Grumman": "Northrop Grumman", "L3Harris Technologies": "L3Harris", "Booz Allen Hamilton":
           "Booz Allen Hamilton", "SAIC": "SAIC", "Shield AI": "Shield AI", "shieldai": "Shield AI",
           "Saronic Technologies": "Saronic", "Epirus": "Epirus", "The MITRE Corporation": "MITRE",
           "General Dynamics Mission Systems": "General Dynamics", "BAE Systems": "BAE Systems",
           "Palantir American Tech Fellowship (Jan 2027 cohort, virtual)": "Palantir"}
    for comp, want in hit.items():
        assert w._excluded_company(comp, FILTERS) == want, comp
    for comp in ("Citadel", "Jane Street", "Mosaic", "Sierra Space", "Scale AI", "SpaceX", "Google", "Artx Labs",
                 "Mitred Inc", "", None):
        assert w._excluded_company(comp, FILTERS) is None, comp
    assert not w._is_top_firm("Palantir") and not w._is_top_firm("Anduril") and w.firm_tier("Palantir") == 3
    w.DROP_COUNTS.clear()
    job = {"title": "Software Engineer Intern - Summer 2028", "company": "Palantir", "location": "New York, NY",
           "content": "", "url": "https://jobs.lever.co/palantir/e0010393-c300-446f-bf67-fa2ef067f16f"}
    assert w.is_relevant(dict(job), FILTERS) is False
    assert w.open_roles_roles([dict(job), dict(job, company="Anduril", url="https://x/2")], FILTERS) == []
    assert w.DROP_COUNTS.get("excluded-company:Palantir") == 2 and w.DROP_COUNTS.get("excluded-company:Anduril") == 1
    # every config source for an excluded company is off; none of the enabled ones is one
    for f in CFG["firms"]:
        if f.get("enabled", True):
            assert not w._excluded_company(re.sub(r"^[^:]+:\s*", "", f["name"]), FILTERS), f["name"]
    opps = json.load(open(os.path.join(ROOT, "opportunities.json")))["opportunities"]
    for o in opps:
        if "palantir" in o["name"].lower():
            assert o["status"] == "dismissed" and o["dismissed_reason"] == "not interested (2026-12-09)"


def test_excluded_programs_and_opportunities_never_push(monkeypatch):
    progs = [{"company": "Palantir", "title": "Meritocracy Fellowship", "location": "New York, NY",
              "url": "https://jobs.lever.co/palantir/1", "_board": "b"}]
    monkeypatch.setattr(w, "_poll_boards", lambda boards, **k: [({"name": "Palantir"}, [dict(p) for p in progs])])
    assert w.sweep_firm_programs({"firms": [], "filters": FILTERS}) == []
    pushed, emails = _alert_env(monkeypatch)
    due = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    monkeypatch.setattr(w, "_load_opps", lambda: [
        {"id": "p1", "name": "Palantir Builders Fellowship", "deadline": due, "url": "https://p.example", "location": "NYC"},
        {"id": "z1", "name": "Zeta Quant Challenge", "type": "trading-competition", "url": "https://z.example", "location": "New York, NY"}])
    state = {"alert::opp::old": {"title": "x"}}
    w.run_alerts({"alerts": {}, "firms": []}, FILTERS, state, roles=[])
    assert [t for t, _ in pushed] == ["NEW: Zeta Quant Challenge"] and "alert::due1::p1" not in state


def test_fall_2027_pushes_at_tier1_anywhere_and_top_firms_in_hub_cities(monkeypatch):
    pushed, emails = _alert_env(monkeypatch)
    sent_discord = []
    monkeypatch.setattr(w, "_discord_alerts", lambda send, rest=(): sent_discord.extend(it[1] for it in list(send) + list(rest)))
    state = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"}}
    role = lambda n, comp, title, term, loc="New York, NY": {  # noqa: E731
        "title": title, "company": comp, "location": loc, "content": "x",
        "url": f"https://example.com/{n}", "_cycle": "dated", "_term": term}
    roles = [role(1, "Citadel", "Quant Research Intern, Fall 2027", "Fall 2027", "Miami, FL"),   # tier 1 anywhere: pushes
             role(2, "Amazon", "Software Engineer Intern", "Fall 2027", "Seattle, WA"),          # big tech, hub: pushes
             role(3, "DRW", "Quant Trader Co-op", "2027", "Chicago, IL"),                        # other quant, Chicago: pushes
             role(4, "Stripe", "Software Engineer Intern, Spring 2028", "Spring 2028"),          # pushes
             role(5, "Amazon", "SDE Intern", "Fall 2027", "Des Moines, IA"),                     # bad city: listed only
             role(6, "Google", "SWE Intern", "Fall 2027", "Irvine, CA")]                         # California: pushes
    w.run_alerts({"alerts": {"max_per_run": 6}, "firms": []}, FILTERS, state, roles=roles)
    assert sorted(u for _, u in pushed) == [f"https://example.com/{n}" for n in (1, 2, 3, 4, 6)]
    assert len(sent_discord) == 5 and len(emails) == 1
    assert state["alert::role::example.com/5"]["held"] == "fall-2027" and state["alert::role::example.com/5"]["f27v"] == w.F27_RULE
    w.run_alerts({"alerts": {"max_per_run": 6}, "firms": []}, FILTERS, state, roles=roles)   # recorded: never later
    assert len(pushed) == 5
    md = w.render_open_roles(w.open_roles_roles(roles, FILTERS), since={}, today=dt.date.today())
    assert "example.com/5)" in md                                              # still in OPEN_ROLES.md
    # a role held under the old rule (no f27v) is decided again, once
    state2 = {"alertbase::role::sweep": {"at": "2026-12-07"}, "alertbase::rolekey2::sweep": {"at": "2026-12-07"},
              "alert::role::example.com/2": {"title": "Amazon: SWE", "url": "https://example.com/2", "seen": "2026-12-09",
                                             "held": "fall-2027"}}
    pushed.clear()
    w.run_alerts({"alerts": {"max_per_run": 6}, "firms": []}, FILTERS, state2, roles=[roles[1]])
    assert [u for _, u in pushed] == ["https://example.com/2"] and "held" not in state2["alert::role::example.com/2"]
    # Fall 2027 no longer sinks within a tier: an NYC Fall 2027 role beats a Miami Spring 2028 one
    sp = {"company": "Citadel", "title": "SWE Intern", "location": "Miami, FL", "_cycle": "dated", "_term": "Spring 2028"}
    fa = dict(sp, location="New York, NY", _term="Fall 2027")
    assert w.alert_priority(fa) < w.alert_priority(sp)
    assert w.alert_priority(dict(sp, location="New York, NY")) < w.alert_priority(fa)       # same city: 2028 first
    assert not w.fall27_pushes({"company": "Amazon", "location": "Des Moines, IA"})
    assert w.fall27_pushes({"company": "Jane Street", "location": "Des Moines, IA"})
    assert w.fall27_pushes({"company": "Meta", "location": ""})


def test_programs_abroad_alert_last_and_batch_never_drop(monkeypatch):
    def prog(n, title, loc):
        return {"company": "Jane Street", "title": title, "location": loc, "url": f"https://gh/js/{n}", "_board": "b"}
    progs = [prog(1, "LDN SEE 2027 - Software Engineering", "London"), prog(2, "Portal Sydney 2027", "Sydney, Australia"),
             prog(3, "HKG FTTP March 2027", "Hong Kong"), prog(4, "NY FTTP 2027", "New York"),
             prog(5, "QT Connect 2027 - EU/UK", "New York")]
    pushed, emails = _alert_env(monkeypatch, progs=progs)
    discord = []
    monkeypatch.setattr(w, "_discord_alerts", lambda send, rest=(): discord.append(([it[3] for it in send], [it[3] for it in rest])))
    state = {"alert::prog::https://old/1": {"title": "x"}, "alertbase::boards::prog": {"ids": ["b"]}}
    monkeypatch.setattr(w, "_fresh_boards", lambda *a, **k: set())
    w.run_alerts({"alerts": {"max_per_run": 2}, "firms": []}, FILTERS, state, roles=[])
    send, rest = discord[0]
    assert send[0] == "https://gh/js/4"                                       # the US program leads
    assert set(send[1:] + rest) == {"https://gh/js/1", "https://gh/js/2", "https://gh/js/3", "https://gh/js/5"}
    assert len(rest) == 3 and pushed[0][0] == "+3 more opportunities"          # abroad batched, not dropped
    assert not any(state[f"alert::prog::https://gh/js/{n}"].get("held") for n in range(1, 6))
    assert len(_email_links(emails[0])[0]) == 6                               # all 5 + OPEN_ROLES.md
    assert w.intl_rank({"title": "QT Connect 2027 - EU/UK", "location": "New York"}) == 1
    assert w.intl_rank({"title": "QT Connect 2027 - US", "location": "New York"}) == 0
    assert w.intl_rank({"title": "Anthropic Fellows Program",
                        "location": "London, UK; Ontario, CAN; Remote-Friendly, United States; San Francisco, CA"}) == 0
    md = w.render_open_roles([], programs=progs, since={}, today=dt.date.today())
    rows = [ln for ln in md.splitlines() if ln.startswith("| Jane Street")]
    assert "NY FTTP 2027" in rows[0] and all("NY FTTP" not in r for r in rows[1:])


def test_liked_role_types_rank_first_within_a_firm():
    base = {"company": "Citadel", "location": "Chicago, IL", "_cycle": "dated", "_term": "Summer 2028"}
    ranked = sorted(["Data Engineer Intern", "Machine Learning Engineer Intern", "Trading Systems Developer Intern",
                     "Risk Technology Intern"], key=lambda t: w.alert_priority(dict(base, title=t)))
    assert ranked[-2:] == ["Data Engineer Intern", "Risk Technology Intern"]
    assert w.role_rank("Member of Technical Staff Intern") == 0 and w.role_rank("Forward Deployed Engineer Intern") == 0


def test_unconfirmed_entry_stays_listed_but_never_leads_the_digest():
    """2026-12-29: a program whose pages 404 led every digest subject for two weeks."""
    today = dt.date(2026, 12, 29)
    base = {"type": "trading-competition", "location": "New York, NY", "format": "in-person", "deadline": "2027-02-25",
            "travel": "Paid: airfare and hotel", "prizes": "$10,000", "pipeline": True}
    gone = dict(base, id="a", name="Gone Invitational", url="https://x/a", unconfirmed="page gone")
    live = {"id": "b", "name": "Live Comp", "url": "https://x/b", "type": "trading-competition",
            "location": "New York, NY", "format": "in-person", "deadline": "2027-02-25"}
    got = w._rank_candidates(today, FILTERS, [gone, live], [], [], [])
    assert [c["name"] for c in got] == ["Live Comp", "Gone Invitational"]
    assert "unconfirmed: page gone" in got[1]["why"]
    without = w._rank_candidates(today, FILTERS, [dict(gone, unconfirmed=None), live], [], [], [])
    assert without[0]["name"] == "Gone Invitational"


def test_digest_top_picks_skip_excluded_and_rank_programs_abroad_low():
    today = dt.date.today()
    progs = [{"company": "Palantir", "title": "Meritocracy Fellowship", "location": "New York, NY", "url": "u1"},
             {"company": "Jane Street", "title": "LDN INSIGHT 2027", "location": "London", "url": "u2"},
             {"company": "Jane Street", "title": "NY FTTP 2027", "location": "New York", "url": "u3"}]
    names = [c["name"] for c in w._rank_candidates(today, FILTERS, [], progs, [], [])]
    assert names == ["Jane Street: NY FTTP 2027", "Jane Street: LDN INSIGHT 2027"]


def test_start_dates_and_grad_windows_never_steal_a_real_2028_term():
    # independent review 2026-12-09: each of these was Summer 2028 / 2028 before and must stay so
    def cyc(content):
        return w._target_cycle({"title": "Software Engineer Intern", "company": "Stripe", "content": content}, FILTERS)
    # an application deadline after a start keyword is not a start date
    assert cyc("Our Summer 2028 internship program runs for 10 weeks and applications close October 15, 2027.")[::2] \
        == ("dated", "Summer 2028")
    assert cyc("Our 2028 internship program begins with a week of training and applications close January 15, 2027.")[::2] \
        == ("dated", "2028")
    # a target term as the JD's first season+year phrase beats a stray start date
    assert cyc("Summer 2028 internship. To be eligible you would start in your penultimate year in September 2027.")[::2] \
        == ("dated", "Summer 2028")
    # "graduate ... students ... join us in Summer 2028" is a term, not a grad window
    assert cyc("We are looking for graduate or undergraduate students in computer science, mathematics or a related "
               "quantitative field to join us in Summer 2028.")[::2] == ("dated", "Summer 2028")
    assert cyc("Recent graduates and current students in computer science are welcome to apply for roles in Summer 2028.")[::2] \
        == ("dated", "Summer 2028")
    # a degree word before the year, but the year is the internship's
    assert cyc("Currently pursuing a bachelor's degree and available for our 2028 internship program in New York")[::2] \
        == ("dated", "2028")


def test_fall_2027_hold_covers_undated_fall_titles_and_grad_window_roles():
    fall = w._target_cycle({"title": "Software Engineer Intern (Fall)", "content": ""}, FILTERS)
    job = {"title": "Software Engineer Intern (Fall)", "_cycle": fall[0], "_term": fall[2]}
    assert fall[0] == "offcycle" and w.fall27_rank(job, today=dt.date(2027, 3, 1)) == 1
    assert w.fall27_rank(job, today=dt.date(2027, 10, 1)) == 0                # by then an undated fall is Fall 2028
    assert w.fall27_rank(dict(job, title="Software Engineer Intern (Fall / Spring)"), today=dt.date(2027, 3, 1)) == 0
    gw = w._target_cycle({"title": "Software Engineer Co-op", "content":
                          "Fall 2027 co-op. Graduating between December 2028 and June 2029."}, FILTERS)
    assert gw == ("dated", "grad-window", "Fall 2027")                         # the term is named, so it is held below tier 1


def test_exclusion_does_not_hit_lookalikes_and_covers_campus_events(monkeypatch):
    for name in ("NVIDIA RTX AI Hackathon", "HumanTech Hackathon 2027", "Mosaic ML"):
        assert w._excluded_company(name, FILTERS) is None, name
    assert w._excluded_company("RTX", FILTERS) == "RTX / Raytheon"
    pushed, emails = _alert_env(monkeypatch)
    ev = lambda i, title: {"id": i, "title": title, "url": f"https://e/{i}", "company": "", "location": "Klaus"}  # noqa: E731
    monkeypatch.setattr(w, "digest_local_events", lambda *a, **k: [ev(1, "Lockheed Martin career fair"),
                                                                   ev(2, "Jane Street tech talk")])
    state = {"alert::gtev::old": {"title": "x"}}
    w.run_alerts({"alerts": {}, "firms": []}, FILTERS, state, roles=[])
    assert [t for t, _ in pushed] == ["Near you: Jane Street tech talk"]


# ---------------- save_state.py: key-level merge of concurrent state writes ----------------
def test_merge_state_three_way():
    import save_state as ss
    base = {"a": 1, "b": 1, "c": 1, "gone": 1, "alert::email_pending": [1]}
    # the alerts loop (theirs) committed meanwhile: new alert record, changed b, refilled pending
    theirs = {"a": 1, "b": 2, "c": 1, "gone": 1, "alert::role::x": {"pushed": 1}, "alert::email_pending": [1, 2]}
    # this run (ours): changed c, pruned "gone", added its own key, cleared the pending queue
    ours = {"a": 1, "b": 1, "c": 3, "mine": 1}
    m = ss.merge_state(base, ours, theirs, jd_rank=lambda r: 0)
    assert m["a"] == 1 and m["b"] == 2 and m["c"] == 3 and m["mine"] == 1
    assert "gone" not in m                       # our deletion of an untouched key holds
    assert m["alert::role::x"] == {"pushed": 1}  # their new record survives
    assert m["alert::email_pending"] == [1, 2]   # a change beats our deletion
    assert list(m)[:2] == ["a", "b"]             # their key order kept (small diffs)


def test_merge_state_conflicts():
    import save_state as ss
    rank = {"settled": 2, "raw": 0}
    jr = lambda r: rank.get(r, 0)  # noqa: E731
    base = {"k": 0, "jd::x": "raw", "jd::y": "raw", "del": 0}
    ours = {"k": 1, "jd::x": "raw2", "jd::y": "settled"}
    theirs = {"k": 2, "jd::x": "settled", "jd::y": "raw3", "del": 5}
    m = ss.merge_state(base, ours, theirs, jd_rank=jr)
    assert m["k"] == 1               # both changed: ours (finished later)
    assert m["jd::x"] == "settled"   # jd:: keeps the more settled verdict
    assert m["jd::y"] == "settled"
    assert m["del"] == 5             # their change beats our deletion
    assert ss.merge_state({}, {}, {}) == {}
    same = {"z": {"n": 1}}
    assert ss.merge_state(same, same, same) == same


def test_merge_state_stale_import_loses_to_newer_loop_record():
    # The sweep copied the loop's "held" record mid-run (merge_remote_alert_state);
    # the loop then pushed it. The copy must not revert the newer record.
    import save_state as ss
    base = {}
    imported = {"alert::role::r": {"held": "undated"}}
    ours = {"alert::role::r": {"held": "undated"}, "mine": 1}
    theirs = {"alert::role::r": {"pushed": 1, "emailed": "2026-12-12"}}
    m = ss.merge_state(base, ours, theirs, jd_rank=lambda r: 0, alert_base=imported)
    assert m["alert::role::r"] == {"pushed": 1, "emailed": "2026-12-12"} and m["mine"] == 1
    # a record the sweep itself changed after the import still wins
    ours2 = {"alert::role::r": {"pushed": 2}}
    m2 = ss.merge_state(base, ours2, theirs, jd_rank=lambda r: 0, alert_base=imported)
    assert m2["alert::role::r"] == {"pushed": 2}


def _git(cwd, *args):
    import subprocess
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _state_repos(tmp_path, initial):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    a = tmp_path / "a"
    _git(tmp_path, "clone", "-q", str(origin), str(a))
    _git(a, "checkout", "-q", "-B", "main")
    (a / "seen_jobs.json").write_text(json.dumps(initial))
    _git(a, "add", ".")
    _git(a, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    _git(a, "push", "-q", "origin", "main")
    b = tmp_path / "b"
    _git(tmp_path, "clone", "-q", str(origin), str(b))
    return a, b


def test_save_state_merges_a_concurrent_push(tmp_path, monkeypatch):
    import save_state as ss
    monkeypatch.setattr(ss.time, "sleep", lambda s: None)
    initial = {f"k{i}": i for i in range(200)}
    a, b = _state_repos(tmp_path, initial)
    (b / "seen_jobs.json").write_text(json.dumps(dict(initial, loop=1)))   # the loop, from the old base
    (a / "seen_jobs.json").write_text(json.dumps(dict(initial, k1="sweep")))
    monkeypatch.chdir(a)
    assert ss.save() == 0
    monkeypatch.chdir(b)
    assert ss.save() == 0
    _git(a, "pull", "-q", "origin", "main")
    final = json.loads((a / "seen_jobs.json").read_text())
    assert final["loop"] == 1 and final["k1"] == "sweep" and len(final) == 201


def test_save_state_refuses_unreadable_remote(tmp_path, monkeypatch):
    import save_state as ss
    monkeypatch.setattr(ss.time, "sleep", lambda s: None)
    initial = {f"k{i}": i for i in range(200)}
    a, b = _state_repos(tmp_path, initial)
    (a / "seen_jobs.json").write_text("{not json")   # a corrupt file lands on origin
    _git(a, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "corrupt")
    _git(a, "push", "-q", "origin", "main")
    (b / "seen_jobs.json").write_text(json.dumps(dict(initial, loop=1)))
    monkeypatch.chdir(b)
    assert ss.save() == 1                          # refused, nothing pushed
    assert json.loads((b / "seen_jobs.json").read_text())["loop"] == 1   # ours kept on disk
    assert _git(a, "log", "-1", "--format=%s").strip() == "corrupt"


def test_jd_failures_count_at_most_once_per_spacing(monkeypatch):
    # The alerts loop polls every ~10 min: an hour of ATS errors must not use
    # up JD_MAX_TRIES and push a role whose JD was never read (2026-12-12).
    u = "https://job-boards.greenhouse.io/citadel/jobs/10"
    _fake_jd(monkeypatch, {u: {"status": "retry", "text": "", "loc": ""}})
    state = {}
    for _ in range(12):                                   # 12 polls ~10 min apart
        w._JD_TRIED.clear()
        j = {"title": "SWE Intern", "company": "Citadel", "url": u, "content": ""}
        kept, _ = w._verify_with_jd([j], FILTERS, state=state)
        assert j.get("_jd_pending") and not j.get("_jd_unread")
    assert state["jd::greenhouse:10"]["fail"] == 1
    state["jd::greenhouse:10"]["ft"] -= w.JD_FAIL_SPACING
    w._JD_TRIED.clear()
    w._verify_with_jd([{"title": "SWE Intern", "company": "Citadel", "url": u, "content": ""}], FILTERS, state=state)
    assert state["jd::greenhouse:10"]["fail"] == 2


# ---------------- NEW_AT_TOP_FIRMS.md (gotcha #18: Explore HRT) ----------------
_HRT = {"name": "Quant: Hudson River Trading", "ats": "greenhouse", "token": "wehrtyou"}


def _gh(jid, title, posted="", loc="New York, NY", meta=""):
    return {"id": str(jid), "title": title, "location": loc, "content": "", "metadata": meta,
            "url": f"https://www.hudsonrivertrading.com/careers/job/?gh_jid={jid}", "posted": posted}


def test_new_at_top_first_poll_is_silent_except_recently_posted():
    today = dt.date(2026, 12, 13)
    state = {}
    polls = {w._board_id(_HRT): (_HRT, [_gh(1, "Accountant", "2026-11-01"), _gh(2, "Explore HRT", "2026-12-11"),
                                        _gh(3, "Software Engineer")])}
    firsts = w.update_seen7(state, polls, today)
    assert list(firsts.values()) == ["2026-12-11"]          # only the board-dated recent one
    rec = state["seen7::" + w._board_id(_HRT)]
    assert len(rec["base"].split()) == 2 and rec["n"] == 3


def test_new_at_top_never_new_twice_and_ages_out():
    bid = w._board_id(_HRT)
    state = {}
    jobs = [_gh(1, "Accountant"), _gh(2, "Trader")]
    w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 1))
    jobs2 = jobs + [_gh(3, "Odd Name Summit")]
    f = w.update_seen7(state, {bid: (_HRT, jobs2)}, dt.date(2026, 12, 2))
    assert sorted(f.values()) == ["2026-12-02"]
    snap = json.dumps(state, sort_keys=True)
    f = w.update_seen7(state, {bid: (_HRT, jobs2)}, dt.date(2026, 12, 3))
    assert list(f.values()) == ["2026-12-02"]               # same first-seen date, nothing rewritten
    assert json.dumps(state, sort_keys=True) == snap
    # a truncated poll (posting 3 missing), then it comes back: still not new again
    w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 4))
    f = w.update_seen7(state, {bid: (_HRT, jobs2)}, dt.date(2026, 12, 5))
    assert list(f.values()) == ["2026-12-02"]
    # 8+ days later it moves to base: no longer listed, and never new again
    f = w.update_seen7(state, {bid: (_HRT, jobs2)}, dt.date(2026, 12, 11))
    assert f == {}
    assert len(state["seen7::" + bid]["base"].split()) == 3 and state["seen7::" + bid]["new"] == {}
    # an empty poll changes nothing
    assert w.update_seen7(state, {bid: (_HRT, [])}, dt.date(2026, 12, 12)) == {}
    assert len(state["seen7::" + bid]["base"].split()) == 3


def test_new_at_top_compacts_full_list_boards_and_prunes_stale_ones():
    bid = w._board_id(_HRT)
    jobs = [_gh(i, f"Role {i}") for i in range(100)]
    live = " ".join(w._posting_hash(j) for j in jobs)
    gone = " ".join(f"{i:08x}" for i in range(400))
    state = {"seen7::" + bid: {"base": live + " " + gone, "new": {}, "n": 100, "at": "2026-12-01"},
             "seen7::greenhouse:gone": {"base": "", "new": {}, "n": 1, "at": "2026-08-01"}}
    assert w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 13)) == {}
    rec = state["seen7::" + bid]
    assert sorted(rec["base"].split()) == sorted(live.split()) and rec["new"] == {}   # long-gone hashes forgotten
    assert "seen7::greenhouse:gone" not in state


def test_new_at_top_never_compacts_a_paged_search_board():
    # Workday / Amazon / SIG return a capped, sliding window: a posting that
    # leaves it and comes back must still be known (review 2026-12-13: Snap, Uber)
    wd = {"name": "Big Tech: Snap Inc", "ats": "workday", "host": "x", "tenant": "snap", "site": "s"}
    bid = w._board_id(wd)
    mk = lambda i: {"title": f"Role {i}", "location": "", "url": f"https://snap.wd1.myworkdayjobs.com/s/job/r_{i}"}  # noqa: E731
    state = {}
    w.update_seen7(state, {bid: (wd, [mk(i) for i in range(60)])}, dt.date(2026, 12, 1))
    day = dt.date(2026, 12, 1)
    for k in range(1, 40):   # slide the window forward 4 postings a poll
        day += dt.timedelta(days=1)
        w.update_seen7(state, {bid: (wd, [mk(i) for i in range(4 * k, 4 * k + 60)])}, day)
    f = w.update_seen7(state, {bid: (wd, [mk(i) for i in range(60)])}, day + dt.timedelta(days=1))
    assert f == {}   # the original 60 are still known


def test_new_at_top_mass_unknown_is_silent_except_board_dated():
    bid = w._board_id(_HRT)
    state = {}
    w.update_seen7(state, {bid: (_HRT, [_gh(i, f"R{i}") for i in range(100)])}, dt.date(2026, 12, 1))
    # the next poll sees 400 more at once (truncated first poll / key change): silent
    jobs = [_gh(i, f"R{i}") for i in range(500)] + [_gh(9999, "Explore HRT", "2026-12-11")]
    f = w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 13))
    assert list(f.values()) == ["2026-12-11"]
    # a normal wave of new postings is not silenced
    jobs2 = jobs + [_gh(20000 + i, f"Intern {i}") for i in range(30)]
    f = w.update_seen7(state, {bid: (_HRT, jobs2)}, dt.date(2026, 12, 13))
    assert len(f) == 31


def test_new_at_top_window_is_seven_days():
    bid = w._board_id(_HRT)
    state = {}
    w.update_seen7(state, {bid: (_HRT, [_gh(1, "A")])}, dt.date(2026, 12, 1))
    jobs = [_gh(1, "A"), _gh(2, "B")]
    w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 2))
    assert w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 8)) != {}   # 7th day: listed
    assert w.update_seen7(state, {bid: (_HRT, jobs)}, dt.date(2026, 12, 9)) == {}   # 8th day: gone


def test_gate_verdict_is_quiet_and_names_the_reason():
    before = dict(w.DROP_COUNTS)
    j = _gh(9, "Citadel Odyssey")   # an oddly named program: no intern word, no program word
    assert w._gate_verdict(j, _HRT["name"], FILTERS) == "no-intern-word"
    assert w._gate_verdict(_gh(9, "Software Engineer Intern", loc="London, UK"), _HRT["name"], FILTERS) in ("non-US", "excluded-location")
    assert w.DROP_COUNTS == before and "_cycle" not in j


def test_posting_action_reads_alert_records():
    j = _gh(8447676, "Explore HRT")
    prog_key = "alert::prog::" + j["url"].lower()
    assert w.posting_action(j, _HRT, FILTERS, {prog_key: {"seen": "x"}}) == (True, "PUSHED as program")
    assert w.posting_action(j, _HRT, FILTERS, {prog_key: {"baseline": True}})[0] is False
    r = _gh(5, "Software Engineer Intern")
    rk = "alert::role::" + w._role_key(r)
    assert w.posting_action(r, _HRT, FILTERS, {rk: {"title": "x"}}) == (True, "PUSHED as role")
    assert "held" in w.posting_action(r, _HRT, FILTERS, {rk: {"held": "undated"}})[1]
    assert "grad-window" in w.posting_action(r, _HRT, FILTERS, {rk: {"dropped": "grad-window"}})[1]
    assert w.posting_action(j, _HRT, FILTERS, {}) == (False, "program title, not pushed yet")
    assert w.posting_action(_gh(6, "Citadel Odyssey"), _HRT, FILTERS, {}) == (False, "dropped: no-intern-word")


def test_new_at_top_render_marks_pushed_and_caps_senior(tmp_path):
    bid = w._board_id(_HRT)
    jobs = [_gh(1, "Explore HRT"), _gh(2, "Senior Software Engineer"), _gh(3, "Software Engineer Intern")]
    state = {"seen7::" + bid: {"base": "", "new": {w._posting_hash(j): "2026-12-12" for j in jobs}, "n": 3, "at": "2026-12-12"},
             "alert::role::" + w._role_key(jobs[2]): {"title": "t"}}
    cfg = {"firms": [_HRT], "filters": FILTERS}
    out = tmp_path / "NEW_AT_TOP_FIRMS.md"
    assert w.write_new_at_top(state, FILTERS, cfg, path=str(out), polls={bid: (_HRT, jobs)}, today=dt.date(2026, 12, 13))
    text = out.read_text()
    todo, done = text.split("## Already pushed")
    assert "Explore HRT" in todo and "Senior Software Engineer" in todo and "Software Engineer Intern" in done
    assert "PUSHED as role" in done and "Boards not polled" not in text
    # stamp-only change: not rewritten
    assert not w.write_new_at_top(state, FILTERS, cfg, path=str(out), polls={bid: (_HRT, jobs)}, today=dt.date(2026, 12, 13))
    # over the cap, obvious senior titles are left out (and counted); student words keep a row
    rows = [{"date": "2026-12-12", "firm": "HRT", "title": t, "location": "", "url": "", "labels": "",
             "pushed": False, "action": "dropped: no-intern-word"}
            for t in ["Senior Trader", "Staff Engineer", "Senior Campus Program Lead", "Explore HRT"]]
    body = w.render_new_at_top(rows, "now", cap=2)
    assert "Senior Trader" not in body and "Staff Engineer" not in body
    assert "Senior Campus Program Lead" in body and "Explore HRT" in body and "2 obvious senior" in body
    # a board that was expected but not polled is named
    cfg2 = {"firms": [_HRT, {"name": "Quant: Jane Street", "ats": "greenhouse", "token": "janestreet"}]}
    out2 = tmp_path / "b.md"
    w.write_new_at_top(dict(state), FILTERS, cfg2, path=str(out2), polls={bid: (_HRT, jobs)}, today=dt.date(2026, 12, 13))
    assert "Boards not polled this run" in out2.read_text() and "Jane Street" in out2.read_text()
    # a newline in a title stays on one table line
    body = w.render_new_at_top([dict(rows[0], title="Explore\nHRT")], "now")
    assert "| [Explore HRT]" in body or "| Explore HRT |" in body
    # hard cap: oldest rows go, counted
    many = [dict(rows[3], title=f"Thing {i}", date=f"2026-12-{10 + i % 3}") for i in range(10)]
    body = w.render_new_at_top(many, "now", cap=100, hard_cap=6)
    assert body.count("| 2026-12-1") == 6 and "4 oldest row(s) left out" in body and "| 2026-12-10 |" not in body


def test_new_at_top_carries_rows_of_a_board_that_failed(tmp_path):
    js = {"name": "Quant: Jane Street", "ats": "greenhouse", "token": "janestreet"}
    bid, jbid = w._board_id(_HRT), w._board_id(js)
    jobs = [_gh(1, "Explore HRT")]
    jsjob = {"title": "Jane Street Odd Seminar", "location": "NYC", "content": "",
             "url": "https://job-boards.greenhouse.io/janestreet/jobs/77"}
    today = dt.date(2026, 12, 13)
    state = {"seen7::" + bid: {"base": "", "new": {w._posting_hash(jobs[0]): "2026-12-12"}, "n": 1, "at": "x"},
             "seen7::" + jbid: {"base": "", "new": {w._posting_hash(jsjob): "2026-12-11"}, "n": 1, "at": "x"}}
    cfg = {"firms": [_HRT, js]}
    out = tmp_path / "n.md"
    w.write_new_at_top(state, FILTERS, cfg, path=str(out), polls={bid: (_HRT, jobs), jbid: (js, [jsjob])}, today=today)
    full = out.read_text()
    assert "Jane Street Odd Seminar" in full
    # Jane Street fails next run: its row is carried over verbatim, nothing else changes
    w.write_new_at_top(state, FILTERS, cfg, path=str(out), polls={bid: (_HRT, jobs)}, today=today)
    text = out.read_text()
    assert "Jane Street Odd Seminar" in text and "Boards not polled this run" in text and "Quant: Jane Street." in text
    rows = lambda t: [ln for ln in t.splitlines() if ln.startswith("| 20")]  # noqa: E731
    assert rows(text) == rows(full)
    # outside the window it is not carried
    later = today + dt.timedelta(days=6)
    w.write_new_at_top(state, FILTERS, cfg, path=str(out), polls={bid: (_HRT, jobs)}, today=later)
    assert "Jane Street Odd Seminar" not in out.read_text()


def test_new_at_top_tracks_only_firm_boards():
    assert w._new_top_board(_HRT)
    assert not w._new_top_board({"name": "Simplify 2027", "ats": "github_json"})
    assert not w._new_top_board({"name": "OpenQuant", "ats": "openquant"})
    assert not w._new_top_board({"name": "Quant: Some Unknown Shop", "ats": "greenhouse", "token": "x"})


def test_merge_state_unions_seen7_records():
    import save_state as ss
    base = {"seen7::b": {"base": "a", "new": {}, "n": 1, "at": "2026-12-01"}}
    ours = {"seen7::b": {"base": "a", "new": {"x": "2026-12-03"}, "n": 2, "at": "2026-12-03"}}
    theirs = {"seen7::b": {"base": "a", "new": {"x": "2026-12-02", "y": "2026-12-02"}, "n": 3, "at": "2026-12-02"}}
    m = ss.merge_state(base, ours, theirs, jd_rank=lambda r: 0)["seen7::b"]
    assert m["new"] == {"x": "2026-12-02", "y": "2026-12-02"} and m["n"] == 3 and m["at"] == "2026-12-03"
    assert "NEW_AT_TOP_FIRMS.md" in ss.RENDERS


def test_firm_program_never_hidden_by_whereabouts():
    # 2026-12-14: DRW's Chicago Discover programs (Apr 2027, travel paid) were
    # silently hidden because the whereabouts said Madrid for those dates.
    f = {"whereabouts": [{"from": "2027-01-20", "to": "2027-05-20", "region": "europe",
                          "label": "Madrid", "local": "madrid"}]}
    prog = {"type": "firm-program", "format": "in-person", "location": "Chicago, IL",
            "event_date": "2027-04-05", "deadline": "2027-01-22"}
    assert not w._hidden_season(prog, f)
    assert not w._hidden_season({**prog, "type": "fellowship", "pipeline": True}, f)
    comp = {**prog, "type": "trading-competition"}
    assert w._hidden_season(comp, f)


def test_opp_state_past_deadline_is_expired_even_with_future_event():
    # 2026-12-23: Palantir ATF (deadline Dec 11, event Jan 13) showed as "closes in -12d".
    import datetime as dt
    today = dt.date(2026, 12, 23)
    assert w._opp_state({"deadline": "2026-12-11", "event_date": "2027-01-13"}, today) == ("expired", None)
    assert w._opp_state({"deadline": "2027-01-02"}, today) == ("closing", 10)
    assert w._opp_state({"event_date": "2027-03-01"}, today) == ("open", None)


# ---------------- 2026-12-26 audit: ways a real opening stayed silent ----------------
def _aged(rec, days):
    d = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return dict(rec, **{k: d for k in ("seen", "last") if k in rec})


ROLE_READY = {"alertbase::role::sweep": {"at": "x"}, "alertbase::rolekey2::sweep": {"at": "x"},
              "alertbase::terms::sweep": {"at": "x"}}
CFG6 = {"alerts": {"max_per_run": 6}, "firms": []}


def _role(comp="Jane Street", title="Quantitative Trader Intern", cyc="undated", term=None, n=1):
    return {"title": title, "company": comp, "location": "New York, NY", "url": f"https://example.com/{n}",
            "_cycle": cyc, "_term": term, "content": "x"}


def test_same_link_reopened_for_2028_pushes_once(monkeypatch):
    pushed, _ = _alert_env(monkeypatch)
    key = "alert::role::example.com/1"
    state = dict(ROLE_READY, **{key: {"title": "t", "url": "u", "baseline": True, "terms": [], "seen": dt.date.today().isoformat()}})
    w.run_alerts(CFG6, FILTERS, state, roles=[_role()])
    assert pushed == []                                                        # known, unchanged
    w.run_alerts(CFG6, FILTERS, state, roles=[_role(cyc="dated", term="Summer 2028")])
    assert len(pushed) == 1 and state[key]["terms"] == ["Summer 2028"]         # same link, now 2028
    for r in (_role(), _role(cyc="dated"), _role(cyc="dated", term="Summer 2028")):
        w.run_alerts(CFG6, FILTERS, state, roles=[r])                          # sources disagreeing never re-push
    assert len(pushed) == 1


def test_role_and_program_back_after_a_month_push_again(monkeypatch):
    pushed, _ = _alert_env(monkeypatch)
    old = {"title": "t", "url": "u", "baseline": True, "seen": "x"}
    state = dict(ROLE_READY, **{"alert::role::example.com/1": _aged(old, 40), "alert::role::example.com/2": _aged(old, 19)})
    w.run_alerts(CFG6, FILTERS, state, roles=[_role(n=1), _role(n=2)])
    assert [u for _, u in pushed] == ["https://example.com/1"]                 # 40 days away yes, 19 no
    assert state["alert::role::example.com/2"]["last"] == dt.date.today().isoformat()
    prog = {"company": "Citadel", "title": "Discover Citadel", "url": "https://gh/c/1", "location": "New York", "_board": "b"}
    pushed, _ = _alert_env(monkeypatch, progs=[prog])
    state = {"alertbase::boards::prog": {"ids": ["b"]}, "alert::prog::https://gh/c/1": _aged(old, 300)}
    w.run_alerts(CFG6, FILTERS, state)
    w.run_alerts(CFG6, FILTERS, state)
    assert [u for _, u in pushed if u] == ["https://gh/c/1"]


def test_first_run_of_the_term_rule_is_silent(monkeypatch):
    pushed, _ = _alert_env(monkeypatch)
    state = {k: v for k, v in ROLE_READY.items() if "terms" not in k}
    today = dt.date.today().isoformat()
    state.update({f"alert::role::example.com/{n}": {"title": "t", "url": "u", "baseline": True, "seen": today} for n in range(30)})
    roles = [_role(cyc="dated", term="Summer 2028", n=n) for n in range(30)]
    w.run_alerts(CFG6, FILTERS, state, roles=roles)
    w.run_alerts(CFG6, FILTERS, state, roles=roles)
    assert pushed == [] and state["alert::role::example.com/7"]["terms"] == ["Summer 2028"]


def test_tier1_with_no_year_pushes_others_wait(monkeypatch):
    pushed, _ = _alert_env(monkeypatch)
    filters = dict(FILTERS, target_cycle=dict(FILTERS["target_cycle"], undated_alert_from="2099-01-01"))
    state = dict(ROLE_READY)
    w.run_alerts(CFG6, filters, state, roles=[_role("Citadel", "Software Engineer - Intern (US)", n=1), _role("Amazon", n=2)])
    assert [u for _, u in pushed] == ["https://example.com/1"] and state["alert::role::example.com/2"]["held"] == "undated"


def test_failed_push_is_retried_next_run(monkeypatch):
    _alert_env(monkeypatch)
    monkeypatch.setenv("NTFY_TOPIC", "t")
    up, got = {"ok": False}, []
    monkeypatch.setattr(w, "notify", lambda title, body, url=None, **k: up["ok"] and (got.append(url) or True))
    state = dict(ROLE_READY)
    w.run_alerts(CFG6, FILTERS, state, roles=[_role("Citadel")])
    assert got == [] and len(state[w.PUSH_PENDING]["items"]) == 1
    up["ok"] = True
    w.run_alerts(CFG6, FILTERS, state, roles=[_role("Citadel")])
    w.run_alerts(CFG6, FILTERS, state, roles=[_role("Citadel")])
    assert got == ["https://example.com/1"] and w.PUSH_PENDING not in state


def test_page_change_inside_the_cooldown_still_pushes_later(monkeypatch):
    pushed, _ = _alert_env(monkeypatch)
    page = {"name": "Program: Millennium Meet", "ats": "pagewatch", "url": "https://p", "watch_keywords": ["apply"]}
    now = {"h": "a"}
    monkeypatch.setattr(w, "fetch_pagewatch", lambda f: [{"id": now["h"]}])
    state, cfg, k = {}, {"alerts": {}, "firms": [page]}, "alertpw::https://p"
    ago = lambda n: (dt.date.today() - dt.timedelta(days=n)).isoformat()  # noqa: E731
    for h in ("a", "b", "c"):
        now["h"] = h
        w.run_alerts(cfg, FILTERS, state, roles=[])
    assert len(pushed) == 1 and state[k]["h"] == "b"                           # c waits, not lost
    state[k]["sent"] = ago(8)
    w.run_alerts(cfg, FILTERS, state, roles=[])
    assert len(pushed) == 2 and state[k]["h"] == "c"


def test_blind_firm_is_reported_once_then_weekly_then_back():
    b = lambda name, tok, **k: dict({"name": name, "ats": "greenhouse", "token": tok}, **k)  # noqa: E731
    boards = [b("Quant: Jump Trading", "jump"), b("Quant: IMC", "imc"), b("Quant: IMC events", "imc2", company="IMC"),
              b("Quant: Akuna Capital", "akuna")]
    ok, state, day = {"greenhouse:imc2"}, {}, dt.date(2027, 1, 4)
    said = [w.check_blind_firms(boards, ok, state, day)[0] for _ in range(6)]
    assert said[:5] == [[]] * 5 and len(said[5]) == 1 and said[5][0].startswith("Jump")   # IMC: one board is enough
    assert w.check_blind_firms(boards, ok, state, day)[0] == []
    assert len(w.check_blind_firms(boards, ok, state, day + dt.timedelta(days=7))[0]) == 1
    assert w.check_blind_firms(boards, set(), dict(state), day) == ([], [])    # our own network down: say nothing
    blind, back = w.check_blind_firms(boards, ok | {"greenhouse:jump"}, state, day)
    assert blind == [] and len(back) == 1 and not any("jump" in k for k in state)


def test_heartbeat_once_a_day_after_nine(monkeypatch):
    got = []
    monkeypatch.setattr(w, "notify", lambda t, b, **k: got.append((b, k["priority"])) or True)
    monkeypatch.setattr(w, "send_discord", lambda p: got.append("discord"))
    at = {"t": dt.datetime(2027, 1, 4, 8, 59)}
    monkeypatch.setattr(w, "_local_now", lambda f: (None, at["t"], -5))
    state = {"alert::blind::sig": {"told": "2027-01-03"}}
    assert not w.send_heartbeat(state, {}, 9, 10)
    at["t"] = dt.datetime(2027, 1, 4, 9, 5)
    assert w.send_heartbeat(state, {}, 9, 10) == [] and w.send_heartbeat(state, {}, 9, 10) is None
    assert len(got) == 1 and "sig" in got[0][0] and got[0][1] == "low"
    at["t"] = dt.datetime(2027, 1, 10, 9, 5)                                   # Sunday: Discord is tested too
    assert w.send_heartbeat(state, {}, 9, 10) == [] and got[-1] == "discord"


def test_only_what_matters_buzzes_and_the_rest_comes_once_at_nine(monkeypatch):
    """2026-12-30: "getting clogged up and I'm going to stop looking" plus "I'd
    rather know absolutely everything": small things wait for one daily bundle."""
    pushed, emails = _alert_env(monkeypatch)
    discord, at = [], {"t": dt.datetime(2027, 1, 4, 8, 0)}
    monkeypatch.setattr(w, "_discord_alerts", lambda a, b: discord.extend(x[1] for x in a + b))
    monkeypatch.setattr(w, "_local_now", lambda f: (None, at["t"], -5))
    monkeypatch.setattr(w, "alerts_role_check", lambda *a, **k: [])
    monkeypatch.setattr(w, "check_blind_firms", lambda *a: ([], []))
    monkeypatch.setattr(w, "_role_boards", lambda c: [{"ats": "greenhouse", "token": "x"}])
    due = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    o = lambda i, name, kind, **k: dict({"id": i, "name": name, "type": kind, "url": f"https://o/{i}", "location": "Online"}, **k)  # noqa: E731
    monkeypatch.setattr(w, "_load_opps", lambda: [
        o("a", "Warsaw AI Hackathon", "hackathon", deadline=due),
        o("b", "NVIDIA: Technical Marketing Intern", "internship", pipeline=True),
        o("c", "Citadel Securities: Trading Invitational", "firm-program", pipeline=True)])
    state, cfg = {"alert::opp::old": {"title": "x"}}, {"alerts": {}, "firms": []}
    w.run_alerts(cfg, FILTERS, state)
    assert [t for t, _ in pushed] == ["NEW: Citadel Securities: Trading Invitational"] == discord
    assert len(emails) == 1 and "Warsaw" not in emails[0].as_string()
    at["t"] = dt.datetime(2027, 1, 4, 9, 5)
    w.run_alerts(cfg, FILTERS, state)
    w.run_alerts(cfg, FILTERS, state)
    assert [t for t, _ in pushed[1:]] == ["Watcher is alive, 3 smaller things new"] and len(emails) == 2
    assert not w._quiet_waiting(state)                                         # new + due hackathon, marketing role
    sent = [v for k, v in state.items() if k.startswith(w.QUIET_PREFIX)]
    assert len(sent) == 3 and all(v["sent"] == "2027-01-04" and v["emailed"] for v in sent)


@pytest.mark.parametrize("name,kind,loud", [
    ("SIG Discovery Event: First + Second Year College Students (Virtual, May 2027)", "firm-program", True),
    ("G-Research Spring into Quant Finance 2027", "firm-program", True),
    ("OpenAI: Software Engineer Intern", "internship", True),
    ("Blackstone: Investment Data Science Summer Analyst", "internship", False),
    ("Amazon: Business Intelligence Engineer Internship 2027", "internship", False),
    ("MATS Summer 2027", "fellowship", False), ("ETH Quantum Hackathon 2027", "hackathon", False)])
def test_opp_is_loud(name, kind, loud):
    assert w._opp_is_loud({"name": name, "type": kind}) is loud


def test_the_label_from_reading_beats_the_name_rules():
    assert w._opp_is_loud({"name": "Blackstone thing", "type": "event", "alert": "loud"})
    assert not w._opp_is_loud({"name": "Jane Street: Sales Intern", "type": "firm-program", "alert": "quiet"})
    o = {"id": "x", "name": "X", "url": "https://x"}
    assert any("alert" in p for p in w.validate_opportunities([o]))
    assert w.validate_opportunities([dict(o, alert="quiet")]) == []


def test_bundle_waits_when_the_push_fails(monkeypatch):
    monkeypatch.setattr(w, "_local_now", lambda f: (None, dt.datetime(2027, 1, 4, 9, 5), -5))
    monkeypatch.setattr(w, "notify", lambda *a, **k: False)
    state = {}
    w._hold_quiet(state, [(1, "HACKATHON: X", "b", "https://x", "alert::hack::1")], "2027-01-04")
    assert w.send_heartbeat(state, {}, 9, 10) is None and len(w._quiet_waiting(state)) == 1


@pytest.mark.parametrize("title", [
    "STEP Intern, Second Year Student, Summer 2028", "Meta University - Engineering Intern",
    "Explore Program Internship Opportunities: First and Second Year Students",
    "2028 Uber STAR Internship Program", "Amazon Propel Program (APP) - 2028 SDE Intern"])
def test_big_tech_sophomore_programs_pass_the_title_gates(title):
    assert w.is_relevant({"title": title, "company": "Google", "location": "New York, NY", "content": ""}, FILTERS)


@pytest.mark.parametrize("title", ["University Relations Intern", "Sales Development Program Intern", "Marketing Intern"])
def test_sophomore_words_do_not_let_business_interns_in(title):
    assert not w.is_relevant({"title": title, "company": "Google", "location": "New York, NY", "content": ""}, FILTERS)


def test_discover_citadel_is_a_program():
    assert w._is_program_posting("Discover Citadel")


def test_a_program_already_applied_to_never_says_apply_today(monkeypatch):
    prog = lambda n: {"company": "DRW", "title": f"Discover DRW {n}", "location": "Chicago", "_board": "b",  # noqa: E731
                      "url": f"https://job-boards.greenhouse.io/drweng/jobs/{n}"}
    pushed, _ = _alert_env(monkeypatch, progs=[prog(1), prog(2)])
    monkeypatch.setattr(w, "_load_opps", lambda *a, **k: [{"id": "x", "name": "Discover DRW", "status": "applied", "url": prog(1)["url"]}])
    state = {"alertbase::boards::prog": {"ids": ["b"]}, "alert::prog::old": {"title": "t"}, "alert::opp::x": {}}
    w.run_alerts(CFG6, FILTERS, state)
    assert [u for _, u in pushed if u] == [prog(2)["url"]] and state["alert::prog::" + prog(1)["url"].lower()]["held"] == "tracker"


def test_long_digest_shortens_old_rows_before_dropping_sections():
    opp = lambda n: {"id": str(n), "name": f"Item {n}", "url": "https://x/" + str(n), "notes": "N" * 300,  # noqa: E731
                     "perks": "P" * 100, "eligibility": "E" * 100}
    rows = [w._opp_li(opp(0), 5, "closing", False), w._opp_li(opp(1), 60, "open", True)] + [
        w._opp_li(opp(n), 60, "open", False) for n in range(2, 150)]
    page = "<ul>" + "".join(rows) + "</ul><!--sec:programs--><p>PROGRAMS HERE</p><!--/sec:programs-->"
    out = w._fit_gmail(page, limit=60_000)
    assert len(page) > 90_000 > 61_000 > len(out)
    assert "PROGRAMS HERE" in out and all(f"Item {n}<" in out for n in range(150))   # nothing dropped
    assert out.count("N" * 300) == 2 and "<!--x" not in out                          # closing + new rows stay whole
    small = w._fit_gmail("<ul>" + rows[5] + "</ul>")
    assert "N" * 300 in small and "<!--" not in small                                # room to spare: nothing cut
    assert "omitted" in w._fit_gmail(page, limit=10_000)                             # sections go only after that
