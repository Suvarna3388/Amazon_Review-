"""Non-English reviews are translated with Amazon's link before reading; 'Clear filter' starts every cycle clean."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_browser as B
from az_common import DEFAULT_SELECTORS as SEL
from az_parsing import parse_reviews_detailed
from fakes import review_html


class El:
    def __init__(self):
        self.shown, self.clicks = True, 0

    def is_displayed(self):
        return self.shown

    def click(self):                                    # a real click on the link; it disappears afterwards
        self.clicks += 1
        self.shown = False


class Driver:
    def __init__(self, translate_links=0, clear_links=0):
        self.translate = [El() for _ in range(translate_links)]
        self.clear = [El() for _ in range(clear_links)]
        self.scripts = []

    def find_elements(self, by, xpath):
        if "Translate review to English" in xpath:
            return [e for e in self.translate if e.shown]
        if "Clear filter" in xpath:
            return [e for e in self.clear if e.shown]
        return []

    def execute_script(self, js, *args):
        self.scripts.append(js)
        if args and "click()" in js:
            args[0].clicks += 1
            args[0].shown = False                       # the link disappears once it was used
        return None


def page_for(driver):
    page = B.LivePage.__new__(B.LivePage)
    page.driver, page.settings, page.diag_dir = driver, {"filter_wait_seconds": 0}, "."
    return page


def test_every_translate_link_is_clicked():
    d = Driver(translate_links=3)
    stats = page_for(d).translate_reviews()
    assert stats == {"clicked": 3, "left": 0} and all(e.clicks == 1 for e in d.translate)


def test_nothing_to_translate_clicks_nothing():
    assert page_for(Driver()).translate_reviews() == {"clicked": 0, "left": 0}


def test_clear_filter_is_pressed_and_section_state_reset():
    old = (B.review_signature, B.wait_for_content)
    B.review_signature, B.wait_for_content = (lambda *a, **k: (0,)), (lambda *a, **k: True)
    try:
        d = Driver(clear_links=1)
        page = page_for(d)
        page._section_state = {"variants": "Colour: Black"}
        assert page.clear_filters({}) is True and d.clear[0].clicks == 1 and page._section_state == {}
        assert any("scrollTo(0, 0)" in js for js in d.scripts)          # back at the top before choosing filters
        assert page.clear_filters({}) is False                          # nothing to clear any more
    finally:
        B.review_signature, B.wait_for_content = old


def test_hidden_original_text_is_ignored_by_the_parser():
    block = review_html(i=1, rating=1, when=date(2026, 11, 30), rid="R1")
    hidden = '<span data-hook="review-body" data-az-hidden="1">मूल हिंदी पाठ</span>'
    at = block.rfind("<", 0, block.index('data-hook="review-body"'))     # start of the real body element
    out = parse_reviews_detailed(block[:at] + hidden + block[at:], SEL)
    assert out["reviews"] and "मूल" not in out["reviews"][0]["Review Description"]
