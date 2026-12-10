# Amazon v1
"""Run one Google Form/GitHub Actions report request using the existing Selenium pipeline."""
import argparse
import json
from pathlib import Path
import logging
import os
import re
import sys
from datetime import datetime
import time

from az_common import BASE_DIR, BUILD_ID, load_config, resolve_dir, setup_logging
from az_excel import safe_filename
from request_flow import ReportRequest, extract_asin

log = setup_logging()


def _safe_request_dir(request_id):
    if not re.fullmatch(r"REQ-[0-9]{8}-[A-Za-z0-9_-]{1,40}", request_id):
        raise ValueError("Invalid request id")
    root = (BASE_DIR / "reports").resolve()
    path = (root / request_id).resolve()
    if path.parent != root:
        raise ValueError("Invalid report path")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _alert_admin(subject, body):
    try:
        from Auto_Email_Amazon import send_alert
        send_alert(subject, body)
    except Exception as exc:
        log.error("Administrator alert could not be sent (%s)", type(exc).__name__)


def _cleanup_old_diagnostics(days):
    root = BASE_DIR / "diagnostics"
    if not root.exists():
        return
    cutoff = time.time() - max(int(days), 1) * 86400
    for item in root.rglob("*"):
        try:
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink()
        except OSError:
            log.warning("Could not remove expired diagnostic file %s", item.name)


def _cleanup_request_temps(request_dir):
    for item in request_dir.glob("*.tmp"):
        try:
            if item.is_file():
                item.unlink()
        except OSError:
            log.warning("Could not remove temporary report file %s", item.name)


def _send_with_retry(*args, attempts=6, delay=30):
    """The report e-mail is the point of the whole run, so a brief DNS/network drop (gaierror) must not
    lose it: retry for a few minutes before giving up."""
    from Auto_Email_Amazon import send_request_report
    last = None
    for n in range(1, attempts + 1):
        try:
            return send_request_report(*args)
        except Exception as exc:
            last = exc
            log.warning("Report e-mail attempt %d/%d failed (%s); retrying in %ds", n, attempts, type(exc).__name__, delay)
            time.sleep(delay)
    raise last


def run(data):
    request = ReportRequest.from_mapping(data)
    out = _safe_request_dir(request.request_id)
    diag = resolve_dir(BASE_DIR / "diagnostics" / request.request_id)
    status_path = out / "request_status.json"
    state = {**request.as_dict(), "status": "Running", "started_at": datetime.now().isoformat(timespec="seconds")}
    state.pop("recipient_email", None)
    status_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    settings, selectors = load_config()
    _cleanup_old_diagnostics(settings.get("diagnostics_keep_days", 7))
    settings.update(start_date=request.start_date.isoformat(), end_date=request.end_date.isoformat(), headless=True,
                    output_dir=str(out), diagnostics_dir=str(diag), request_id=request.request_id,
                    request_duration=request.duration, request_duration_unit=request.duration_unit,
                    append_mode=request.append)
    # Optional wall-clock budget (run_time_budget_seconds, default 0 = none). Keep the Actions timeout well above
    # the real run time instead: a budget would make the report incomplete.
    import signal
    import time
    import az_collect
    if float(settings.get("run_time_budget_seconds", 0) or 0) > 0:      # off by default: nothing is skipped
        settings["deadline_epoch"] = time.time() + float(settings["run_time_budget_seconds"])

    def _graceful_stop(signum, _frame):
        log.warning("stop signal %s received - finishing with the reviews collected so far", signum)
        az_collect.STOP.set()

    for _sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None), getattr(signal, "SIGBREAK", None)):
        if _sig is not None:
            try:
                signal.signal(_sig, _graceful_stop)
            except (ValueError, OSError):
                pass
    driver = None
    try:
        from Amazon_Reviews import open_driver, process_product, sign_in
        from az_parsing import marketplace_host
        from product_resolver import resolve_product
        driver = open_driver(settings)
        # The product page is public: resolve it first so the sign-in happens on the right marketplace.
        resolved_name, resolved_url = resolve_product(driver, request.product_url,
                                                       settings.get("page_wait_seconds", 25))
        login = sign_in(driver, settings, marketplace_host(resolved_url))
        state["login"] = {
            "status": login.status,
            "method": login.method,
            "reason": login.reason,
            "state": login.state,
            "login_id_masked": login.login_id_masked,
        }
        if not login.logged_in:                 # login is mandatory for every scrape
            raise RuntimeError(f"Amazon login is required but did not succeed: {login.reason or login.status}")
        log.info("Request %s resolved to product %s", request.request_id, resolved_name)
        asin = extract_asin(resolved_url) or extract_asin(request.product_url)
        stored = None
        if request.append:                      # APPEND ticked: continue the report stored in Drive (if there is one)
            try:
                import drive_store
                stored = drive_store.fetch_existing(request.recipient_email, asin, str(out / safe_filename(resolved_name)))
                log.info("Append: %s", "stored report loaded from Drive" if stored else "no stored report yet - starting a new one")
            except Exception as exc:
                log.warning("Append: could not load the stored report (%s: %s) - starting a new one", type(exc).__name__, exc)
                state["append_warning"] = f"stored report could not be loaded: {type(exc).__name__}"
        state["append"] = {"requested": request.append, "stored_report_found": bool(stored)}
        result = process_product(driver, resolved_url, resolved_name, settings, selectors, {"out": out, "diag": diag})
        result["request_id"] = request.request_id
        result["login_status"] = login.status
        result["login_method"] = login.method
        result["login_reason"] = login.reason
        result["resolved_product"] = resolved_name
        result["resolved_url"] = resolved_url
        state.update({"result": result, "product_name_resolved": resolved_name,
                      "completed_at": datetime.now().isoformat(timespec="seconds")})
        # workbook = out / (re.sub(r'[\\/*?:"<>|]', "", resolved_name).strip() + ".xlsx")
        workbook = out / safe_filename(resolved_name)
        if result.get("output_path"):                  # the report was saved under another name (old file open in Excel)
            workbook = Path(result["output_path"])
        if result.get("status") in ("success", "partial") and workbook.is_file():
            if request.append:                  # keep the (now extended) report in Drive for the next append
                try:
                    import drive_store
                    rec = drive_store.save(request.recipient_email, asin, request.request_id, resolved_url,
                                           resolved_name, workbook.name, workbook.read_bytes())
                    state["append"]["saved_to_drive"] = True
                    state["append"]["updates"] = (rec or {}).get("updates")
                except Exception as exc:
                    log.warning("Append: the report could not be saved to Drive (%s: %s)", type(exc).__name__, exc)
                    state["append"]["saved_to_drive"] = False
                    state["append_warning"] = f"report could not be saved to Drive: {type(exc).__name__}"
            state["status"] = "Partial" if result["status"] == "partial" else "Completed"
            delivery = _send_with_retry(request.request_id, request.recipient_email, resolved_name,
                                           request.start_date.isoformat(), request.end_date.isoformat(), workbook,
                                           result.get("valid_reviews", 0), result["status"])
            state["email_delivery"] = delivery
            state["status"] = "Email Sent" if state["status"] == "Completed" else "Partial"
        else:
            state["status"] = "Failed"
            _alert_admin("Amazon report request failed", f"Request {request.request_id} for {resolved_name} ended with status {result.get('status')}: {result.get('failure_reason') or 'no usable workbook was generated'}")
        status_path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        return 0 if state["status"] in ("Completed", "Email Sent", "Partial") else 2
    except Exception as exc:
        logging.getLogger("az").exception("Request %s failed", request.request_id)
        state.update(status="Failed", error=f"{type(exc).__name__}: {str(exc)[:400]}",
                     completed_at=datetime.now().isoformat(timespec="seconds"))
        status_path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        _alert_admin("Amazon report request failed", f"Request {request.request_id} failed: {type(exc).__name__}: {str(exc)[:250]}")
        return 2
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        _cleanup_request_temps(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-env", action="store_true", help="read request parameters from the environment")
    for key in ("REQUEST_ID", "RECIPIENT_EMAIL", "DURATION", "DURATION_UNIT"):
        parser.add_argument("--" + key.lower().replace("_", "-"), required=False)
    parser.add_argument("--append", action="store_true", help="add to the report stored in Drive")
    parser.add_argument("--product-url", default=None)
    parser.add_argument("--start-date", default=None)
    parser.add_argument("--end-date", default=None)
    args = vars(parser.parse_args(argv))
    log.info("AmazonAutomation build %s", BUILD_ID)
    keys = ("REQUEST_ID", "RECIPIENT_EMAIL", "DURATION", "DURATION_UNIT")
    data = {key: (os.environ.get(key, "") if args["from_env"] else args[key.lower()] or "") for key in keys}
    data["APPEND"] = os.environ.get("APPEND", "") if args["from_env"] else ("true" if args["append"] else "")
    data.update(PRODUCT_URL=(os.environ.get("PRODUCT_URL", "") if args["from_env"] else args["product_url"] or ""),
                START_DATE=(os.environ.get("START_DATE", "") if args["from_env"] else args["start_date"] or ""),
                END_DATE=(os.environ.get("END_DATE", "") if args["from_env"] else args["end_date"] or ""))
    try:
        return run(data)
    except (ValueError, OSError) as exc:
        log.error("Invalid request: %s", exc)
        request_id = data.get("REQUEST_ID", "")
        if re.fullmatch(r"REQ-[0-9]{8}-[A-Za-z0-9_-]{1,40}", request_id):
            try:
                out = _safe_request_dir(request_id)
                (out / "request_status.json").write_text(json.dumps({
                    "request_id": request_id, "status": "Failed", "error": str(exc)[:400],
                    "completed_at": datetime.now().isoformat(timespec="seconds")}, indent=2), encoding="utf-8")
            except OSError:
                log.error("Could not record failed request status")
        _alert_admin("Amazon report request validation failed", f"Request {request_id or '(missing id)'}: {str(exc)[:250]}")
        return 1


if __name__ == "__main__":
    sys.exit(main())










