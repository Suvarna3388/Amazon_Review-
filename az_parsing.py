
# Amazon v1 (histogram fix)
"""
Pure parsing logic for Amazon review pages (no Selenium) so it can be unit-tested offline.

Amazon review markup is stable because it is keyed on `data-hook` attributes:
    [data-hook="review"]                 one review block (its id is the review id, e.g. "R2ABC...")
    [data-hook="review-star-rating"]     "5.0 out of 5 stars"
    [data-hook="review-title"]           title (the star text is nested inside; it is removed)
    [data-hook="review-body"]            review text
    [data-hook="review-date"]            "Reviewed in India on 5 November 2025"
    [data-hook="format-strip"]           "Colour: Black | Size: ..."
    [data-hook="avp-badge"]              "Verified Purchase"
    [data-hook="helpful-vote-statement"] "12 people found this helpful"
Every selector is configurable in az_config.json. Reviews dated by Amazon always carry an exact day, so
(unlike other sites) no relative / approximate dates need to be guessed.
"""
import html as _html
import importlib.util
import re
from datetime import date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

# lxml is optional and faster; Python's built-in html.parser is used when it is not installed.
_PARSER = "lxml" if importlib.util.find_spec("lxml") else "html.parser"
NA = "N/A"

# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #
STAR_WORDS = {1: "one_star", 2: "two_star", 3: "three_star", 4: "four_star", 5: "five_star"}
_AMAZON_DOMAIN = re.compile(r"(amazon\.(?:com\.[a-z]{2}|co\.[a-z]{2}|[a-z]{2,3}))$", re.I)


def marketplace_host(url_or_host, default="www.amazon.in"):
    """'https://smile.amazon.com/x/dp/..' -> 'www.amazon.com'. Falls back to `default`."""
    host = (urlsplit(str(url_or_host)).hostname or str(url_or_host) or "").lower()
    m = _AMAZON_DOMAIN.search(host)
    return "www." + m.group(1) if m else default


def build_review_url(host, asin, star=None, page=1, sort_by="recent", extra=None):
    """Reviews list URL: /product-reviews/<ASIN>/?filterByStar=<n>_star&sortBy=recent&pageNumber=N"""
    q = {"ie": "UTF8", "reviewerType": "all_reviews", "sortBy": sort_by, "pageNumber": str(int(page))}
    if star:
        q["filterByStar"] = STAR_WORDS[int(star)]
    q.update({str(k): str(v) for k, v in (extra or {}).items()})
    from urllib.parse import urlencode
    return f"https://{host}/product-reviews/{asin}/?{urlencode(q)}"


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #
_FULL_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y",
                      "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d %B, %Y")
_REVIEWED_IN = re.compile(r"reviewed\s+in\s+(?:the\s+)?(.+?)\s+on\s+(.+)$", re.I)


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else None


def parse_iso_date(value):
    """'2026-01-01' -> date. Raises ValueError with a clear message."""
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"invalid date {value!r}: use YYYY-MM-DD (e.g. 2026-01-01)") from None


def split_review_date(raw):
    """'Reviewed in India on 5 November 2025' -> ('India', '5 November 2025'). Plain dates -> ('', text)."""
    text = re.sub(r"\s+", " ", str(raw or "").replace("\xa0", " ")).strip()
    m = _REVIEWED_IN.search(text)
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", text)


def parse_review_date(raw, today=None):
    """Interpret the date text Amazon displays. Returns
    {'display', 'earliest', 'latest', 'precision', 'exact', 'source'} (same shape the Excel writer uses).
    Amazon shows an exact day, so precision is 'day' whenever the text is understood, else 'none'."""
    _, core = split_review_date(raw)
    core = re.sub(r"^[\W_]+|[\W_]+$", "", core).strip()
    out = {"display": core or NA, "earliest": None, "latest": None, "precision": "none",
           "exact": False, "source": "none"}
    if not core or core.upper() == NA:
        out["display"] = NA
        return out
    for fmt in _FULL_DATE_FORMATS:
        try:
            d = datetime.strptime(core, fmt).date()
        except ValueError:
            continue
        out.update(display=d.strftime("%b %d, %Y"), earliest=d, latest=d, precision="day", exact=True,
                   source="absolute")
        return out
    return out


def window_state(earliest, latest, start, end):
    """Where does the possible-date range sit relative to the inclusive window [start, end]?
    'in' | 'before' | 'after' | 'uncertain' | 'undated'"""
    earliest, latest = _as_date(earliest), _as_date(latest)
    if earliest is None or latest is None:
        return "undated"
    if start and latest < start:
        return "before"
    if end and earliest > end:
        return "after"
    if (start is None or earliest >= start) and (end is None or latest <= end):
        return "in"
    return "uncertain"


def _iso_to_date(v):
    try:
        return date.fromisoformat(str(v)) if v not in (None, "", NA) else None
    except ValueError:
        return None


def review_window_state(r, start, end):
    return window_state(_iso_to_date(r.get("Date Earliest")), _iso_to_date(r.get("Date Latest")), start, end)


def date_status_text(precision, state=None):
    if precision == "day":
        return "Exact"
    if precision == "none":
        return "Unknown date"
    return f"Uncertain - only the {precision} is known"


# --------------------------------------------------------------------------- #
# Review parsing
# --------------------------------------------------------------------------- #
def _clean(text):
    text = _html.unescape(_html.unescape(text or "")).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _first(el, selectors):
    for s in selectors or []:
        try:
            found = el.select_one(s)
        except Exception:
            continue
        if found is not None:
            return found
    return None


def _star(text):
    m = re.search(r"([1-5](?:[.,]\d)?)\s*(?:out of|von|sur|su|de|/)\s*5", text or "", re.I) or \
        re.search(r"\b([1-5](?:[.,]0)?)\b", text or "")
    return int(float(m.group(1).replace(",", "."))) if m else None


def _star_from_class(el):
    """The star count written in the icon's CSS class ('a-star-5', 'a-star-4-5' -> 4), a cross-check of the text."""
    if el is None:
        return None
    for node in [el] + list(el.select("[class*=a-star]")):
        m = re.search(r"a-star-(?:small-|mini-|medium-)?([1-5])(?:-5)?\b", " ".join(node.get("class", [])))
        if m:
            return int(m.group(1))
    return None


def _helpful(text):
    t = (text or "").lower()
    if not t.strip():
        return 0
    if re.search(r"\b(one|1)\s+person\b", t):
        return 1
    m = re.search(r"([\d,]+)\s+(?:people|persons|customers)", t)
    return int(m.group(1).replace(",", "")) if m else None


def _title_text(node):
    """Title without the nested '5.0 out of 5 stars' icon text."""
    node = BeautifulSoup(str(node), _PARSER)
    for junk in node.select(".a-icon-alt, i, .a-icon"):
        junk.decompose()
    return _clean(node.get_text(" "))


def _body_text(node):
    for junk in node.select(".a-expander-prompt, .a-expander-collapsed-height-prompt, script, style"):
        junk.decompose()
    return _clean(node.get_text(" ")).replace("Read more", "").replace("Read less", "").strip()


def _variant_text(node):
    return " | ".join(_clean(x) for x in node.get_text("|").split("|") if _clean(x)) if node is not None else ""


def _rating_text(el):
    """'5.0 out of 5 stars' as text; the new review layout keeps it only in an aria-label."""
    text = el.get_text(" ") if el is not None else ""
    if _star(text) is not None:
        return text
    labels = [el.get("aria-label") or ""] + [x.get("aria-label") or "" for x in el.select("[aria-label]")]
    return " ".join(l for l in labels if l) or text


def parse_review_block(block, sel, today=None):
    rating_el, title_el = _first(block, sel.get("rating")), _first(block, sel.get("title"))
    body_el, user_el = _first(block, sel.get("body")), _first(block, sel.get("username"))
    date_el, var_el = _first(block, sel.get("date")), _first(block, sel.get("variant"))
    verified_el, helpful_el = _first(block, sel.get("verified")), _first(block, sel.get("helpful"))
    country, date_text = split_review_date(date_el.get_text(" ") if date_el else "")
    d = parse_review_date(date_text)
    title = _title_text(title_el) if title_el else ""
    body = _body_text(body_el) if body_el else ""
    verified_text = verified_el.get_text(" ") if verified_el else ""
    return {
        "Review ID": block.get("data-review-id") or block.get("id") or "",
        "User Name": _clean(user_el.get_text(" ")) if user_el else NA,
        "Ratings": _star(_rating_text(rating_el)) if rating_el else None,
        "Rating Class": _star_from_class(rating_el),
        "Short Review": title or NA,
        "Review Description": body or NA,
        "Date": d["display"],
        "Date Earliest": d["earliest"].isoformat() if d["earliest"] else "",
        "Date Latest": d["latest"].isoformat() if d["latest"] else "",
        "Date Precision": d["precision"],
        "Date Status": date_status_text(d["precision"]),
        "Variant": _variant_text(var_el) or NA,
        "Location": country or NA,
        "Helpful Votes": _helpful(helpful_el.get_text(" ")) if helpful_el else 0,
        "Verified Purchase": "Yes" if "verified" in verified_text.lower() else "No",
        "Truncated": False,
    }


def is_valid_review(r):
    """A record counts only if it has a 1-5 rating, a date and real text."""
    rated = isinstance(r.get("Ratings"), int) and 1 <= r["Ratings"] <= 5
    return rated and r.get("Date") not in (None, "", NA) and (
        r.get("Review Description") != NA or r.get("Short Review") != NA)


def parse_reviews_detailed(html, selectors, today=None):
    """{'reviews': valid records, 'detected': blocks seen, 'invalid': dropped, 'tier': ...}.
    Only [data-hook="review"] blocks of the page's own review list are read; 'Top reviews from other
    countries' use a different hook (cmps-review) and are not mixed in."""
    soup = BeautifulSoup(html or "", _PARSER)
    for hidden in soup.select("[data-az-hidden]"):          # e.g. the original-language text under a translated review
        hidden.decompose()
    blocks = []
    for bs in selectors.get("review_block", []):
        try:
            blocks = soup.select(bs)
        except Exception:
            blocks = []
        if blocks:
            break
    recs = [parse_review_block(b, selectors, today) for b in blocks]
    good = [r for r in recs if is_valid_review(r)]
    return {"reviews": good, "detected": len(blocks), "invalid": len(recs) - len(good),
            "tier": "data-hook" if blocks else "none"}


def parse_reviews(html, selectors):
    d = parse_reviews_detailed(html, selectors)
    return d["reviews"], d["tier"]


def review_key(r):
    """Identity of a review: Amazon's review id when present, else name + title + start of text."""
    if r.get("Review ID"):
        return ("id", r["Review ID"])
    return (r["User Name"], r["Short Review"], r["Review Description"][:60])


def has_next_page(html, selectors=None):
    """True when the pagination bar offers an enabled 'Next page' link."""
    soup = BeautifulSoup(html or "", _PARSER)
    last = soup.select_one("ul.a-pagination li.a-last")
    if last is not None:
        return "a-disabled" not in (last.get("class") or []) and last.find("a") is not None
    for s in (selectors or {}).get("next_page", []):
        try:
            if soup.select_one(s) is not None:
                return True
        except Exception:
            pass
    return False


def is_sorted_recent(reviews, tolerance=0.9):
    ds = [d for d in (_iso_to_date(r.get("Date Latest")) for r in reviews) if d]
    if len(ds) < 3:
        return None
    return sum(1 for a, b in zip(ds, ds[1:]) if a >= b) / (len(ds) - 1) >= tolerance


# --------------------------------------------------------------------------- #
# Rating summary. Amazon's histogram shows PERCENTAGES per star; exact counts are only shown on the
# per-star filtered lists ("1,234 global ratings | 345 global reviews"). Percentages x total ratings give
# ESTIMATED counts, flagged as such.
# --------------------------------------------------------------------------- #
def _to_int(s):
    try:
        return int(str(s).replace(",", "").replace(".", "").strip())
    except ValueError:
        return None


# aria-labels on the histogram rows, e.g.
#   aria-label="5 stars represent 71% of ratings"     (plural "stars represent")
#   aria-label="1 star represents 3% of ratings"      (singular "star represents")
#   aria-label="4.5 out of 5 stars, 83 ratings"
_ARIA_PCT = re.compile(r"\b([1-5])\s*stars?\s+represents?\s+(\d{1,3})\s*%", re.I)
_ARIA_TOTAL = re.compile(r"out of 5 stars,?\s*([\d,]+)\s*(?:global\s+)?ratings?", re.I)


def parse_aria_histogram(html):
    """Exact star percentages + total ratings read from the histogram aria-labels (unambiguous, so it is
    tried before the fuzzy text parsing). Returns {'pct': {5: 71, ...}, 'total': int|None, 'average': float|None}."""
    pct = {}
    for m in _ARIA_PCT.finditer(html or ""):
        pct.setdefault(int(m.group(1)), int(m.group(2)))
    t = _ARIA_TOTAL.search(html or "")
    a = re.search(r"([1-5](?:\.\d)?)\s+out of 5 stars", html or "", re.I)
    return {"pct": dict(sorted(pct.items())),
            "total": _to_int(t.group(1)) if t else None,
            "average": float(a.group(1)) if a else None}


def parse_filter_counts(text):
    """'1,234 global ratings | 345 global reviews' -> (ratings, reviews) (either may be None)."""
    t = re.sub(r"\s+", " ", text or "")
    r = re.search(r"([\d,]+)\s+(?:global\s+|total\s+)?ratings?", t, re.I)
    v = re.search(r"([\d,]+)\s+(?:global\s+)?(?:with\s+)?reviews?", t, re.I)
    return (_to_int(r.group(1)) if r else None, _to_int(v.group(1)) if v else None)


def counts_from_percentages(percentages, total):
    """Star counts from Amazon's whole-number percentages and the total number of ratings.
    count = percentage x total / 100, rounded so that the five counts add up to exactly `total` (largest remainder).
    Amazon rounds each percentage to a whole number, so every count can be off by up to about half a percent of the
    total: these are estimates."""
    weights = {s: max(float(p), 0.0) for s, p in percentages.items()}
    whole = sum(weights.values())
    if not weights or whole <= 0 or not total:
        return {}
    exact = {s: w / whole * total for s, w in weights.items()}
    counts = {s: int(v) for s, v in exact.items()}
    left = int(total) - sum(counts.values())
    for s in sorted(exact, key=lambda k: exact[k] - counts[k], reverse=True)[:max(left, 0)]:
        counts[s] += 1
    return dict(sorted(counts.items()))


def summary_from_percentages(percentages, total, average=None):
    """The same dict parse_rating_summary returns, built from percentages + total (e.g. read from the live page)."""
    pct = {int(k): int(v) for k, v in percentages.items()}
    out = {"counts": {}, "percentages": dict(sorted(pct.items())), "total_ratings": total, "total_reviews": None,
           "verified": False, "estimated": False, "average": average}
    if len(pct) == 5 and 95 <= sum(pct.values()) <= 105 and total:
        out["counts"] = counts_from_percentages(pct, int(total))
        out["estimated"] = True
        if out["average"] is None:
            out["average"] = round(sum(k * v for k, v in out["counts"].items()) / max(sum(out["counts"].values()), 1), 2)
    return out


def parse_histogram_text(text):
    """Read the histogram the way a person does, from the VISIBLE text of the reviews page (plus aria-labels).
    Handles '5 star 71%' on one line or on separate lines, 'N percent of reviews have 5 stars', the '(83)' that
    follows the average ('4.5 (83)') and sentences like '83 global ratings'.
    Returns {'pct': {5: 71, ...}, 'total': int|None, 'average': float|None}; 'pct' only holds the stars found."""
    flat = re.sub(r"\s+", " ", (text or "").replace("\xa0", " "))
    pct = {}
    # aria-label wording first ("5 stars represent 71%" / "1 star represents 3%"): it cannot be confused with the
    # hidden accessibility text that lists every percentage ("5 star 4 star ... 71% 16% 8% 2% 3%")
    for m in re.finditer(r"\b([1-5])\s*[- ]?stars?\s+represents?\s+(\d{1,3})\s*%", flat, re.I):
        pct.setdefault(int(m.group(1)), int(m.group(2)))
    if len(pct) < 5:
        for m in re.finditer(r"\b([1-5])\s*[- ]?stars?\b\s*[:\-]?\s*(\d{1,3})\s*%", flat, re.I):
            pct.setdefault(int(m.group(1)), int(m.group(2)))
    if len(pct) < 5:
        for m in re.finditer(r"(\d{1,3})\s*(?:%|percent)\s+of\s+(?:reviews|ratings)\s+(?:have|are)\s+([1-5])\s*[- ]?stars?",
                             flat, re.I):
            pct.setdefault(int(m.group(2)), int(m.group(1)))
    if len(pct) == 5 and not (95 <= sum(pct.values()) <= 105):
        pct = {}   # garbage (e.g. matched hidden text); let the caller use another source
    total = None
    for pat in (r"([\d,]{1,12})\s+(?:global\s+|total\s+)?ratings?\b",
                r"(?:based on|from)\s+([\d,]{1,12})\s+(?:customer\s+)?ratings?",
                r"\b[1-5]\.\d\b(?:\s*out of 5(?:\s*stars?)?)?[^()%]{0,120}?\(\s*([\d,]{1,12})\s*\)"):
        m = re.search(pat, flat, re.I)
        if m and _to_int(m.group(1)):
            total = _to_int(m.group(1))
            break
    average = None
    m = re.search(r"\b([1-5](?:\.\d)?)\s+out of 5", flat, re.I) or re.search(r"\b([1-5]\.\d)\b[^()%]{0,120}?\(\s*[\d,]+\s*\)", flat)
    if m:
        try:
            average = float(m.group(1))
        except ValueError:
            pass
    return {"pct": dict(sorted(pct.items())), "total": total, "average": average}


def parse_rating_summary(html_or_text):
    """{'counts': {1..5: n} | {}, 'percentages', 'total_ratings', 'total_reviews', 'average',
        'verified' (exact counts), 'estimated' (counts derived from percentages)}"""
    raw = html_or_text or ""
    out = {"counts": {}, "percentages": {}, "total_ratings": None, "total_reviews": None, "verified": False,
           "estimated": False, "average": None}

    # 1) Best source: the histogram aria-labels in the page HTML (exact percentages + total ratings).
    aria = parse_aria_histogram(raw)
    if len(aria["pct"]) == 5 and aria["total"] and 95 <= sum(aria["pct"].values()) <= 105:
        out["percentages"] = aria["pct"]
        out["total_ratings"] = aria["total"]
        out["counts"] = counts_from_percentages(aria["pct"], aria["total"])
        out["estimated"] = True
        out["average"] = aria["average"]
        if out["average"] is None:
            out["average"] = round(sum(s * c for s, c in out["counts"].items()) / max(aria["total"], 1), 2)
        return out

    # 2) Fallback: visible text.
    text = BeautifulSoup(raw, _PARSER).get_text("\n") if "<" in raw[:2000] else raw
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"([\d.]+)\s+out of 5", flat, re.I)
    if m:
        try:
            out["average"] = float(m.group(1))
        except ValueError:
            pass
    out["total_ratings"], out["total_reviews"] = parse_filter_counts(flat)
    if not out["total_ratings"]:
        # the page header "3.9 (9,525)" (average, stars, then the number of ratings in brackets)
        m = re.search(r"\b[1-5]\.\d\b[^()]{0,160}?\(\s*([\d,]{1,12})\s*\)", flat, re.I) or \
            re.search(r"(?:based on|from)\s+([\d,]+)\s+(?:customer\s+)?ratings?", flat, re.I)
        if m:
            out["total_ratings"] = _to_int(m.group(1))
    pct = {}
    for m in re.finditer(r"([1-5])\s*stars?\s+represents?\s+(\d{1,3})\s*%", raw, re.I):
        pct.setdefault(int(m.group(1)), int(m.group(2)))
    if len(pct) < 5:
        for m in re.finditer(r"(\d{1,3})\s*%\s+of\s+reviews\s+have\s+([1-5])\s+stars?", raw, re.I):
            pct.setdefault(int(m.group(2)), int(m.group(1)))
    if len(pct) < 5:
        for m in re.finditer(r"\b([1-5])\s*[- ]?stars?\s*(\d{1,3})\s*%", flat, re.I):
            pct.setdefault(int(m.group(1)), int(m.group(2)))
    if len(pct) == 5 and 95 <= sum(pct.values()) <= 105:
        out["percentages"] = dict(sorted(pct.items()))
        if out["total_ratings"]:
            out["counts"] = counts_from_percentages(out["percentages"], out["total_ratings"])
            out["estimated"] = True
            if out["average"] is None:
                out["average"] = round(sum(s * c for s, c in out["counts"].items()) / max(sum(out["counts"].values()), 1), 2)
    return out


def parse_star_counts(text):
    return parse_rating_summary(text)["counts"], None


# --------------------------------------------------------------------------- #
# What kind of page is this? (used when no reviews were found)
# --------------------------------------------------------------------------- #
_BLOCK_PHRASES = (
    "enter the characters you see below", "type the characters you see in this image",
    "not a robot", "to discuss automated access", "sorry, we just need to make sure",
    "robot check", "automated access", "api-services-support@amazon", "verify you are human",
    "unusual traffic",
)
_NOT_FOUND_PHRASES = ("page not found", "we couldn't find that page", "looking for something?",
                      "dogs of amazon", "the web address you entered is not a functioning page",
                      "currently unavailable")
_NO_REVIEW_PHRASES = ("no customer reviews", "there are no customer reviews", "no reviews", "0 global ratings",
                      "0 reviews", "no review")


def classify_page(url, title, text, reviews_detected=0):
    """Returns (state, reason). state: ok | blocked | login_required | not_found | empty | unknown."""
    low = f"{title or ''}\n{text or ''}".lower()
    if reviews_detected > 0:
        return "ok", ""
    path = urlsplit(url or "").path.lower()
    if "/ap/signin" in path or "/ap/mfa" in path or "/ap/cvf" in path or \
            ("sign in" in (title or "").lower() and "password" in low and "email or mobile" in low):
        return "login_required", "Amazon redirected to its sign-in page (the session is not logged in)"
    for p in _BLOCK_PHRASES:
        if p in low:
            return "blocked", f"Amazon verification / robot-check page detected ('{p}')"
    for p in _NOT_FOUND_PHRASES:
        if p in low:
            return "not_found", f"error / missing page ('{p}')"
    for p in _NO_REVIEW_PHRASES:
        if p in low:
            return "empty", "reviews page loaded but shows no reviews for this filter"
    if "customer reviews" in low or "global ratings" in low or "reviews" in (title or "").lower():
        return "empty", "reviews page loaded but contains no review entries"
    return "unknown", "page loaded but is not recognisable as an Amazon reviews page"


# --------------------------------------------------------------------------- #
# Negative-review keyword classification
# --------------------------------------------------------------------------- #
KEYWORD_PATTERNS = {
    "Connectivity": r"\b(connect(ion|ivity)?|not\s*connected|unable\s*to\s*connect|bad\s*connectivity)\b",
    "Device disconnection": r"\bdisconnect(ion|ing|s|ed)?\b",
    "EQ Customization": r"\b(eq|equali[sz]er)\b",
    "Login": r"\b(login|log\s*in|sign\s*in|otp)\b",
    "Location Permission": r"\b(location|gps|geolocation)\b",
    "Sound Quality": r"\b(sound|audio)(\s*quality)?\b",
    "Phone becoming silent": r"\bsilent\b",
    "Vibration Mode": r"\b(vibration\s*mode|viberation\s*mode|vibrate|vibrates)\b",
    "SKU Not supported": r"can'?t\s*connect.*app|\bnot\s*(support(ed)?|show(n|ing)|found|recogni[sz]ed|compatible)\b.{0,15}\bapp\b",
    "In Ear Detection (Dev)": r"in[\s-]*ear\s*detection|ear\s*direction",
    "Auto Pause (dev)": r"\b(auto.{0,10}pause|pause.{0,10}auto)\b",
    "Positive Feedback": r"(?<!not\s)(?<!no\s)(?<!never\s)\b(super|good|nice|best)\b",
    "Powering off (Device)": r"\b(auto\s*on\s*off|powering\s*off|power(s|ing)?\s*off)\b",
    "Crash": r"\b(crash(es|ed|ing)?|hang(s|ing)?)\b",
    "Package box (Device)": r"\b(open\s*box|package\s*box)\b",
    "Battery": r"\b(battery|battery\s*(percentage|level))\b",
    "Calibration": r"\b(calibration|3d)\b",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in KEYWORD_PATTERNS.items()}


def classify_review(text):
    """Return (reason_string, consolidated_reason)."""
    found = [k for k, p in _COMPILED.items() if p.search(text or "")]
    reason = ", ".join(found) if found else "Generic Comments"
    if len(found) > 1:
        return reason, "Decision yet to be confirmed"
    return reason, (found[0] if found else "Generic Comments")


_SHOWN_PATTERNS = (
    re.compile(r"^\s*([\d,]+)\s+matching\s+customer\s+reviews?\s*$", re.I | re.M),    # "59 matching customer reviews"
    re.compile(r"^\s*([\d,]+)\s+(?:customer|global)\s+reviews?\s*$", re.I | re.M),      # "3,358 customer reviews"
    re.compile(r"\bof\s+([\d,]+)\s+reviews?\b", re.I),                                  # "1-10 of 3,358 reviews"
    re.compile(r"^\s*([\d,]+)\s+(?:total\s+)?reviews?\s*$", re.I | re.M),
)


def parse_shown_count(text):
    """The number Amazon prints under the dropdowns for the filters currently chosen ('3,358 customer reviews').
    None when the page shows no such line."""
    for pat in _SHOWN_PATTERNS:
        m = pat.search(text or "")
        if m:
            try:
                return int(m.group(1).replace(",", ""))
            except ValueError:
                continue
    return None
