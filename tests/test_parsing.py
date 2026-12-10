import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_parsing as P
from az_common import DEFAULT_SELECTORS as SEL
from fakes import page_html, review_html


def test_review_block_fields_are_read_from_data_hooks():
    html = page_html([review_html(1, rating=4, when=date(2026, 11, 5), rid="R1ABC", title="Great buds",
                                  body="Battery is good", name="Asha", helpful="12 people found this helpful")])
    out = P.parse_reviews_detailed(html, SEL)
    assert out["detected"] == 1 and out["invalid"] == 0 and out["tier"] == "data-hook"
    r = out["reviews"][0]
    assert r["Review ID"] == "R1ABC" and r["User Name"] == "Asha" and r["Ratings"] == 4
    assert r["Short Review"] == "Great buds"                      # star text removed from the title
    assert r["Review Description"] == "Battery is good"           # 'Read more' removed
    assert r["Date"] == "Nov 05, 2026" and r["Date Earliest"] == r["Date Latest"] == "2026-11-05"
    assert r["Date Precision"] == "day" and r["Date Status"] == "Exact"
    assert r["Location"] == "India" and r["Variant"] == "Colour: Black"
    assert r["Verified Purchase"] == "Yes" and r["Helpful Votes"] == 12


def test_other_country_reviews_are_not_mixed_in():
    html = page_html([review_html(1)])
    assert len(P.parse_reviews_detailed(html, SEL)["reviews"]) == 1      # cmps-review block ignored


@pytest.mark.parametrize("raw,expected", [
    ("Reviewed in India on 5 November 2025", date(2025, 11, 5)),
    ("Reviewed in the United States on November 5, 2025", date(2025, 11, 5)),
    ("Reviewed in the United Kingdom on 5 Nov 2025", date(2025, 11, 5)),
    ("Nov 05, 2025", date(2025, 11, 5)),
])
def test_amazon_date_formats(raw, expected):
    d = P.parse_review_date(raw)
    assert d["earliest"] == d["latest"] == expected and d["precision"] == "day"


def test_unreadable_date_is_unknown_not_guessed():
    d = P.parse_review_date("sometime last week")
    assert d["precision"] == "none" and d["earliest"] is None
    assert P.window_state(None, None, date(2026, 1, 1), date(2026, 2, 1)) == "undated"


def test_window_states():
    s, e = date(2026, 10, 1), date(2026, 10, 31)
    assert P.window_state(date(2026, 10, 1), date(2026, 10, 1), s, e) == "in"
    assert P.window_state(date(2026, 10, 31), date(2026, 10, 31), s, e) == "in"
    assert P.window_state(date(2026, 9, 30), date(2026, 9, 30), s, e) == "before"
    assert P.window_state(date(2026, 11, 1), date(2026, 11, 1), s, e) == "after"


def test_invalid_blocks_are_counted_not_reported():
    bad = '<div id="Rbad" data-hook="review"><span class="a-profile-name">x</span></div>'
    out = P.parse_reviews_detailed(page_html([review_html(1), bad]), SEL)
    assert out["detected"] == 2 and out["invalid"] == 1 and len(out["reviews"]) == 1


def test_pagination_detection():
    assert P.has_next_page(page_html([review_html(1)], has_next=True), SEL) is True
    assert P.has_next_page(page_html([review_html(1)], has_next=False), SEL) is False


def test_review_key_prefers_amazon_review_id():
    a = P.parse_reviews_detailed(page_html([review_html(1, rid="RAAA")]), SEL)["reviews"][0]
    b = P.parse_reviews_detailed(page_html([review_html(2, rid="RAAA")]), SEL)["reviews"][0]
    assert P.review_key(a) == P.review_key(b)


def test_histogram_percentages_give_estimated_counts():
    s = P.parse_rating_summary(page_html([], summary=True))
    assert s["percentages"] == {1: 5, 2: 5, 3: 10, 4: 20, 5: 60}
    assert s["total_ratings"] == 10000 and s["average"] == 4.2
    assert s["counts"] == {1: 500, 2: 500, 3: 1000, 4: 2000, 5: 6000}
    assert s["estimated"] is True and s["verified"] is False


def test_summary_without_histogram_has_no_counts():
    s = P.parse_rating_summary(page_html([], summary=False))
    assert s["counts"] == {} and s["estimated"] is False


def test_filter_count_text():
    assert P.parse_filter_counts("1,234 global ratings | 345 global reviews") == (1234, 345)
    assert P.parse_filter_counts("56 total ratings, 7 with reviews") == (56, 7)


@pytest.mark.parametrize("url,title,text,state", [
    ("https://www.amazon.in/ap/signin?x=1", "Amazon Sign In", "", "login_required"),
    ("https://www.amazon.in/product-reviews/B0", "Robot Check", "Type the characters you see in this image", "blocked"),
    ("https://www.amazon.in/dp/B0", "Page Not Found", "Sorry! We couldn't find that page", "not_found"),
    ("https://www.amazon.in/product-reviews/B0", "Reviews", "Customer reviews no customer reviews", "empty"),
    ("https://www.amazon.in/x", "Hello", "random", "unknown"),
])
def test_page_classification(url, title, text, state):
    assert P.classify_page(url, title, text, 0)[0] == state
    assert P.classify_page(url, title, text, 3)[0] == "ok"


def test_review_url_shape():
    u = P.build_review_url("www.amazon.in", "B0BXYZ1234", 4, 3, "recent", {"formatType": "current_format"})
    assert u.startswith("https://www.amazon.in/product-reviews/B0BXYZ1234/?")
    for part in ("filterByStar=four_star", "pageNumber=3", "sortBy=recent", "reviewerType=all_reviews",
                 "formatType=current_format"):
        assert part in u
    assert "filterByStar" not in P.build_review_url("www.amazon.in", "B0BXYZ1234")


def test_marketplace_host():
    assert P.marketplace_host("https://smile.amazon.com/x/dp/B0BXYZ1234") == "www.amazon.com"
    assert P.marketplace_host("https://www.amazon.co.uk/dp/B0BXYZ1234") == "www.amazon.co.uk"
    assert P.marketplace_host("https://amzn.in/d/abc") == "www.amazon.in"


def test_keyword_classification():
    assert P.classify_review("keeps disconnecting")[1] == "Device disconnection"
    assert P.classify_review("nothing special")[1] == "Generic Comments"
