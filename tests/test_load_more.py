"""All-reviews page (new layout): choose 'Most recent' + 'N star only' in the dropdowns, then click
'Show 10 more reviews' until the button is gone (end of list or Amazon's 100-review cap)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_common import DEFAULT_SELECTORS as SEL, DEFAULT_SETTINGS
from fakes import FakePage, make_list, page_html, review_html

URL = "https://www.amazon.in/boAt-Airdopes/dp/B0BXYZ1234"
LANDING = "https://www.amazon.in/boAt-Airdopes/product-reviews/B0BXYZ1234/ref=cm_cr_dp_d_show_all_btm"


class LoadMorePage(FakePage):
    """Cumulative list like the real page: 10 reviews first, +10 per click, button gone at `cap`."""

    def __init__(self, lists, cap=100, dropdowns_work=True, sections=None, **kw):
        super().__init__(lists, **kw)
        self.cap, self.dropdowns_work = cap, dropdowns_work
        self.sections = sections or {}            # (star, sort, ((dropdown, option),...)) -> list of reviews
        self.star, self.shown, self.events = None, 0, []
        self.sort, self.combo = "recent", ()
        self.section_options = {}

    def open_all_reviews(self, product_url, selectors):
        self.events.append("click_see_more_reviews")
        nav = FakePage.open(self, LANDING)
        return {**nav, "clicked": True}

    def _html(self):
        key = (self.star, self.sort, self.combo)
        full = self.sections[key] if key in self.sections else (
            self.lists.get(self.star, []) if (self.sort, self.combo) == ("recent", ()) else [])
        items = full[: min(self.shown, self.cap)]
        return page_html([review_html(**r) for r in items], has_next=False)

    def select_review_filters(self, star, sort_by, selectors):
        self.events.append(f"select:{sort_by}:{star}")
        if not self.dropdowns_work:
            return {"ok": False, "html": "", "reason": "could not choose the dropdown"}
        self.star, self.shown, self.sort, self.combo = star, 10, sort_by, ()
        return {"ok": True, "html": self._html(), "reason": ""}

    SECTION_OPTIONS = {"reviewers": ["Verified purchase only"], "variants": [], "media": []}

    def list_section_options(self, kind, selectors=None):
        return list(self.section_options.get(kind, []))

    def select_section(self, combo, star, sort_by, selectors):
        self.events.append(f"section:{sort_by}:{star}:{sorted(combo.items())}")
        self.star, self.shown, self.sort, self.combo = star, 10, sort_by, tuple(sorted(combo.items()))
        return {"ok": True, "html": self._html(), "reason": ""}

    def open(self, url):
        nav = super().open(url)
        q = url.split("filterByStar=")
        if len(q) > 1:
            self.star = {"one_star": 1, "two_star": 2, "three_star": 3, "four_star": 4,
                         "five_star": 5}[q[1].split("&")[0]]
            self.shown = 10
            nav["html"] = self._html()
        return nav

    def load_more_reviews(self, selectors):
        self.events.append("show_10_more")
        key = (self.star, self.sort, self.combo)
        full = self.sections[key] if key in self.sections else (
            self.lists.get(self.star, []) if (self.sort, self.combo) == ("recent", ()) else [])
        total = min(len(full), self.cap)
        if self.shown >= total:
            return {"clicked": False, "html": self._html(), "reason": "no button"}
        self.shown += 10
        return {"clicked": True, "html": self._html(), "reason": ""}


def settings(**kw):
    s = {**DEFAULT_SETTINGS, "page_delay_seconds": 0, "start_date": "2026-10-01", "end_date": "2026-11-30"}
    s.update(kw)
    return s


def run(lists, **kw):
    page_kw = {k: kw.pop(k) for k in list(kw) if k in ("cap", "dropdowns_work")}
    page = LoadMorePage(lists, **page_kw)
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(**kw), SEL)
    return res, data, page


def test_each_star_uses_the_dropdowns_then_show_10_more_until_the_list_ends():
    res, data, page = run({s: make_list(s, 25) for s in (1, 2, 3, 4, 5)})
    assert res["status"] == C.SUCCESS and len(data["reviews"]) == 125
    assert page.events[0] == "click_see_more_reviews"
    assert [e for e in page.events if e.startswith("select:")] == [f"select:recent:{s}" for s in (5, 4, 3, 2, 1)]
    assert page.events.count("show_10_more") >= 5 * 3          # 10 -> 20 -> 25 -> button gone, per star
    assert res["stop_reason"].count("end_of_list") == 5


def test_list_stops_at_the_start_date_without_loading_the_whole_list():
    # one review per day from 20 Nov: the 1 Oct start date is reached inside the 6th batch of 10
    res, data, page = run({5: make_list(5, 100)}, stars=[5])
    dates = [r["Date Earliest"] for r in data["reviews"]]
    assert min(dates) >= "2026-10-01" and len(data["reviews"]) == 51
    assert page.events.count("show_10_more") <= 5
    assert "reached_start_date" in res["stop_reason"]


def test_full_list_with_nothing_else_to_read_is_reported_partial():
    res, data, page = run({5: make_list(5, 150, newest=date(2026, 11, 28), step_days=0)}, stars=[5],
                          split_include_top_sort=False)
    assert len(data["reviews"]) == 100
    assert res["status"] == C.PARTIAL and res["coverage"] == "incomplete"
    assert "split_partial" in res["stop_reason"] and "100-review limit" in res["failure_reason"]


def run_sections(base, sections, options, **kw):
    page = LoadMorePage({5: base}, sections=sections)
    page.section_options = options
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(stars=[5], **kw), SEL)
    return res, data, page


def test_full_list_is_topped_up_from_the_other_sections_but_stays_partial_without_a_variant_split():
    base = make_list(5, 150, newest=date(2026, 11, 20), step_days=0, prefix="base")        # base list: 100 shown
    verified = make_list(5, 60, newest=date(2026, 11, 10), step_days=0, prefix="ver")      # different reviews
    res, data, page = run_sections(base, {(5, "recent", (("reviewers", "Verified purchase only"),)): verified},
                                   {"reviewers": ["Verified purchase only"]}, split_include_top_sort=False)
    assert len(data["reviews"]) == 160                                   # 100 + 60 extra, no duplicates
    assert res["status"] == C.PARTIAL and "split_partial" in res["stop_reason"]
    assert "60 more reviews" in res["failure_reason"]
    assert any(e.startswith("section:recent:5") for e in page.events)


def test_split_by_variant_that_reads_every_variant_completely_makes_the_star_complete():
    base = make_list(5, 120, newest=date(2026, 11, 20), step_days=0, prefix="base")        # 100 shown, 120 exist
    v1 = make_list(5, 60, newest=date(2026, 11, 20), step_days=0, prefix="v1")
    v2 = make_list(5, 60, newest=date(2026, 11, 19), step_days=0, prefix="v2")
    sections = {(5, "recent", (("variants", "Colour: Black"),)): v1,
                (5, "recent", (("variants", "Colour: Green"),)): v2}
    res, data, _ = run_sections(base, sections, {"variants": ["Colour: Black", "Colour: Green"]},
                                split_include_top_sort=False)
    assert len(data["reviews"]) == 220                                   # 100 base + 60 + 60, all distinct
    assert res["status"] == C.SUCCESS and "split_complete" in res["stop_reason"]


def test_sections_are_not_touched_when_the_star_list_ends_normally():
    res, data, page = run({5: make_list(5, 40)}, stars=[5], filter_combinations="when_full")
    assert not any(e.startswith("section:") for e in page.events) and res["status"] == C.SUCCESS


def test_falls_back_to_the_filtered_url_when_a_dropdown_cannot_be_used():
    res, data, page = run({5: make_list(5, 25)}, stars=[5], dropdowns_work=False)
    assert any("filterByStar=five_star" in u for u in page.opened)
    assert res["status"] == C.SUCCESS and len(data["reviews"]) == 25      # still loads the rest with the button


def test_old_numbered_page_mode_still_works_when_selected():
    page = FakePage({5: make_list(5, 25)})                       # adapter without dropdowns / load-more button
    res, data = C.scrape_product(page, "boAt Airdopes", URL, settings(stars=[5]), SEL)
    assert len(data["reviews"]) == 25 and all("pageNumber=" in u for u in page.opened)
    forced = LoadMorePage({5: make_list(5, 25)})
    res2, data2 = C.scrape_product(forced, "boAt Airdopes", URL,
                                   settings(stars=[5], review_list_mode="page_number"), SEL)
    assert "show_10_more" not in forced.events                   # mode switch ignores the button
