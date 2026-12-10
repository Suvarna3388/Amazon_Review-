# Amazon v1
#Project Name : boAt - Amazon Feedback Analyzer
#Description  : Collects Amazon reviews for one product URL and builds the Excel report.
#               Only reviews dated within START_DATE..END_DATE (inclusive; az_config.json, START_DATE/END_DATE
#               environment variables or --start-date/--end-date) are written to the review sheets.
#
# Local use:   python Amazon_Reviews.py --product-url "https://www.amazon.in/.../dp/B0XXXXXXXX" --show-browser
#              python Amazon_Reviews.py --login-only --show-browser        (one-time visible sign-in)
# Exit codes:  0 = success   2 = finished but partial/failed (see run_report.json)   1 = fatal / bad arguments
#********************************************************************#
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from az_common import BASE_DIR, BUILD_ID, load_config, resolve_date_range, resolve_dir, setup_logging
from az_excel import safe_filename, update_workbook
from az_parsing import classify_review, marketplace_host

log = setup_logging()


def classify_sentiment(rating, negative_ratings):
    return "Negative" if rating in negative_ratings else "Positive"


def review_sentiment(r, negative_ratings):
    try:
        return classify_sentiment(int(r["Ratings"]), negative_ratings)
    except (TypeError, ValueError, KeyError):
        return None


def _build_rows(reviews, negative_ratings, wanted):
    rows = []
    for r in reviews:
        if review_sentiment(r, negative_ratings) == wanted:
            reason, final = classify_review(f"{r.get('Short Review', '')} {r.get('Review Description', '')}")
            rows.append({**r, "Reason": reason, "Consolidated Reason": final})
    return rows


def build_negative_df(reviews, negative_ratings):
    return _build_rows(reviews, negative_ratings, "Negative")


def build_positive_df(reviews, negative_ratings):
    return _build_rows(reviews, negative_ratings, "Positive")


def process_product(driver, url, name, settings, selectors, dirs):
    """Scrape one product and write its workbook. Returns the result dict. Never raises."""
    from az_browser import LivePage
    from az_collect import OK_STATUSES, PARTIAL, get_window, scrape_product
    started = datetime.now()
    run_date, scraped_at = started.strftime("%Y-%m-%d"), started.strftime("%Y-%m-%d %H:%M:%S")
    window = get_window(settings)
    page = LivePage(driver, settings, dirs["diag"])
    relogin = make_relogin(driver, settings, marketplace_host(url))
    res, data = scrape_product(page, name, url, settings, selectors, today=started.date(), relogin=relogin)
    if res["status"] not in OK_STATUSES:
        log.error("[%s] %s: %s", name, res["status"].upper(), res["failure_reason"])
        return res
    try:
        reviews = data["reviews"]
        for r in reviews:
            r["Scraped At"] = scraped_at
        neg_set = set(settings["negative_ratings"])
        neg = build_negative_df(reviews, neg_set)
        pos = build_positive_df(reviews, neg_set)
        res["negative_reviews"], res["positive_reviews"] = len(neg), len(pos)
        summary = data["summary"] or {}
        stats = {}
        problems, added = update_workbook(
            str(dirs["out"] / safe_filename(name)), name, run_date,
            summary.get("counts") or {}, summary.get("average"), [], neg, pos, stats,
            date_range=window,
            run_info={"scraped_at": scraped_at, "coverage": res["coverage"], "stop_reason": res["stop_reason"],
                      "request_id": settings.get("request_id", ""), "product_name": name,
                      "duration": settings.get("request_duration", ""),
                      "duration_unit": settings.get("request_duration_unit", ""),
                      "scraping_started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
                      "scraping_completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                      "report_generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                      "total_extracted_reviews": len(reviews), "collection_status": res["status"],
                      "error_details": res.get("failure_reason", ""),
                      "combinations": res.get("combinations", "")},
            include_uncertain=settings.get("include_uncertain_dates", False),
            counts_estimated=bool(res.get("histogram_estimated")), append=bool(settings.get("append_mode")),
            counts_basis=res.get("counts_basis", "ratings"))
        res["output_path"] = stats.get("saved_path") or str(dirs["out"] / safe_filename(name))
        if stats.get("duplicates_skipped"):
            log.info("[%s] %d duplicate review(s) were not written twice", name, stats["duplicates_skipped"])
        res["negative_rows_written"], res["positive_rows_written"] = added, stats.get("pos_added", 0)
        if added < len(neg):
            res["notes"].append(f"{len(neg) - added} negative review(s) already present in the workbook")
        if not summary.get("counts"):
            res["notes"].append("star histogram not found: Star Ratings sheet shows N/A")
        else:
            res["notes"].append(f"{len(pos)} positive and {len(neg)} negative reviews individually extracted")
        if problems:
            res["status"] = PARTIAL
            res["warnings"] += problems
            res["failure_reason"] = "; ".join(filter(None, [res["failure_reason"], *problems]))
    except Exception as exc:
        log.exception("[%s] failed while writing output", name)
        res["status"], res["failure_reason"] = "error", f"could not write workbook: {str(exc)[:200]}"
    log.info("[%s] %s | reviews=%d (neg %d) | pages=%d", name, res["status"].upper(), res["valid_reviews"],
             res["negative_reviews"], res.get("pages_loaded", 0))
    return res


def cleanup_diagnostics(diag_dir, keep_days):
    cutoff = time.time() - keep_days * 86400
    for f in Path(diag_dir).glob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


REPORT_PATH = BASE_DIR / "run_report.json"


def fresh_login_profile_dir(configured_profile_dir):
    profile = Path(configured_profile_dir or ".chrome-profile")
    return str(profile.with_name(profile.name + "-fresh-login"))


def open_driver(settings, fresh_login=False):
    from az_browser import make_driver
    profile_dir = settings.get("chrome_profile_dir")
    if fresh_login:
        profile_dir = fresh_login_profile_dir(profile_dir)
    # Images are only skipped in the hidden (headless) browser, where nobody looks at them. With --show-browser
    # the page is shown normally so you can watch what the scraper does.
    block = bool(settings.get("block_images", True)) and bool(settings["headless"])
    return make_driver(settings["headless"], profile_dir, block)


def sign_in(driver, settings, host, skip_login=False, fresh_login=False):
    """Sign in to the Amazon marketplace `host` (or confirm the saved session). Returns LoginResult."""
    from az_login import DISABLED, FAILED, LoginResult, login_to_amazon
    if skip_login:                          # kept only for old callers: scraping never runs without a login
        return LoginResult(status=FAILED, reason="login cannot be skipped: scraping needs a signed-in session")
    try:
        if fresh_login:
            driver.get(f"https://{host}/")
            driver.delete_all_cookies()
            driver.execute_script("window.localStorage.clear(); window.sessionStorage.clear();")
            log.info("Cleared saved Amazon browser authentication for a fresh login.")
        result = login_to_amazon(driver, settings, host)
    except Exception as exc:
        result = LoginResult(status=FAILED, reason=f"unexpected error ({type(exc).__name__})")
    if result.logged_in:
        log.info("LOGIN OK: signed in (%s) as %s", result.method, result.login_id_masked)
    elif result.status == FAILED:
        log.warning("LOGIN FAILED: %s", result.reason)
    else:
        log.info("LOGIN SKIPPED (%s): %s", result.status, result.reason)
    return result


class LoginRequiredError(RuntimeError):
    """Scraping was refused because there is no signed-in Amazon session."""


def require_login(driver, settings, host, fresh_login=False):
    """Sign in (or confirm the saved session) and refuse to continue unless it worked."""
    login = sign_in(driver, settings, host, False, fresh_login)
    if not login.logged_in:
        raise LoginRequiredError(f"Amazon login is required but did not succeed: {login.reason or login.status}")
    return login


def make_relogin(driver, settings, host):
    """Callback for the collector: re-check/redo the sign-in when Amazon drops the session mid-run."""
    def relogin():
        try:
            return require_login(driver, settings, host).logged_in
        except LoginRequiredError as exc:
            log.error("Re-login failed: %s", exc)
            return False
    return relogin


def start_session(settings, host="www.amazon.in", skip_login=False, fresh_login=False):
    driver = open_driver(settings, fresh_login)
    return driver, sign_in(driver, settings, host, skip_login, fresh_login)


def write_report(results, login, settings=None):
    REPORT_PATH.write_text(
        json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"),
                    "review_date_range": {"start": (settings or {}).get("start_date", ""),
                                          "end": (settings or {}).get("end_date", "")},
                    "login": login.as_dict() if login else None, "results": results}, indent=2, default=str),
        encoding="utf-8")


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="boAt Amazon feedback analyzer")
    ap.add_argument("--product-url", help="Amazon product URL (https://www.amazon.in/.../dp/ASIN)")
    ap.add_argument("--headless", action="store_true", help="run Chrome without a window")
    ap.add_argument("--show-browser", action="store_true", help="show Chrome (first sign-in, OTP or CAPTCHA)")
    ap.add_argument("--login-only", action="store_true", help="only test the Amazon login, then exit")
    ap.add_argument("--fresh-login", action="store_true",
                    help="use an isolated profile, clear Amazon session data and sign in fresh (needs --show-browser)")
    ap.add_argument("--start-date", help="first review date to keep, YYYY-MM-DD, inclusive")
    ap.add_argument("--end-date", help="last review date to keep, YYYY-MM-DD, inclusive")
    ap.add_argument("--marketplace", default="", help="host for --login-only, e.g. www.amazon.com (default www.amazon.in)")
    args = ap.parse_args(argv)
    log.info("AmazonAutomation build %s", BUILD_ID)
    if args.fresh_login and not args.show_browser:
        log.error("--fresh-login requires --show-browser")
        return 1
    if not args.product_url and not args.login_only:
        log.error("Pass --product-url <Amazon product URL> (or --login-only)")
        return 1
    settings, selectors = load_config()
    try:
        start, end = resolve_date_range(settings, args.start_date, args.end_date)
    except ValueError as exc:
        log.error("Bad review date range: %s", exc)
        return 1
    settings["start_date"], settings["end_date"] = (start.isoformat() if start else ""), (end.isoformat() if end else "")
    if args.headless:
        settings["headless"] = True
    if args.show_browser:
        settings["headless"] = False
    dirs = {"out": resolve_dir(settings["output_dir"]), "diag": resolve_dir(settings["diagnostics_dir"])}
    cleanup_diagnostics(dirs["diag"], settings["diagnostics_keep_days"])
    driver, login, results = None, None, []
    try:
        driver = open_driver(settings, args.fresh_login)
        if args.login_only:
            login = sign_in(driver, settings, args.marketplace or "www.amazon.in", False, args.fresh_login)
            write_report(results, login, settings)
            return 0 if login.logged_in else 1
        from product_resolver import resolve_product
        from request_flow import validate_product_url
        name, url = resolve_product(driver, validate_product_url(args.product_url), settings.get("page_wait_seconds", 25))
        login = sign_in(driver, settings, marketplace_host(url), False, args.fresh_login)
        if not login.logged_in:
            log.error("A signed-in account is required but login did not succeed (%s)", login.status)
            write_report(results, login, settings)
            return 1
        results.append(process_product(driver, url, name, settings, selectors, dirs))
    except Exception as exc:
        log.exception("Fatal error: %s", exc)
        return 1
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
    write_report(results, login, settings)
    return 0 if all(r["status"] == "success" for r in results) else 2


if __name__ == "__main__":
    sys.exit(main())
