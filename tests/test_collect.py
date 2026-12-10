import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_common import DEFAULT_SELECTORS as SEL, DEFAULT_SETTINGS
from fakes import FakePage, make_list

URL = "https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234"


def settings(**kw):
    s = {**DEFAULT_SETTINGS, "page_delay_seconds": 0, "start_date": "2026-10-01", "end_date": "2026-11-30"}
    s.update(kw)
    return s


def run(lists, **kw):
    page = FakePage(lists, **{k: kw.pop(k) for k in list(kw) if k in ("blocked_star", "login_star", "no_histogram", "per_page")})
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(**kw), SEL)
    return res, data, page


def test_stops_each_star_at_the_start_date_and_keeps_only_in_range():
    # 1 review/day from 2026-11-20 back: ~50 days -> start 2026-10-01 falls inside
    lists = {s: make_list(s, 60) for s in (1, 2, 3, 4, 5)}
    res, data, page = run(lists)
    assert res["status"] == C.SUCCESS and res["coverage"] == "verified"
    dates = [r["Date Earliest"] for r in data["reviews"]]
    assert dates and min(dates) >= "2026-10-01" and max(dates) <= "2026-11-30"
    assert len(data["reviews"]) == 5 * 51                         # Nov 20 .. Oct 1 inclusive, per star
    assert res["stop_reason"].count("reached_start_date") == 5
    # it did not read all 6 pages of every star: stopped right after the page that contained an older review
    assert max(int(u.split("pageNumber=")[1].split("&")[0]) for u in page.opened) <= 6


def test_each_star_is_read_with_its_own_filter_and_newest_first():
    res, data, page = run({s: make_list(s, 5) for s in (1, 2, 3, 4, 5)})
    stars = {u.split("filterByStar=")[1].split("&")[0] for u in page.opened if "filterByStar" in u}
    assert stars == {"one_star", "two_star", "three_star", "four_star", "five_star"}
    assert all("sortBy=recent" in u for u in page.opened)
    assert {r["Ratings"] for r in data["reviews"]} == {1, 2, 3, 4, 5}


def test_short_lists_end_without_extra_pages_and_reviews_not_duplicated():
    res, data, page = run({5: make_list(5, 12)})
    assert len(data["reviews"]) == 12 and len({r["Review ID"] for r in data["reviews"]}) == 12
    assert res["status"] == C.SUCCESS


def test_page_cap_inside_the_window_is_reported_partial():
    # 150 five-star reviews all inside the window -> Amazon would stop at page 10 (100 reviews)
    res, data, _ = run({5: make_list(5, 150, newest=date(2026, 11, 28), step_days=0)})
    assert len(data["reviews"]) == 100
    assert res["status"] == C.PARTIAL and res["coverage"] == "incomplete"
    assert "page limit" in res["failure_reason"]


def test_reviews_outside_the_window_are_excluded():
    lists = {5: make_list(5, 5, newest=date(2026, 12, 20)) + make_list(5, 5, newest=date(2026, 11, 10), prefix="b")
             + make_list(5, 5, newest=date(2026, 8, 1), prefix="c")}
    res, data, _ = run(lists)
    assert all("2026-10-01" <= r["Date Earliest"] <= "2026-11-30" for r in data["reviews"])
    assert res["reviews_after_range"] == 5 and res["reviews_before_range"] >= 1


def test_robot_check_stops_the_run_as_partial_and_does_not_keep_hammering():
    lists = {s: make_list(s, 5) for s in (1, 2, 3, 4, 5)}
    res, data, page = run(lists, blocked_star=3)
    assert res["status"] == C.PARTIAL and "verification" in res["failure_reason"]
    assert not any("one_star" in u for u in page.opened)          # stars after the block were not attempted
    assert {r["Ratings"] for r in data["reviews"]} == {5, 4}


def test_everything_blocked_is_status_blocked():
    res, data, _ = run({s: make_list(s, 5) for s in (1, 2, 3, 4, 5)}, blocked_star=5)
    assert res["status"] == C.BLOCKED and data["reviews"] == []


def test_login_redirect_is_reported():
    res, data, _ = run({s: make_list(s, 5) for s in (1, 2, 3, 4, 5)}, login_star=5)
    assert res["status"] == C.BLOCKED and "sign-in" in res["failure_reason"].lower()


def test_no_reviews_for_any_star():
    res, data, _ = run({})
    assert res["status"] == C.NO_REVIEWS and data["reviews"] == []


def test_histogram_is_estimated_and_flagged():
    res, data, _ = run({5: make_list(5, 3)})
    assert res["histogram_estimated"] and data["summary"]["counts"][5] == 6000
    assert any("ESTIMATES" in n for n in res["notes"])


def test_missing_histogram_adds_a_warning_but_not_a_failure():
    res, data, _ = run({5: make_list(5, 3)}, no_histogram=True)
    assert res["status"] == C.SUCCESS and any("histogram" in w for w in res["warnings"])


def test_url_without_asin_fails_cleanly():
    page = FakePage({})
    res, _ = C.scrape_product(page, "x", "https://www.amazon.in/s?k=x", settings(), SEL)
    assert res["status"] == C.NAV_FAILED


def test_stop_signal_finishes_with_what_was_collected():
    C.STOP.set()
    try:
        res, data, _ = run({s: make_list(s, 5) for s in (1, 2, 3, 4, 5)})
    finally:
        C.STOP.clear()
    assert res["status"] in (C.PARTIAL, C.NO_REVIEWS, C.BLOCKED) and not data["reviews"]
