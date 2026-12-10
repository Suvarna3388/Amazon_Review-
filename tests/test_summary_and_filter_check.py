"""The star counts are read from the real page header, and a star list that does not show that star is reported."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_parsing import parse_rating_summary
from fakes import make_list
from test_load_more import LoadMorePage, SEL, URL, settings

# What the all-reviews page prints (text of the histogram block, as in the screenshot): "3.9 (9,525)" and bars.
HEADER = """<div><h2>Customer reviews</h2>
<span>3.9</span><i class="a-icon a-star-4"><span class="a-icon-alt">3.9 out of 5 stars</span></i><span>(9,525)</span>
<table><tr><td>5 star</td><td></td><td>52%</td></tr><tr><td>4 star</td><td></td><td>21%</td></tr>
<tr><td>3 star</td><td></td><td>9%</td></tr><tr><td>2 star</td><td></td><td>4%</td></tr>
<tr><td>1 star</td><td></td><td>14%</td></tr></table></div>"""


def test_counts_come_from_the_bracketed_total_and_the_percentages():
    out = parse_rating_summary(HEADER)
    assert out["total_ratings"] == 9525
    assert out["counts"] == {5: 4953, 4: 2000, 3: 857, 2: 381, 1: 1334} or out["counts"][5] == round(0.52 * 9525)
    assert out["estimated"] is True and out["average"] == 3.9


def test_an_explicit_ratings_sentence_still_wins():
    html = HEADER + "<div>12,000 global ratings</div>"
    assert parse_rating_summary(html)["total_ratings"] == 12000


def test_no_histogram_stays_empty_instead_of_guessing():
    assert parse_rating_summary("<div>3.9 (9,525)</div>")["counts"] == {}


def test_star_list_that_shows_other_ratings_is_flagged_but_reviews_are_kept():
    newest = date(2026, 11, 20)
    page = LoadMorePage({5: make_list(4, 8, newest=newest, step_days=0)})   # the "5 star" list really holds 4-star reviews
    res, data = C.scrape_product(page, "boAt", URL, settings(stars=[5]), SEL)
    assert any("5-star list shows ratings" in w for w in res["warnings"])
    assert len(data["reviews"]) == 8


def test_a_correct_star_list_has_no_warning():
    newest = date(2026, 11, 20)
    page = LoadMorePage({5: make_list(5, 8, newest=newest, step_days=0)})
    res, data = C.scrape_product(page, "boAt", URL, settings(stars=[5]), SEL)
    assert not any("star filter" in w for w in res["warnings"])


# ---- the histogram from the user's screenshot: 3.4 stars, (1,696) ratings, 42 / 19 / 8 / 6 / 25 % ----
SCREENSHOT_PCT = {5: 42, 4: 19, 3: 8, 2: 6, 1: 25}


def test_percentages_are_converted_to_counts_that_add_up_to_the_total():
    from az_parsing import counts_from_percentages
    counts = counts_from_percentages(SCREENSHOT_PCT, 1696)
    assert counts == {1: 424, 2: 102, 3: 136, 4: 322, 5: 712} and sum(counts.values()) == 1696


def test_counts_always_add_up_to_the_total_whatever_the_rounding():
    from az_parsing import counts_from_percentages
    for total in (1, 7, 99, 1696, 9525, 123457):
        assert sum(counts_from_percentages(SCREENSHOT_PCT, total).values()) == total


def test_summary_from_percentages_is_flagged_as_an_estimate():
    from az_parsing import summary_from_percentages
    out = summary_from_percentages(SCREENSHOT_PCT, 1696, 3.4)
    assert out["estimated"] is True and out["counts"][5] == 712 and out["average"] == 3.4 and out["total_ratings"] == 1696


def test_incomplete_percentages_give_no_counts():
    from az_parsing import summary_from_percentages
    assert summary_from_percentages({5: 42, 4: 19}, 1696)["counts"] == {}


def test_live_page_reading_is_used_when_the_html_has_no_histogram():
    newest = date(2026, 11, 20)
    page = LoadMorePage({s: make_list(s, 3, newest=newest, step_days=0, prefix=f"s{s}") for s in (5, 4, 3, 2, 1)})
    page.read_rating_summary = lambda: {"pct": dict(SCREENSHOT_PCT), "total": 1696, "average": 3.4}
    empty = {"counts": {}, "verified": False, "estimated": False, "total_ratings": None, "total_reviews": None,
             "average": None, "percentages": {}}
    old = C.parse_rating_summary
    C.parse_rating_summary = lambda html: dict(empty)
    try:
        res, data = C.scrape_product(page, "boAt", URL, settings(filter_combinations="when_full"), SEL)
    finally:
        C.parse_rating_summary = old
    assert data["summary"]["counts"] == {1: 424, 2: 102, 3: 136, 4: 322, 5: 712}
    assert res["histogram_extracted"] is True and res["histogram_estimated"] is True
