import sync_status as s


def _secs(md):
    return [x for x in s.sections(md) if s.header_status(x["header"])]


MD = """## Discover DRW - London (2-day quant trading program, April 2027) — APPLIED ✅ (2026-12-14)
- notes
## Discover DRW: Trading, Chicago (Apr 1-3, 2027 session) — PREPARED (2026-12-14)
- notes
## Some Program — APPLIED ✅ (2026-12-20)
- opp: weird-name-2027
"""


def test_firm_label_name_matches_tracker_header():
    o = {"id": "drw-discover-london-2027", "name": "DRW: Discover DRW (London)"}
    assert s.best_match(o, _secs(MD))[0] == "applied"


def test_bare_name_needs_equality_not_containment():
    # "Discover DRW" must not take the Chicago Trading section's status
    md = MD.replace("## Discover DRW - London", "## Discover DRW Hidden - London")
    o = {"id": "drw-discover-london-2027", "name": "DRW: Discover DRW (London)"}
    assert s.best_match(o, _secs(md)) is None


def test_explicit_opp_link_wins():
    o = {"id": "weird-name-2027", "name": "Totally Different Title"}
    assert s.best_match(o, _secs(MD))[0] == "applied"


def test_no_match_returns_none():
    o = {"id": "x", "name": "Jane Street FTTP"}
    assert s.best_match(o, _secs(MD)) is None


def test_header_status_ignores_title_and_negations():
    hs = s.header_status
    assert hs("Ramp Applied Scientist Intern (NYC) — LATER (2026-12-23) · filled 12/14, not submitted") is None
    assert hs("🔥 Akuna Virtual Quant Trading Challenge — TOP PRIORITY, NOT YET APPLIED") is None
    assert hs("Optiver FutureFocus — APPLIED ✅ (2026-12-23)") == "applied"
    assert hs("Gateway — INTERVIEW Dec 18 DONE · LIKELY IN") == "applied"
    assert hs("GSA Insight — REJECTED ❌ (2026-12-15; applied 2026-12-06)") == "dismissed"
    assert hs("Citadel Spark US — PREPARED (2026-12-23)") == "prepared"
    assert hs("Applied Intuition SWE Intern") is None
