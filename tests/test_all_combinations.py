"""Every filter combination is read after each star list (Clear filter between them); a locked report file does not
lose the run; star counts fall back to Amazon's per-star review counts when the ratings histogram cannot be read."""
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_collect as C
import az_excel
from fakes import make_list
from test_combinations import CountPage, VER, IMG, full
from test_load_more import SEL, URL, settings


def run(base, sections, options, shown_map=None, **kw):
    page = CountPage({5: base}, sections=sections, shown_map=shown_map)
    page.section_options = options
    res, data = C.scrape_product(page, "boAt", URL, settings(stars=[5], split_include_top_sort=False, **kw), SEL)
    return res, data, page


def test_every_combination_is_read_even_when_the_plain_list_was_complete():
    base = make_list(5, 8, newest=date(2026, 11, 20), step_days=0, prefix="base")    # short list: reaches its end
    sections = {(5, "recent", (VER,)): full("ver", 5), (5, "recent", (IMG,)): full("img", 4),
                (5, "recent", tuple(sorted([VER, IMG]))): full("pair", 3)}
    res, data, page = run(base, sections, {"reviewers": [VER[1]], "media": [IMG[1]]}, shown_map={("recent", ()): 1000})
    reads = [e for e in page.events if e.startswith("section:") and not e.endswith(":[]")]    # (":[]" = the reset)
    assert len(reads) == 3                                       # verified, image/video, both
    assert len(data["reviews"]) == 8 + 5 + 4 + 3                  # whatever they hold is added, de-duplicated
    assert res["status"] == C.SUCCESS and "5-star: end_of_list" in res["stop_reason"]
    assert "3 extra filter lists" in res["combinations"] and "found 12 more reviews" in res["combinations"]


def test_combinations_that_find_nothing_new_are_reported_as_zero_extra():
    base = make_list(5, 8, newest=date(2026, 11, 20), step_days=0, prefix="base")
    same = {(5, "recent", (VER,)): base[:5], (5, "recent", (IMG,)): base[:3]}
    res, data, page = run(base, same, {"reviewers": [VER[1]], "media": [IMG[1]]}, shown_map={("recent", ()): 1000})
    assert len(data["reviews"]) == 8 and "found 0 more reviews" in res["combinations"]


def test_when_full_mode_skips_combinations_for_a_complete_list():
    base = make_list(5, 8, newest=date(2026, 11, 20), step_days=0, prefix="base")
    res, data, page = run(base, {}, {"reviewers": [VER[1]]}, filter_combinations="when_full")
    assert not [e for e in page.events if e.startswith("section:")] and res["combinations"] == "not run"


def test_locked_report_file_is_saved_under_a_new_name(tmp_path):
    target, tmp = tmp_path / "r.xlsx", tmp_path / "r.xlsx.tmp"
    target.write_bytes(b"old")
    tmp.write_bytes(b"new")
    real = os.replace
    az_excel._SAVE_RETRIES, az_excel._SAVE_WAIT = 2, 0

    def locked(a, b):
        if str(b) == str(target):
            raise PermissionError(5, "Access is denied")
        return real(a, b)
    os.replace = locked
    try:
        saved = az_excel._replace_with_retry(str(tmp), str(target))
    finally:
        os.replace = real
    assert saved != str(target) and "(new " in saved and Path(saved).read_bytes() == b"new"
    assert target.read_bytes() == b"old"


def test_unlocked_report_file_is_replaced_normally(tmp_path):
    target, tmp = tmp_path / "r.xlsx", tmp_path / "r.xlsx.tmp"
    tmp.write_bytes(b"new")
    assert az_excel._replace_with_retry(str(tmp), str(target)) == str(target) and target.read_bytes() == b"new"


def test_star_counts_fall_back_to_the_review_counts_amazon_prints_per_star(tmp_path):
    # the fake page has no readable ratings histogram; each star's list shows "<N> matching customer reviews"
    page = CountPage({s: make_list(s, 3, newest=date(2026, 11, 20), step_days=0, prefix=f"s{s}") for s in (5, 4, 3, 2, 1)},
                     shown_map={})
    none = {"counts": {}, "verified": False, "estimated": False, "total_ratings": None, "total_reviews": None,
            "average": None, "percentages": {}}
    old = C.parse_rating_summary
    C.parse_rating_summary = lambda html: dict(none)                    # the page's histogram cannot be read
    try:
        res, data = C.scrape_product(page, "boAt", URL, settings(filter_combinations="when_full"), SEL)
    finally:
        C.parse_rating_summary = old
    counts = (data["summary"] or {}).get("counts") or {}
    assert counts == {5: 3, 4: 3, 3: 3, 2: 3, 1: 3} and res.get("counts_basis") == "reviews"
