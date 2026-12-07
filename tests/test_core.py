"""Pure-function regression tests. No network. Run: python -m pytest -q"""
import datetime as dt
import json
import os
import sys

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
    assert _cyc("Quantitative Research Intern", drw, terms="winter 2028 spring 2028 summer 2028") == "dated"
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
    for junk in ["Summer Intern 2027 - Software Developer", "Junior Software Developer (C++)", "Programs Lead, ISV",
                 "Software Engineer, Insights", "Program Coordinator, Investment", "Chief Engineers, Advanced Aircraft Programs",
                 "Dean of Students, Academy of Math and Programming (AMP)", "Career Kickstarter: Women in Tech 2027"]:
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
    assert sorted(u for _, u in sent) == ["https://gh/fr/2", "https://gh/fre/1"] + ["https://janestreet.com/programs"] * 2
    assert all(t.startswith("PROGRAM OPEN:") for t, _ in sent)
    assert state["alert::prog::https://gh/js/98"]["held"] == "region"      # Hong Kong: listed, not pushed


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
