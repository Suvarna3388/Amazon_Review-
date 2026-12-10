"""Every combination of sort / reviewers / image-video / variant is tried when a list is full, and Amazon's own
'<N> customer reviews' figure proves when nothing is left."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_parsing import parse_shown_count
from fakes import make_list
from test_load_more import LoadMorePage, SEL, URL, settings

VER = ("reviewers", "Verified purchase only")
IMG = ("media", "Image and video reviews only")


class CountPage(LoadMorePage):
    def __init__(self, *a, shown_map=None, **kw):
        super().__init__(*a, **kw)
        self.shown_map = shown_map or {}

    def shown_count(self):
        key = (self.sort, self.combo)
        if key in self.shown_map:
            return self.shown_map[key]
        full = self.sections.get((self.star,) + key) or (self.lists.get(self.star, []) if key == ("recent", ()) else [])
        return len(full)


def run(base, sections, options, shown_map=None, **kw):
    page = CountPage({5: base}, sections=sections, shown_map=shown_map)
    page.section_options = options
    res, data = C.scrape_product(page, "boAt", URL, settings(stars=[5], split_include_top_sort=False, **kw), SEL)
    return res, data, page


def full(prefix, n):
    return make_list(5, n, newest=date(2026, 11, 20), step_days=0, prefix=prefix)


def test_parse_shown_count():
    assert parse_shown_count("Filter by\n3,358 customer reviews\nFrom India") == 3358
    assert parse_shown_count("Showing 1-10 of 1,204 reviews") == 1204
    assert parse_shown_count("nothing here") is None


def test_full_sections_are_combined_with_the_other_dropdowns():
    sections = {(5, "recent", (VER,)): full("ver", 150),                      # full too -> combine with media
                (5, "recent", (IMG,)): full("img", 30),
                (5, "recent", tuple(sorted([VER, IMG]))): full("pair", 20)}
    res, data, page = run(full("base", 150), sections, {"reviewers": [VER[1]], "media": [IMG[1]]},
                          shown_map={("recent", ()): 1000})
    assert any("('media', 'Image and video reviews only'), ('reviewers', 'Verified purchase only')" in e
               for e in page.events)                                         # the pair was read
    assert len(data["reviews"]) == 100 + 100 + 30 + 20
    assert res["status"] == C.PARTIAL                                       # 250 of 1000 shown: still not proven


def test_top_sort_is_combined_too_when_enabled():
    sections = {(5, "top", ()): full("top", 40)}
    page = CountPage({5: full("base", 150)}, sections=sections, shown_map={("recent", ()): 1000})
    res, data = C.scrape_product(page, "boAt", URL, settings(stars=[5], split_include_top_sort=True), SEL)
    assert any(e.startswith("section:top:5") for e in page.events) and len(data["reviews"]) == 140


def test_count_check_proves_the_star_is_complete_and_stops_early():
    sections = {(5, "recent", (VER,)): full("ver", 60), (5, "recent", (IMG,)): full("img", 10)}
    res, data, page = run(full("base", 150), sections, {"reviewers": [VER[1]], "media": [IMG[1]]},
                          shown_map={("recent", ()): 160})                    # 100 + 60 = everything Amazon shows
    assert res["status"] == C.SUCCESS and "split_complete" in res["stop_reason"]
    assert len(data["reviews"]) == 160
    assert not any("'media'" in e for e in page.events)                      # nothing left to look for


def test_failure_message_reports_read_versus_shown():
    res, data, page = run(full("base", 150), {(5, "recent", (VER,)): full("ver", 40)},
                          {"reviewers": [VER[1]]}, shown_map={("recent", ()): 500})
    assert res["status"] == C.PARTIAL and "140 of the 500 reviews Amazon shows" in res["failure_reason"]


def test_matching_count_line_is_read_when_filters_are_active():
    text = "FILTERED BY\n3 star, Verified purchases, Colour: Forest Sage Clear filter\n59 matching customer reviews\nFrom India"
    assert parse_shown_count(text) == 59
