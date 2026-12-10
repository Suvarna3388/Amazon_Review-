"""The histogram of the boAt page (4.5, (83) ratings, 71/16/8/2/3 %) is turned into DIFFERENT counts per star,
and five identical 'N customer reviews' numbers are never used as star counts."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
from az_parsing import counts_from_percentages, parse_histogram_text, summary_from_percentages
from fakes import make_list
from test_load_more import LoadMorePage, SEL, URL, settings

PCT = {5: 71, 4: 16, 3: 8, 2: 2, 1: 3}
EXPECTED = {5: 59, 4: 13, 3: 7, 2: 2, 1: 2}

# visible text of the page, one item per line, exactly as the screenshot shows it
VISIBLE = """Customer reviews
4.5
(83)
5 star
71%
4 star
16%
3 star
8%
2 star
2%
1 star
3%
How customer reviews and ratings work
50 customer reviews
"""


def test_counts_differ_per_star_and_add_up_to_83():
    counts = counts_from_percentages(PCT, 83)
    assert counts == EXPECTED and sum(counts.values()) == 83
    assert len(set(counts.values())) > 1


def test_visible_text_gives_percentages_total_and_average():
    h = parse_histogram_text(VISIBLE)
    assert h["pct"] == PCT and h["total"] == 83 and h["average"] == 4.5


def test_rows_on_one_line_and_aria_labels_also_work():
    assert parse_histogram_text("4.5 (83) 5 star 71% 4 star 16% 3 star 8% 2 star 2% 1 star 3%")["pct"] == PCT
    aria = "\n".join(f"{p} percent of reviews have {s} stars" for s, p in PCT.items())
    assert parse_histogram_text(aria + "\n83 global ratings")["pct"] == PCT
    assert parse_histogram_text(aria + "\n83 global ratings")["total"] == 83


def test_summary_from_visible_text_is_flagged_as_estimate():
    h = parse_histogram_text(VISIBLE)
    out = summary_from_percentages(h["pct"], h["total"], h["average"])
    assert out["counts"] == EXPECTED and out["estimated"] is True and out["average"] == 4.5


def _page(shown_values):
    page = LoadMorePage({s: make_list(s, 3, newest=date(2026, 11, 20), step_days=0, prefix=f"s{s}") for s in (5, 4, 3, 2, 1)})
    page.shown_count = lambda: shown_values(page.star)
    return page


def _no_histogram(monkeypatch):
    empty = {"counts": {}, "verified": False, "estimated": False, "total_ratings": None, "total_reviews": None,
             "average": None, "percentages": {}}
    monkeypatch.setattr(C, "parse_rating_summary", lambda html: dict(empty))


def test_identical_counts_on_every_star_list_are_not_used(monkeypatch):
    _no_histogram(monkeypatch)
    res, data = C.scrape_product(_page(lambda star: 50), "boAt", URL, settings(), SEL)
    assert not data["summary"].get("counts")
    assert res["histogram_extracted"] is False
    assert any("same count (50)" in w for w in res["warnings"])


def test_different_counts_per_star_list_are_still_used_as_the_last_resort(monkeypatch):
    _no_histogram(monkeypatch)
    shown = {5: 30, 4: 9, 3: 5, 2: 2, 1: 4}
    res, data = C.scrape_product(_page(lambda star: shown[star]), "boAt", URL, settings(), SEL)
    assert data["summary"]["counts"] == shown and res["histogram_extracted"] is True


def test_live_reading_gives_the_distinct_counts(monkeypatch):
    _no_histogram(monkeypatch)
    page = _page(lambda star: 50)
    page.read_rating_summary = lambda: {"pct": dict(PCT), "total": 83, "average": 4.5}
    res, data = C.scrape_product(page, "boAt", URL, settings(), SEL)
    assert data["summary"]["counts"] == EXPECTED and res["histogram_estimated"] is True
