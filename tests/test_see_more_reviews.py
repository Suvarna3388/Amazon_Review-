"""Reviews are reached like a person would: product page -> scroll to the bottom -> click 'See more reviews'."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_common import DEFAULT_SELECTORS as SEL, DEFAULT_SETTINGS
from fakes import FakePage, make_list

URL = "https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234"
LANDING = "https://www.amazon.in/boAt-Airdopes/product-reviews/B0BXYZ1234/ref=cm_cr_dp_d_show_all_btm?ie=UTF8&reviewerType=all_reviews"


class ClickPage(FakePage):
    """FakePage that also supports open_all_reviews(); `can_click=False` simulates a missing link."""

    def __init__(self, *a, can_click=True, **kw):
        super().__init__(*a, **kw)
        self.can_click, self.events = can_click, []

    def open_all_reviews(self, product_url, selectors):
        self.events.append(("product", product_url))
        if not self.can_click:
            return {"ok": True, "final_url": product_url, "title": "", "html": "", "text": "", "clicked": False,
                    "reason": "'See more reviews' link not found at the bottom of the product page"}
        self.events.append(("click", None))
        nav = FakePage.open(self, LANDING)          # the all-reviews page: histogram + reviews
        return {**nav, "clicked": True}


def settings(**kw):
    s = {**DEFAULT_SETTINGS, "page_delay_seconds": 0, "start_date": "2026-10-01", "end_date": "2026-11-30"}
    s.update(kw)
    return s


def lists():
    return {s: make_list(s, 5) for s in (1, 2, 3, 4, 5)}


def test_opens_product_page_then_clicks_see_more_reviews_before_reading_star_lists():
    page = ClickPage(lists())
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(), SEL)
    assert page.events == [("product", URL), ("click", None)]
    assert page.opened[0] == LANDING                      # the first reviews page came from the click
    assert res["status"] == C.SUCCESS and len(data["reviews"]) == 25
    assert res["histogram_extracted"]                     # histogram read from the all-reviews page
    assert any("See more reviews" in n for n in res["notes"])
    assert all("filterByStar" in u for u in page.opened[1:])


def test_falls_back_to_the_direct_reviews_url_when_the_link_cannot_be_clicked():
    page = ClickPage(lists(), can_click=False)
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(), SEL)
    assert res["status"] == C.SUCCESS and len(data["reviews"]) == 25
    assert "/product-reviews/B0BXYZ1234/" in page.opened[0]
    assert any("opened the reviews URL directly" in w for w in res["warnings"])


def test_click_route_can_be_switched_off_in_the_settings():
    page = ClickPage(lists())
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(open_reviews_via_click=False), SEL)
    assert page.events == [] and res["status"] == C.SUCCESS
