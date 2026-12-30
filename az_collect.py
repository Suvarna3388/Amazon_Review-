# Amazon v3
"""Collect Amazon reviews for one product and one date window.

Amazon lists reviews at   /product-reviews/<ASIN>/?filterByStar=<n>_star&sortBy=recent&pageNumber=N
and serves at most 10 pages of 10 reviews for every filter/sort list. To get past that cap the scraper reads
each star filter (5,4,3,2,1) separately, newest first, and stops each list as soon as it reaches a review
older than the start date. Each list that hits the 10-page cap while still inside the date window is reported
as incomplete (-> status 'partial'); nothing is guessed or invented.

With "filter_combinations": "all" every combination of the five dropdowns is opened (128 lists: Sort by x
Reviewers x Stars x Variant x Media). Each is read until 'Show 10 more reviews' is gone, then the filter is cleared
and the next one is opened. A list whose contents do not match its filter is not used.
"""
import itertools
import logging
import re
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from az_parsing import (summary_from_percentages, parse_histogram_text, build_review_url, classify_page, has_next_page, is_sorted_recent, marketplace_host,
                        parse_iso_date, parse_rating_summary, parse_reviews_detailed, review_key,
                        review_window_state)
from request_flow import extract_asin

log = logging.getLogger("az")

SUCCESS, PARTIAL, NO_REVIEWS = "success", "partial", "no_reviews"
NAV_FAILED, BLOCKED, ERROR = "navigation_failed", "blocked", "error"
ALL_STATUSES = (SUCCESS, PARTIAL, NO_REVIEWS, NAV_FAILED, BLOCKED, ERROR)
OK_STATUSES = (SUCCESS, PARTIAL)

STOP = threading.Event()          # set by run_request on SIGINT/SIGTERM: finish with what was collected

# per-star stop reasons that mean the list was read completely
COMPLETE_STOPS = ("reached_start_date", "end_of_list", "max_reviews", "split_complete")


def new_result(name, url):
    return {
        "product": name, "url": url, "final_url": "", "page_title": "", "asin": "", "marketplace": "",
        "status": ERROR, "failure_reason": "",
        "review_elements_detected": 0, "valid_reviews": 0, "invalid_reviews": 0, "truncated_reviews": 0,
        "positive_reviews": 0, "negative_reviews": 0, "negative_rows_written": 0,
        "histogram_extracted": False, "histogram_verified": False, "histogram_estimated": False,
        "total_ratings_on_page": None, "total_reviews_on_page": None,
        "pagination_attempted": False, "pagination_mode": "page_number", "pages_loaded": 0,
        "sorted_recent": None, "parser_tier": "",
        "date_start": "", "date_end": "", "reviews_scanned": 0, "reviews_in_range": 0,
        "reviews_date_uncertain": 0, "reviews_before_range": 0, "reviews_after_range": 0, "reviews_undated": 0,
        "stop_reason": "", "coverage": "", "stars": [],
        "warnings": [], "notes": [], "diagnostics": "", "pagination_checks": [],
    }


def get_window(settings):
    """(start, end) dates from settings['start_date'] / ['end_date'] (ISO strings), None = open."""
    return tuple(parse_iso_date(settings[k]) if settings.get(k) else None for k in ("start_date", "end_date"))


def _expired(deadline):
    return bool(deadline and time.time() > deadline)


def _name(star):
    """'5-star' for a star list, or the section name ('Positive reviews')."""
    return star if isinstance(star, str) else f"{star}-star"


def _ingest(reviews, star, window, include_uncertain, by_key, info, older_streak):
    """Sort a batch of parsed reviews into kept / seen-but-not-reported. Returns (new_count, saw_older, streak)."""
    start, end = window
    new_count, saw_older = 0, False
    for r in reviews:
        key = review_key(r)
        if key in by_key:
            continue
        new_count += 1
        info["scanned"] += 1
        st = review_window_state(r, start, end)
        if st == "in" or (st == "uncertain" and include_uncertain):
            r["Source Sections"] = _name(star)
            by_key[key] = r
            info["kept"] += 1
            older_streak = 0
        else:
            by_key[key] = None                      # remembered as seen, never reported
            if st == "before":
                info["before"] += 1
                older_streak += 1
                saw_older = True
            elif st == "after":
                info["after"] += 1
                older_streak = 0
            elif st == "undated":
                info["undated"] += 1
            else:
                info["uncertain"] += 1
    return new_count, saw_older, older_streak


def _star_check(reviews, star):
    """Ratings seen on a list that should only hold `star`-star reviews: ({rating: n}, {wrong rating: n})."""
    seen = {}
    for r in reviews:
        if isinstance(r.get("Ratings"), int):
            seen[r["Ratings"]] = seen.get(r["Ratings"], 0) + 1
    return seen, {k: v for k, v in seen.items() if k != star}


def _read_loaded_list(page, html, star, selectors, settings, window, include_uncertain, by_key, info, deadline,
                      by_date=True, label=""):
    """Read the list currently shown (`html`), clicking 'Show 10 more reviews' until the button is gone, the start
    date is reached (only for newest-first lists), or a safety limit is hit. Returns the stop reason."""
    start, _ = window
    cap = max(int(settings.get("list_cap", 100)), 10)
    max_clicks = max(int(settings.get("max_load_more_clicks", 30)), 1)
    streak_limit = max(int(settings.get("date_stop_streak", 10)), 1)
    max_reviews = int(settings.get("max_reviews", 0) or 0)
    to_end = bool(settings.get("read_to_end", True))
    older_streak, sorted_flags, shown_before, past_start = 0, [], 0, False
    tag = f"{_name(star)} {label}".strip()
    for step in range(max_clicks + 1):
        info["pages"] += 1
        parsed = parse_reviews_detailed(html, selectors)
        info["detected"] = max(info["detected"], parsed["detected"])
        info["invalid"] = max(info["invalid"], parsed["invalid"])
        if not parsed["reviews"]:
            if step == 0:
                state, reason = classify_page(getattr(page, "url", ""), getattr(page, "title", ""),
                                              page.text() if hasattr(page, "text") else "", 0)
                if state in ("blocked", "login_required"):
                    info["detail"] = reason
                    return state
                if state in ("not_found", "unknown"):
                    info["detail"] = reason
                    return "navigation_failed"
            return "reached_start_date" if past_start else "end_of_list"     # no reviews for this filter (or the list is over)
        if by_date:
            sorted_flags.append(is_sorted_recent(parsed["reviews"]))
        new_count, saw_older, older_streak = _ingest(parsed["reviews"], star, window, include_uncertain, by_key,
                                                     info, older_streak)
        dates = [r.get("Date Latest") for r in parsed["reviews"] if r.get("Date Latest")]
        log.info("[%s] %d reviews on the page (%d new), kept so far %d, oldest date seen %s", tag,
                 len(parsed["reviews"]), new_count,
                 info["kept"], min(dates) if dates else "n/a")
        if by_date:
            info["sorted"] = all(f is not False for f in sorted_flags)
        if max_reviews and sum(1 for v in by_key.values() if v) >= max_reviews:
            return "max_reviews"
        # newest-first list: the first review older than the start date means everything after it is older too
        if to_end:                  # keep clicking to the end; only remember that the start date was passed
            if by_date and start and sorted_flags[-1] is not False:
                past_start = past_start or any(review_window_state(r, *window) == "before" for r in parsed["reviews"])
        elif by_date and ((start and saw_older and sorted_flags[-1] is not False) or older_streak >= streak_limit):
            log.info("[%s] a review older than %s appeared in the newest-first list: everything after it is older, "
                     "so this list is finished", tag, start)
            return "reached_start_date"
        if step > 0 and len(parsed["reviews"]) <= shown_before:
            info["detail"] = "'Show more reviews' added nothing new"
            return "no_new_reviews"
        shown_before = len(parsed["reviews"])
        if STOP.is_set() or _expired(deadline):
            return "interrupted"
        more = page.load_more_reviews(selectors)
        if not more.get("clicked"):
            log.info("[%s] no 'Show 10 more reviews' button any more (%d reviews on the page)", tag,
                     len(parsed["reviews"]))
            if past_start:
                return "reached_start_date"
            return "page_cap" if len(parsed["reviews"]) >= cap else "end_of_list"
        html = more.get("html", "")
    return "reached_start_date" if past_start else "page_cap"


# The five dropdowns: (name on Amazon, URL value)
_SORTS = (("Top reviews", "helpful"), ("Most recent", "recent"))
_REVIEWERS = (("All reviewers", "all_reviews"), ("Verified purchase only", "avp_only_reviews"))
_STARS = (("All stars", "all_stars", None), ("5 star only", "five_star", 5), ("4 star only", "four_star", 4),
          ("3 star only", "three_star", 3), ("2 star only", "two_star", 2), ("1 star only", "one_star", 1),
          ("Positive reviews", "positive", None), ("Critical reviews", "critical", None))
_VARIANTS = (("All variants", "all_formats"), ("This variant", "current_format"))
_MEDIA = (("All text, image and video reviews", "all_contents"),
          ("Image and video reviews only", "media_reviews_only"))
_RATINGS = {"all_stars": (1, 2, 3, 4, 5), "positive": (4, 5), "critical": (1, 2, 3),
            "five_star": (5,), "four_star": (4,), "three_star": (3,), "two_star": (2,), "one_star": (1,)}


def all_combinations():
    """The 128 combinations, numbered TC001..TC128: Sort by, then Reviewers, Stars, Variant, Media."""
    combos = []
    for n, (sort, who, stars, variant, media) in enumerate(
            itertools.product(_SORTS, _REVIEWERS, _STARS, _VARIANTS, _MEDIA), 1):
        combos.append({"id": f"TC{n:03d}", "sort": sort[1], "reviewers": who[1], "stars": stars[1], "star": stars[2],
                       "variant": variant[1], "media": media[1],
                       "label": " | ".join((sort[0], who[0], stars[0], variant[0], media[0]))})
    return combos


def _combo_url(host, asin, combo, settings):
    """Every filter is written into the address, so nothing is left over from the previous combination."""
    url = build_review_url(host, asin, combo["star"], 1, "recent", settings.get("extra_query"))
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.update(sortBy=combo["sort"], reviewerType=combo["reviewers"], filterByStar=combo["stars"],
                 formatType=combo["variant"], mediaType=combo["media"], pageNumber="1")
    return urlunsplit(parts._replace(query=urlencode(query)))


def _filter_problem(reviews, combo):
    """Why the page does not match the filter asked for, or '' when it does."""
    allowed = _RATINGS[combo["stars"]]
    wrong = sorted({r["Ratings"] for r in reviews if isinstance(r.get("Ratings"), int) and r["Ratings"] not in allowed})
    if wrong:
        return f"it shows {wrong}-star reviews"
    if combo["variant"] == "current_format" and len({r.get("Variant") for r in reviews} - {None, "", "N/A"}) > 1:
        return "it shows more than one variant"
    if combo["reviewers"] == "avp_only_reviews" and any(
            str(r.get("Verified Purchase")).strip().lower() in ("no", "false") for r in reviews):
        return "it shows reviews without 'Verified Purchase'"
    return ""


def _new_info(star):
    return {"star": star, "pages": 0, "scanned": 0, "kept": 0, "detected": 0, "invalid": 0,
            "before": 0, "after": 0, "undated": 0, "uncertain": 0, "stop": "", "detail": "", "sorted": None,
            "extra": 0, "sections": [], "shown": None, "seen": 0, "lists_read": 0}


def _read_combo(page, combo, name, info, selectors, settings, host, asin, window, include_uncertain, by_key,
                deadline, ratings_seen, keys_here):
    """Open one combination, read it to the end, clear the filter. Returns the stop reason."""
    try:
        nav = page.open(_combo_url(host, asin, combo, settings))
        info["lists_read"] += 1
        if not nav.get("ok"):
            info["detail"] = nav.get("reason", "")
            return "navigation_failed"
        html = nav.get("html", "")
        first = parse_reviews_detailed(html, selectors)["reviews"]
        why = _filter_problem(first, combo)
        if why:
            log.warning("[%s] %s was not filtered (%s), so it is skipped", combo["id"], combo["label"], why)
            return "filter_not_applied"
        if info["shown"] is None and combo["reviewers"] == "all_reviews" and combo["variant"] == "all_formats" \
                and combo["media"] == "all_contents" and hasattr(page, "shown_count"):
            info["shown"] = page.shown_count()

        class _Recorder:                       # note every review on this list, also ones collected earlier
            def __getattr__(self, attr):
                return getattr(page, attr)

            def load_more_reviews(self, sel):
                more = page.load_more_reviews(sel)
                if more.get("clicked"):
                    record(more.get("html", ""))
                return more

        def record(doc):
            for r in parse_reviews_detailed(doc, selectors)["reviews"]:
                key = review_key(r)
                keys_here.add(key)
                ratings_seen[key] = r.get("Ratings")

        record(html)
        stop = _read_loaded_list(_Recorder(), html, name, selectors, settings, window, include_uncertain, by_key,
                                 info, deadline, by_date=combo["sort"] == "recent", label=f"{combo['id']}")
        if hasattr(page, "clear_filters"):
            page.clear_filters(selectors)
        return stop
    except Exception as exc:                   # one broken list must not throw away everything collected so far
        log.warning("[%s] %s failed: %s", combo["id"], combo["label"], str(exc)[:150])
        info["detail"] = str(exc)[:150]
        return "navigation_failed"


def collect_combinations(page, selectors, settings, host, asin, window, include_uncertain, by_key, deadline=None,
                         relogin=None):
    """Open every combination. Returns (star_infos, group_infos)."""
    wanted = [int(s) for s in settings.get("stars") or [5, 4, 3, 2, 1]]
    infos = {}
    for _, value, star in _STARS:
        infos[value] = _new_info(star if star else value)
    combos = all_combinations()
    if str(settings.get("filter_combinations", "all")).lower() != "all" or not settings.get("split_on_cap", True):
        combos = [c for c in combos if c["star"] and c["sort"] == "recent" and c["reviewers"] == "all_reviews"
                  and c["variant"] == "all_formats" and c["media"] == "all_contents"]
    # Most recent first: if Amazon stops the run part-way, the newest reviews are already in
    combos = sorted((c for c in combos if not c["star"] or c["star"] in wanted), key=lambda c: c["sort"] != "recent")
    ratings_seen, base_keys, base_stop = {}, set(), {}
    relogin_used, failures, refused = False, 0, ""
    for n, combo in enumerate(combos, 1):
        if STOP.is_set() or _expired(deadline):
            refused = "interrupted"
            break
        info = infos[combo["stars"]]
        name = combo["star"] or next(label for label, value, _ in _STARS if value == combo["stars"])
        log.info("[%s] combination %d of %d: %s", combo["id"], n, len(combos), combo["label"])
        keys_here = set()
        args = (page, combo, name, info, selectors, settings, host, asin, window, include_uncertain, by_key, deadline,
                ratings_seen, keys_here)
        stop = _read_combo(*args)
        if stop == "login_required" and relogin and not relogin_used:
            relogin_used = True
            log.warning("session was signed out - signing in again")
            if relogin():
                stop = _read_combo(*args)
        info["sections"].append(f"{combo['id']}: {stop}")
        log.info("[%s] finished: %s, reviews kept in total %d", combo["id"], stop,
                 sum(1 for v in by_key.values() if v))
        if combo["star"] and combo["sort"] == "recent" and combo["reviewers"] == "all_reviews" \
                and combo["variant"] == "all_formats" and combo["media"] == "all_contents":
            base_stop[combo["star"]] = stop
            base_keys |= keys_here
        failures = failures + 1 if stop == "navigation_failed" else 0
        if stop in ("blocked", "login_required", "interrupted", "max_reviews") or failures >= 5:
            refused = stop                     # do not keep hammering a site that is refusing us
            break

    kept = {k: v for k, v in by_key.items() if v}
    for _, value, star in _STARS:
        info = infos[value]
        info["extra"] = sum(1 for k in kept if k not in base_keys and (not star or ratings_seen.get(k) == star))
        if not star:
            info["extra"] = 0                  # counted under the star ratings
            info["stop"] = refused or "end_of_list"
            continue
        info["seen"] = sum(1 for r in ratings_seen.values() if r == star)
        stop = base_stop.get(star) or refused or "interrupted"
        if stop == "page_cap":
            stop = "split_complete" if info["shown"] and info["seen"] >= info["shown"] else "split_partial"
        if refused in ("blocked", "login_required"):
            stop = refused
        info["stop"] = stop
    stars = [infos[value] for s in wanted for _, value, star in _STARS if star == s]
    return stars, [infos[v] for _, v, star in _STARS if not star]


def collect_star_paged(page, star, selectors, settings, host, asin, window, include_uncertain, by_key, deadline=None):
    """Old layout: numbered pages via URL. Returns a dict describing the list; new reviews go into by_key."""
    start, end = window
    max_pages = max(int(settings.get("max_pages_per_star", 10)), 1)
    streak_limit = max(int(settings.get("date_stop_streak", 10)), 1)
    max_reviews = int(settings.get("max_reviews", 0) or 0)
    info = {"star": star, "pages": 0, "scanned": 0, "kept": 0, "detected": 0, "invalid": 0,
            "before": 0, "after": 0, "undated": 0, "uncertain": 0, "stop": "", "detail": "", "sorted": None}
    older_streak = 0
    sorted_flags = []
    for page_no in range(1, max_pages + 1):
        if STOP.is_set() or _expired(deadline):
            info["stop"] = "interrupted"
            return info
        url = build_review_url(host, asin, star, page_no, settings.get("sort_by", "recent"),
                               settings.get("extra_query"))
        nav = page.open(url)
        info["pages"] += 1
        parsed = parse_reviews_detailed(nav.get("html", ""), selectors) if nav.get("ok") else \
            {"reviews": [], "detected": 0, "invalid": 0, "tier": "none"}
        info["detected"] += parsed["detected"]
        info["invalid"] += parsed["invalid"]
        if not parsed["reviews"]:
            if not nav.get("ok"):
                info["stop"], info["detail"] = "navigation_failed", nav.get("reason", "")
                return info
            state, reason = classify_page(nav.get("final_url"), nav.get("title"), nav.get("text"), 0)
            if state in ("blocked", "login_required"):
                info["stop"], info["detail"] = state, reason
            elif state in ("not_found", "unknown"):
                info["stop"], info["detail"] = "navigation_failed", reason
            else:                                   # empty list for this star (or the end of the list)
                info["stop"] = "end_of_list"
            return info
        sorted_flags.append(is_sorted_recent(parsed["reviews"]))
        new_on_page, page_has_before, older_streak = _ingest(parsed["reviews"], star, window, include_uncertain,
                                                             by_key, info, older_streak)
        if max_reviews and sum(1 for v in by_key.values() if v) >= max_reviews:
            info["stop"] = "max_reviews"
            return info
        # newest-first lists: the first older review means everything after it is older too
        if (start and page_has_before and sorted_flags[-1] is not False) or older_streak >= streak_limit:
            info["stop"] = "reached_start_date"
            info["sorted"] = all(f is not False for f in sorted_flags)
            return info
        if not new_on_page:
            info["stop"], info["detail"] = "no_new_reviews", "page repeated reviews already collected"
            return info
        if not has_next_page(nav.get("html", ""), selectors):
            info["stop"] = "end_of_list" if page_no < max_pages else "page_cap"
            return info
    info["stop"] = "page_cap"
    info["sorted"] = None if not sorted_flags else all(f is not False for f in sorted_flags)
    return info


def collect_all_stars(page, selectors, settings, host, asin, window, include_uncertain, deadline=None, relogin=None):
    """Every configured star filter. Returns (reviews, info)."""
    by_key, stars, groups, relogin_used = {}, [], [], False
    if settings.get("review_list_mode", "load_more") == "load_more" and hasattr(page, "load_more_reviews"):
        stars, groups = collect_combinations(page, selectors, settings, host, asin, window, include_uncertain, by_key,
                                             deadline, relogin)
    else:                                             # old layout: numbered pages, one list per star
        for star in settings.get("stars") or [5, 4, 3, 2, 1]:
            args = (page, int(star), selectors, settings, host, asin, window, include_uncertain, by_key, deadline)
            s = collect_star_paged(*args)
            if s["stop"] == "login_required" and relogin and not relogin_used:
                relogin_used = True                 # Amazon dropped the session: sign in again once, then retry
                if relogin():
                    s = collect_star_paged(*args)
            stars.append(s)
            if s["stop"] in ("blocked", "login_required"):
                break
    for s in stars:
        log.info("[%s-star] pages=%d scanned=%d kept=%d stop=%s", s["star"], s["pages"], s["scanned"], s["kept"],
                 s["stop"])
    every = stars + groups
    reviews = [r for r in by_key.values() if r]
    incomplete = [s for s in stars if s["stop"] not in COMPLETE_STOPS]
    info = {
        "stars": stars, "pages": sum(s["pages"] for s in every), "scanned": sum(s["scanned"] for s in every),
        "detected": sum(s["detected"] for s in every), "invalid": sum(s["invalid"] for s in every),
        "before": sum(s["before"] for s in every), "after": sum(s["after"] for s in every),
        "undated": sum(s["undated"] for s in every), "uncertain": sum(s["uncertain"] for s in every),
        "incomplete": incomplete, "in_range": len(reviews),
        "combo_lists": sum(max(s.get("lists_read", 1) - 1, 0) for s in stars)
        + sum(s["lists_read"] for s in groups),
        "combo_extra": sum(s.get("extra", 0) for s in every),
        "sorted_recent": (False if any(s["sorted"] is False for s in stars) else None),
        "stop_reason": "; ".join(f"{s['star']}-star: {s['stop']}" for s in stars),
        "coverage": "verified" if not incomplete else "incomplete",
    }
    return reviews, info


def coverage_problems(info, start_text):
    out = []
    for s in info["incomplete"]:
        why = {"page_cap": (f"{s['star']}-star list reached Amazon's {s['pages']}-page limit while still inside the date "
                            f"range, so older reviews back to {start_text} may be missing"),
               "split_partial": (f"{s['star']}-star list reached Amazon's 100-review limit while still "
                                 f"inside the date range; {s.get('extra', 0)} more reviews were found by trying "
                                 f"{max(s.get('lists_read', 1) - 1, 0)} filter combinations (sort order, verified purchase, image/video, variant)"
                                 + (f", {s['seen']} of the {s['shown']} reviews Amazon shows for this star were read"
                                    if s.get("shown") else "")
                                 + ", but some older reviews in the range may still be missing"),
               "interrupted": f"{s['star']}-star list was interrupted (stop signal or time budget)",
               "blocked": f"{s['star']}-star list was blocked by an Amazon verification page",
               "login_required": f"{s['star']}-star list needed a signed-in session",
               "navigation_failed": f"{s['star']}-star list could not be loaded ({s['detail'] or 'navigation failed'})",
               "no_new_reviews": f"{s['star']}-star list repeated the same reviews"}.get(
            s["stop"], f"{s['star']}-star list stopped at '{s['stop']}'")
        out.append(why)
    skipped = [x for x in (5, 4, 3, 2, 1) if x not in [s["star"] for s in info["stars"]]]
    if skipped and any(s["stop"] in ("blocked", "login_required") for s in info["stars"]):
        out.append(f"star lists not attempted after the block: {', '.join(map(str, skipped))}")
    return out


def decide_status(res):
    reasons = []
    detected = max(res["review_elements_detected"], 1)
    if res["invalid_reviews"] / detected > 0.10:
        reasons.append(f"{res['invalid_reviews']} of {detected} review blocks failed validation")
    return (PARTIAL if reasons else SUCCESS), reasons


def scrape_product(page, name, url, settings, selectors, today=None, relogin=None):
    """Navigation -> rating summary -> reviews per star. Returns (result_dict, data_dict). Never raises."""
    res = new_result(name, url)
    data = {"summary": None, "reviews": []}
    window = get_window(settings)
    res["date_start"] = window[0].isoformat() if window[0] else ""
    res["date_end"] = window[1].isoformat() if window[1] else ""
    tag = re.sub(r"\W+", "_", name)[:30]
    try:
        asin = extract_asin(url) or extract_asin(getattr(page, "url", "") or "")
        host = marketplace_host(url)
        res["asin"], res["marketplace"] = asin, host
        if not asin:
            res["status"], res["failure_reason"] = NAV_FAILED, "could not find the ASIN in the product URL"
            return res, data
        # 1) reach the all-reviews page like a person: product page -> scroll to the bottom -> "See more reviews".
        #    That page proves we are reachable/signed-in and carries the star histogram. If the link cannot be
        #    clicked, fall back to opening the reviews URL directly (recorded as a warning).
        nav, opener = None, getattr(page, "open_all_reviews", None)
        if opener and settings.get("open_reviews_via_click", True):
            clicked = opener(url, selectors)
            log.info("DEBUG click: clicked=%s tab=%s ok=%s url=%s title=%r reason=%r", clicked.get("clicked"),
                     clicked.get("reviews_tab_clicked"), clicked.get("ok"), str(clicked.get("final_url") or '').split('?')[0],
                     clicked.get("title"), clicked.get("reason"))
            if clicked.get("clicked"):
                nav = clicked
                res["notes"].append("reviews opened by " + ("clicking 'Reviews' in the page header, " if clicked.get("reviews_tab_clicked") else "scrolling the product page, ") + "then clicking 'See more reviews'")
                if "/product-reviews/" in (clicked.get("final_url") or ""):
                    host = marketplace_host(clicked["final_url"], host)
            else:
                # Link not found: record what is on screen and stop. No guessed reviews URL.
                res["final_url"] = clicked.get("final_url", "")
                res["page_title"] = clicked.get("title", "")
                res["diagnostics"] = page.snapshot(f"{tag}_link_missing") or ""
                # Print exactly what is on the page: no guessing from fixed phrases.
                seen = (page.text() if hasattr(page, "text") else clicked.get("text", "")) or ""
                seen = "\n".join(line.strip() for line in seen.splitlines() if line.strip())
                log.info("[%s] reviews link not found\nURL: %s\nTITLE: %s\n----- PAGE TEXT START -----\n%s\n----- PAGE TEXT END -----",
                         name, str(res["final_url"]).split("?")[0], res["page_title"], seen or "(page has no visible text)")
                res["status"] = NAV_FAILED
                res["failure_reason"] = (f"{clicked.get('reason') or 'reviews link not found'} "
                                         f"(page title: {res['page_title'][:120]}; see the run log for the page text)")
                return res, data
        if nav is None:
            nav = page.open(build_review_url(host, asin, None, 1, settings.get("sort_by", "recent"),
                                             settings.get("extra_query")))
        res["final_url"], res["page_title"] = nav.get("final_url", ""), nav.get("title", "")
        first = parse_reviews_detailed(nav.get("html", ""), selectors) if nav.get("ok") else {"detected": 0}
        state, reason = classify_page(res["final_url"], res["page_title"], nav.get("text", ""), first["detected"])
        log.info("DEBUG reviews page: state=%s reason=%r reviews_found=%s url=%s title=%r", state, reason,
                 first["detected"], str(res["final_url"] or "").split("?")[0], res["page_title"])
        if state in ("blocked", "login_required"):
            res["status"], res["failure_reason"] = BLOCKED, reason
            res["diagnostics"] = page.snapshot(f"{tag}_navigation") or ""
            return res, data
        if not nav.get("ok") or state in ("not_found", "unknown"):
            res["status"] = NAV_FAILED
            res["failure_reason"] = nav.get("reason") or reason
            res["diagnostics"] = page.snapshot(f"{tag}_navigation") or ""
            return res, data
        try:
            summary = parse_rating_summary(nav.get("html", ""))
            if not summary["counts"] and nav.get("text"):           # the visible text of the page, as a second try
                alt = parse_rating_summary(nav["text"])
                if alt["counts"]:
                    summary = alt
            if not summary["counts"] and nav.get("text"):           # visible text read as "5 star 71%" rows + "(83)"
                h = parse_histogram_text(nav["text"])
                alt = summary_from_percentages(h["pct"], h["total"], h["average"]) if len(h["pct"]) == 5 else {"counts": {}}
                if alt["counts"]:
                    summary = alt
            if not summary["counts"] and hasattr(page, "read_rating_summary"):
                live = page.read_rating_summary() or {}                 # what the page shows: "5 star ... 71%", "(83)"
                alt = summary_from_percentages(live.get("pct") or {}, live.get("total"), live.get("average"))
                if alt["counts"]:
                    summary = alt
                    log.info("[%s] star counts computed from the page's percentages: %s of %s ratings -> %s", name,
                             alt["percentages"], alt["total_ratings"], alt["counts"])
            data["summary"] = summary
            res.update(histogram_extracted=bool(summary["counts"]), histogram_verified=bool(summary["verified"]),
                       histogram_estimated=bool(summary["estimated"]),
                       total_ratings_on_page=summary["total_ratings"], total_reviews_on_page=summary["total_reviews"])
            if not summary["counts"]:
                res["warnings"].append("star histogram not found on the page: Star Ratings sheet shows N/A")
                try:
                    res["histogram_diagnostics"] = page.snapshot(f"{tag}_histogram") or ""
                except Exception:
                    pass
                log.warning("[%s] star histogram not readable (average=%s total_ratings=%s) - page saved for analysis: %s",
                            name, summary.get("average"), summary.get("total_ratings"), res.get("histogram_diagnostics"))
            else:
                log.info("[%s] rating summary: average=%s total ratings=%s counts=%s%s", name, summary.get("average"),
                         summary.get("total_ratings"), summary["counts"], " (estimated)" if summary["estimated"] else "")
        except Exception as exc:
            res["warnings"].append(f"histogram parsing error: {str(exc)[:100]}")

        # 2) reviews
        deadline = settings.get("deadline_epoch")
        try:
            reviews, info = collect_all_stars(page, selectors, settings, host, asin, window,
                                              bool(settings.get("include_uncertain_dates")), deadline, relogin)
        except Exception as exc:
            log.exception("[%s] review collection crashed", name)
            res["status"], res["failure_reason"] = ERROR, f"review extraction raised: {str(exc)[:200]}"
            res["diagnostics"] = page.snapshot(f"{tag}_error") or ""
            return res, data
        # No readable ratings histogram: use what Amazon prints for each star list ("N matching customer reviews").
        summ = data.get("summary") or {}
        shown = {st["star"]: st.get("shown") for st in info["stars"]}
        same = len({shown.get(x) for x in (5, 4, 3, 2, 1)}) == 1
        if same and (shown.get(5) or 0) >= 10 and not summ.get("counts"):
            # five star lists do not hold the same (large) number of reviews: Amazon's count line did not change with
            # the star filter (stale, or the all-stars total), so it says nothing about the individual stars.
            res["warnings"].append(f"every star list showed the same count ({shown.get(5)}), so those numbers were "
                                   "not used: Star Ratings shows N/A rather than five identical values")
            log.warning("[%s] all five star lists showed %s reviews - ignored, not a per-star count", name, shown.get(5))
        elif not summ.get("counts") and all(shown.get(x) is not None for x in (5, 4, 3, 2, 1)):
            counts = {x: int(shown[x]) for x in (5, 4, 3, 2, 1)}
            total = sum(counts.values())
            summ = {**summ, "counts": counts, "estimated": False, "verified": False, "counts_basis": "reviews",
                    "average": round(sum(k * v for k, v in counts.items()) / total, 2) if total else None}
            data["summary"] = summ
            res["histogram_extracted"], res["counts_basis"] = True, "reviews"
            res["notes"].append("Star Ratings shows the written reviews Amazon lists per star (ratings histogram unreadable)")
        res["combinations"] = (f"{info['combo_lists']} extra filter lists read across the star lists; they found "
                               f"{info['combo_extra']} more reviews" if info["combo_lists"] else "not run")
        if info["combo_lists"]:
            res["notes"].append("filter combinations: " + res["combinations"])
        for st in info["stars"]:
            if st.get("filter_warning"):
                res["warnings"].append(st["filter_warning"] + (f" [page saved: {st['diagnostics']}]" if st.get("diagnostics") else ""))
        res.update(review_elements_detected=info["detected"], invalid_reviews=info["invalid"],
                   valid_reviews=len(reviews), pagination_attempted=info["pages"] > 0, pages_loaded=info["pages"],
                   reviews_scanned=info["scanned"], stop_reason=info["stop_reason"], coverage=info["coverage"],
                   reviews_in_range=len(reviews), reviews_date_uncertain=info["uncertain"],
                   reviews_before_range=info["before"], reviews_after_range=info["after"],
                   reviews_undated=info["undated"], parser_tier="data-hook", stars=info["stars"],
                   sorted_recent=info["sorted_recent"])
        data["reviews"] = reviews
        res["final_url"], res["page_title"] = page.url or res["final_url"], page.title or res["page_title"]
        if res["sorted_recent"] is False:
            res["warnings"].append("a review list was not in newest-first order")
        if not info["scanned"]:
            blocked = [s for s in info["stars"] if s["stop"] in ("blocked", "login_required")]
            if blocked:
                res["status"], res["failure_reason"] = BLOCKED, blocked[0]["detail"] or "Amazon blocked the review lists"
            else:
                res["status"] = NO_REVIEWS
                res["failure_reason"] = "no review entries could be read for any star filter"
            res["diagnostics"] = page.snapshot(f"{tag}_noreviews") or ""
            return res, data
        total = res["total_reviews_on_page"] or res["total_ratings_on_page"]
        res["notes"].append(
            f"date window {res['date_start'] or 'any'}..{res['date_end'] or 'any'}: scanned {info['scanned']} reviews "
            f"over {info['pages']} pages ({total or 'unknown'} ratings on the page), {len(reviews)} kept, "
            f"{info['before']} older, {info['after']} newer, {info['undated']} without a usable date; "
            f"per-list stop reasons: {info['stop_reason']}")
        tstats = getattr(page, "translate_stats", None)
        if tstats and (tstats["clicked"] or tstats["left"]):
            res["notes"].append(f"{tstats['clicked']} non-English reviews were translated to English with Amazon's "
                                f"'Translate review to English' link")
            if tstats["left"]:
                res["warnings"].append(f"{tstats['left']} reviews could not be translated and may be in another language")
        if res["histogram_estimated"]:
            res["notes"].append("star counts are ESTIMATES (Amazon percentage x total ratings)")
        status, reasons = decide_status(res)
        extra = coverage_problems(info, res["date_start"] or "the start date")
        if extra:
            status, reasons = PARTIAL, reasons + extra
        res["status"] = status
        res["warnings"] += [r for r in reasons if r not in res["warnings"]]
        if status == PARTIAL:
            res["failure_reason"] = "; ".join(reasons)
        return res, data
    except Exception as exc:
        log.exception("[%s] unexpected error", name)
        res["status"], res["failure_reason"] = ERROR, f"unexpected error: {str(exc)[:200]}"
        try:
            res["diagnostics"] = page.snapshot(f"{tag}_error") or ""
        except Exception:
            pass
        return res, data
