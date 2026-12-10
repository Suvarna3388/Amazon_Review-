"""Offline stand-ins: synthetic pages that copy the Amazon review markup (data-hook attributes)."""
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

HISTOGRAM = ('<table id="histogramTable">' + "".join(
    f'<tr><td><a aria-label="{s} stars represent {p}% of rating, click to see only {s} star reviews">{s} star</a></td>'
    f'<td>{p}%</td></tr>' for s, p in ((5, 60), (4, 20), (3, 10), (2, 5), (1, 5))) + "</table>")
SUMMARY = ('<div data-hook="rating-out-of-text">4.2 out of 5</div>'
           '<div data-hook="total-review-count">10,000 global ratings</div>')


def review_html(i, rating=5, when=None, rid=None, title=None, body=None, country="India", name=None,
                verified=True, helpful=None):
    when = when or date(2026, 11, 1)
    text_date = f"{when.day} {when.strftime('%B %Y')}"
    return (f'<div id="{rid or f"R{i:04d}"}" data-hook="review" class="a-section review aok-relative">'
            f'<div class="a-profile-content"><span class="a-profile-name">{name or f"User {i}"}</span></div>'
            f'<a data-hook="review-title"><i data-hook="review-star-rating" class="a-icon a-icon-star">'
            f'<span class="a-icon-alt">{rating}.0 out of 5 stars</span></i>'
            f'<span>{title or f"Title {i}"}</span></a>'
            f'<span data-hook="review-date">Reviewed in {country} on {text_date}</span>'
            f'<a data-hook="format-strip">Colour: Black</a>'
            + ('<span data-hook="avp-badge">Verified Purchase</span>' if verified else "")
            + f'<span data-hook="review-body"><span>{body or f"Review body {i} about sound and battery"}'
              f'<span class="a-expander-prompt">Read more</span></span></span>'
            + (f'<span data-hook="helpful-vote-statement">{helpful}</span>' if helpful else "")
            + "</div>")


def page_html(reviews_html, has_next=False, summary=True, title="Amazon.in:Customer reviews: boAt Airdopes"):
    nxt = ('<ul class="a-pagination"><li class="a-disabled">Previous</li><li class="a-last"><a href="#">Next</a></li></ul>'
           if has_next else
           '<ul class="a-pagination"><li class="a-last a-disabled">Next</li></ul>')
    return (f"<html><head><title>{title}</title></head><body><div>Customer reviews</div>"
            + (SUMMARY + HISTOGRAM if summary else "")
            + '<div id="cm_cr-review_list">' + "".join(reviews_html) + "</div>" + nxt
            + '<div data-hook="cmps-review"><span data-hook="review-date">Reviewed in the United States on'
              " January 5, 2026</span></div></body></html>")


class FakePage:
    """Same interface as az_browser.LivePage. `lists` maps star -> list of review dicts (newest first);
    10 reviews per page, like Amazon. `blocked_star` / `login_star` make that star's pages a robot-check/sign-in."""

    def __init__(self, lists, per_page=10, blocked_star=None, login_star=None, no_histogram=False):
        self.lists, self.per_page = lists, per_page
        self.blocked_star, self.login_star, self.no_histogram = blocked_star, login_star, no_histogram
        self.opened, self.url, self.title = [], "", ""
        self.diag = []

    def text(self):
        return ""

    def snapshot(self, tag):
        self.diag.append(tag)
        return f"diag/{tag}"

    def open(self, url):
        self.opened.append(url)
        q = parse_qs(urlsplit(url).query)
        star = {"one_star": 1, "two_star": 2, "three_star": 3, "four_star": 4, "five_star": 5}.get(
            (q.get("filterByStar") or [""])[0])
        page = int(q.get("pageNumber", ["1"])[0])
        self.url = url
        if star is not None and star == self.blocked_star:
            html = "<html><head><title>Robot Check</title></head><body>Enter the characters you see below</body></html>"
            self.title = "Robot Check"
            return {"ok": True, "final_url": url, "title": "Robot Check", "html": html,
                    "text": "Enter the characters you see below", "reason": ""}
        if star is not None and star == self.login_star:
            html = "<html><head><title>Amazon Sign-In</title></head><body>Email or mobile phone number password</body></html>"
            return {"ok": True, "final_url": "https://www.amazon.in/ap/signin?x=1", "title": "Amazon Sign-In",
                    "html": html, "text": "Email or mobile phone number password", "reason": ""}
        if star is None:                                  # unfiltered first page: histogram + some reviews
            allr = sorted([r for v in self.lists.values() for r in v], key=lambda r: r["when"], reverse=True)[:10]
            items = allr
            has_next = False
        else:
            lst = self.lists.get(star, [])
            items = lst[(page - 1) * self.per_page: page * self.per_page]
            has_next = page * self.per_page < len(lst) and page < 10
        html = page_html([review_html(**r) for r in items], has_next, summary=not self.no_histogram and page == 1)
        self.title = "Amazon.in:Customer reviews: boAt Airdopes"
        return {"ok": True, "final_url": url, "title": self.title, "html": html, "text": "Customer reviews",
                "reason": ""}


def make_list(star, n, newest=date(2026, 11, 20), step_days=1, prefix=None):
    """n reviews for one star, newest first, one every `step_days` days."""
    return [{"i": star * 1000 + k, "rating": star, "when": newest - timedelta(days=k * step_days),
             "rid": f"R{prefix or star}x{k:04d}"} for k in range(n)]
