# Amazon v1

"""Shared helpers: config loading, environment variables, logging."""
import json
import logging
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent



def _load_env_file(path):
    """Minimal .env reader used only when python-dotenv is not installed (so credentials are never
    silently ignored). Existing environment variables win, like python-dotenv. Never logs values."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")        # utf-8-sig: Notepad adds a BOM
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().lstrip("\ufeff"), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


try:  # optional: load secrets from a local .env file
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env", encoding="utf-8-sig")
except ImportError:
    _load_env_file(BASE_DIR / ".env")

BUILD_ID = "2026-12-07-e"                   # printed at start-up so you can tell which copy of the code is running

DEFAULT_SETTINGS = {
    "output_dir": "reports",
    "diagnostics_dir": "diagnostics",
    "chrome_profile_dir": ".chrome-profile",
    "headless": False,
    "page_wait_seconds": 25,
    "retries": 2,
    "negative_ratings": [1, 2, 3],
    "diagnostics_keep_days": 7,
    "block_images": True,               # headless runs skip images (reviews are text) to be faster; a visible browser always shows them
    # --- review collection (Amazon: /product-reviews/<ASIN>?filterByStar=...&sortBy=recent&pageNumber=N) ---
    "stars": [5, 4, 3, 2, 1],           # every star filter is read separately: Amazon caps each list
    "sort_by": "recent",                # newest first, so collection can stop at the start date
    "max_pages_per_star": 10,           # Amazon serves at most 10 pages x 10 reviews per filter/sort list
    "page_delay_seconds": 2.0,          # polite pause between page loads
    "date_stop_streak": 10,             # stop a list once this many reviews IN A ROW are older than start_date
    "max_reviews": 0,                   # 0 = no fixed cap
    "extra_query": {},                  # optional extra query parameters, e.g. {"formatType": "current_format"}
    "run_time_budget_seconds": 0,       # 0 = no whole-run time limit
    "start_date": "",
    "end_date": "",
    "include_uncertain_dates": False,
    # --- reaching the reviews: scroll the product page to the bottom and click "See more reviews" ---
    "open_reviews_via_click": True,     # False = open /product-reviews/<ASIN> directly (old behaviour)
    "scroll_pause_seconds": 0.8,        # wait after each scroll step so lazy-loaded review sections can render
    "max_scroll_steps": 40,             # give up looking for the "See more reviews" link after this many steps
    # --- all-reviews page (new layout): dropdowns + "Show 10 more reviews" button instead of numbered pages ---
    "review_list_mode": "load_more",    # "load_more" = dropdowns + 'Show 10 more reviews'; "page_number" = old numbered pages
    "list_cap": 100,                    # Amazon stops offering 'Show 10 more reviews' at this many reviews per list
    "max_load_more_clicks": 30,         # safety limit on button clicks per star list
    "filter_wait_seconds": 10,          # wait for the list to refresh after choosing a dropdown option
    "ui_labels": {                      # the visible texts on the page (edit if Amazon renames them)
        "sort_top": "Top reviews", "sort_recent": "Most recent",
        "star_all": "All stars", "star_option": "{n} star only",
        "star_extra": ["Positive reviews", "Critical reviews"],
        "show_more_words": ["show", "more review"],
        "reviewers_all": "All reviewers", "variants_all": "All variants",
        "media_all": "All text, image and video reviews",
        "reviews_tab": "Reviews",       # entry of the sticky product-page header
        "clear_filter": "Clear filter", "translate": "Translate review to English",
        "section_options": {},          # optional fixed options per dropdown, e.g. {"variants": ["Colour: Black"]}
    },
    # --- going past Amazon's ~100-review cap: when a star list is full AND still inside the date range, the other
    #     sections (verified only, each variant, image/video only, top reviews) are read too and merged ---
    "translate_to_english": True,       # click 'Translate review to English' so the report holds English text only
    "click_reviews_tab": True,          # click 'Reviews' in the sticky product-page header before scrolling to 'See more reviews'
    "max_header_scroll_steps": 12,      # scroll steps while waiting for that header entry to appear
    "filter_combinations": "all",        # "all": after every star list also read EVERY filter combination (sort, verified,
                                         # image/video, variant), pressing 'Clear filter' between them; "when_full": only
                                         # when a list reaches Amazon's 100-review limit
    "split_on_cap": True,
    "split_include_top_sort": True,     # also read the 'Top reviews' ordering (a different set of 100)
    "max_section_lists": 120,           # safety limit on filter combinations tried per star
    # --- login (see az_login.py) ---
    "login_required": True,             # ALWAYS True: scraping without a signed-in session is not allowed (forced in load_config)
    "login_step_timeout_seconds": 30,
    "login_gmail_wait_seconds": 90,
    "login_manual_wait_seconds": 240,
    "otp_sender_domains": ["amazon.in", "amazon.com", "amazon.co.uk", "amazon.de", "amazon.ca", "amazon.com.au"],
}

DEFAULT_SELECTORS = {
    "reviews_tab": [],                  # optional CSS selectors for the header 'Reviews' entry (text match is the default)
    "review_block": ['[data-hook="review"]'],
    "rating": ['[data-hook="review-star-rating"]', '[data-hook="cmps-review-star-rating"]'],
    "title": ['[data-hook="review-title"]'],
    "body": ['[data-hook="review-body"]'],
    "username": [".a-profile-name"],
    "date": ['[data-hook="review-date"]'],
    "variant": ['[data-hook="format-strip"]'],
    "verified": ['[data-hook="avp-badge"]'],
    "helpful": ['[data-hook="helpful-vote-statement"]'],
    "next_page": ["li.a-last a"],
    # "See more reviews" box at the bottom of the product page (leads to the all-reviews page)
    "see_all_reviews": ['a[data-hook="see-all-reviews-link-foot"]', 'a[data-hook="see-all-reviews-link"]',
                        '#reviews-medley-footer a[href*="product-reviews"]'],
}


def load_config():
    """Return (settings, selectors). A missing/broken az_config.json never crashes the run."""
    settings, selectors = dict(DEFAULT_SETTINGS), dict(DEFAULT_SELECTORS)
    path = BASE_DIR / "az_config.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        settings.update(data.get("settings", {}))
        selectors.update(data.get("selectors", {}))
    except FileNotFoundError:
        logging.getLogger("az").warning("az_config.json not found - using built-in defaults")
    except Exception as exc:  # malformed JSON etc.
        logging.getLogger("az").warning("az_config.json unreadable (%s) - using defaults", exc)
    # Reviews are only ever scraped from a signed-in session; az_config.json cannot turn this off.
    settings["login_required"] = True
    # GitHub-hosted checkout cleanup must not erase the runner's signed-in profile.
    profile_override = os.getenv("AMZ_CHROME_PROFILE_DIR", "").strip()
    if profile_override:
        settings["chrome_profile_dir"] = os.path.expandvars(profile_override)
    return settings, selectors


def resolve_date_range(settings, cli_start=None, cli_end=None):
    """(start, end) as datetime.date or None. Precedence: CLI flag > START_DATE/END_DATE env > az_config.json.
    Both ends are INCLUSIVE. Raises ValueError for a malformed date or start > end."""
    from az_parsing import parse_iso_date
    out = []
    for cli, var, key in ((cli_start, "START_DATE", "start_date"), (cli_end, "END_DATE", "end_date")):
        raw = cli or env(var) or settings.get(key)
        out.append(parse_iso_date(raw) if raw not in (None, "") else None)
    if out[0] and out[1] and out[0] > out[1]:
        raise ValueError(f"start date {out[0]} is after end date {out[1]}")
    return tuple(out)


def env(name, default=None):
    value = os.environ.get(name)
    value = value.strip() if isinstance(value, str) else value
    return value if value not in (None, "") else default


def resolve_dir(name):
    p = Path(name)
    if not p.is_absolute():
        p = BASE_DIR / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def setup_logging():
    log = logging.getLogger("az")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    log.addHandler(console)
    try:
        fh = logging.FileHandler(BASE_DIR / "run.log", encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError:
        pass
    return log

