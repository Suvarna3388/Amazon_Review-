"""End to end (offline): request -> sign-in -> resolve -> per-star scrape -> workbook -> e-mail -> status."""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import FakePage, make_list

URL = "https://www.amazon.in/boAt-Airdopes-141/dp/B0BXYZ1234"
NAME = "boAt Airdopes 141"


class Driver:
    quit_called = False

    def quit(self):
        self.quit_called = True


def _env(monkeypatch, tmp_path, lists, login_ok=True):
    import Amazon_Reviews as AR
    import Auto_Email_Amazon as mailer
    import az_browser
    import az_login
    import product_resolver
    import run_request
    monkeypatch.setattr(run_request, "BASE_DIR", tmp_path)
    monkeypatch.setattr(mailer, "__file__", str(tmp_path / "mailer.py"))
    sent = []
    monkeypatch.setattr(mailer, "_send_request", lambda message, attempts=3: sent.append(message))
    monkeypatch.setattr(AR, "open_driver", lambda settings, fresh_login=False: Driver())
    monkeypatch.setattr(AR, "sign_in", lambda *a, **k: az_login.LoginResult(
        status=az_login.LOGGED_IN if login_ok else az_login.FAILED, method="saved_session",
        reason="" if login_ok else "Amazon asked for a CAPTCHA"))
    monkeypatch.setattr(product_resolver, "resolve_product", lambda driver, url, timeout=20: (NAME, URL))
    monkeypatch.setattr(az_browser, "LivePage", lambda driver, settings, diag: FakePage(lists))
    monkeypatch.setattr(run_request, "_alert_admin", lambda *a: None)
    return run_request, sent


def _data(**kw):
    end = date.today()
    start = end - timedelta(weeks=2)
    d = {"REQUEST_ID": "REQ-20261123-001", "PRODUCT_URL": URL, "DURATION": "2", "DURATION_UNIT": "weeks",
         "RECIPIENT_EMAIL": "reports@example.com", "START_DATE": start.isoformat(), "END_DATE": end.isoformat()}
    d.update(kw)
    return d


def test_full_request_writes_four_sheet_workbook_and_emails_it(tmp_path, monkeypatch):
    newest = date.today() - timedelta(days=1)
    lists = {s: make_list(s, 8, newest=newest) for s in (1, 2, 3, 4, 5)}
    run_request, sent = _env(monkeypatch, tmp_path, lists)
    assert run_request.run(_data()) == 0
    status = json.loads((tmp_path / "reports" / "REQ-20261123-001" / "request_status.json").read_text())
    assert status["status"] == "Email Sent" and status["login"]["status"] == "logged_in"
    assert "recipient_email" not in status
    book = next((tmp_path / "reports" / "REQ-20261123-001").glob("*.xlsx"))
    wb = load_workbook(book)
    assert wb.sheetnames == ["Star Ratings", "Positive Reviews", "Negative Reviews", "Time"]
    pos, neg = wb["Positive Reviews"], wb["Negative Reviews"]
    import az_excel
    pos_ratings = [r[1] for r in az_excel._existing_rows(pos)]
    neg_ratings = [r[1] for r in az_excel._existing_rows(neg)]
    assert sorted(set(pos_ratings)) == [4, 5] and sorted(set(neg_ratings)) == [1, 2, 3]
    assert len(pos_ratings) == 16 and len(neg_ratings) == 24
    star = wb["Star Ratings"]
    assert "ESTIMATED" in star["A3"].value and star["B5"].value == 6000       # Rating5 (estimated from 60% of 10,000)
    time_rows = list(wb["Time"].iter_rows(min_row=2, values_only=True))
    assert time_rows[0][0] == "REQ-20261123-001" and time_rows[0][11] == "verified"
    assert len(sent) == 1 and sent[0]["To"] == "reports@example.com"
    assert "Amazon review report" in sent[0]["Subject"]
    assert len(list(sent[0].iter_attachments())) == 1


def test_rerun_of_same_workbook_does_not_duplicate_rows(tmp_path, monkeypatch):
    import az_excel
    from az_parsing import parse_reviews_detailed
    from az_common import DEFAULT_SELECTORS as SEL
    from fakes import page_html, review_html
    revs = parse_reviews_detailed(page_html([review_html(i, rating=1, when=date(2026, 11, 3)) for i in range(5)]), SEL)["reviews"]
    for r in revs:
        r.update(Reason="x", **{"Consolidated Reason": "x"})
    path = str(tmp_path / "a.xlsx")
    window = (date(2026, 10, 1), date(2026, 11, 30))
    for _ in range(2):
        az_excel.update_workbook(path, "P", "2026-11-23", {}, None, [], revs, [], {}, date_range=window)
    rows = az_excel._existing_rows(load_workbook(path)["Negative Reviews"])
    assert len(rows) == 5


def test_login_failure_fails_the_request_and_sends_nothing(tmp_path, monkeypatch):
    run_request, sent = _env(monkeypatch, tmp_path, {s: make_list(s, 3) for s in (1, 2, 3, 4, 5)}, login_ok=False)
    assert run_request.run(_data()) == 2
    status = json.loads((tmp_path / "reports" / "REQ-20261123-001" / "request_status.json").read_text())
    assert status["status"] == "Failed" and "CAPTCHA" in status["error"] and not sent


def test_partial_collection_still_emails_but_is_marked_partial(tmp_path, monkeypatch):
    newest = date.today() - timedelta(days=1)
    lists = {5: make_list(5, 150, newest=newest, step_days=0)}              # hits Amazon's 10-page cap
    run_request, sent = _env(monkeypatch, tmp_path, lists)
    assert run_request.run(_data()) == 0
    status = json.loads((tmp_path / "reports" / "REQ-20261123-001" / "request_status.json").read_text())
    assert status["status"] == "Partial" and len(sent) == 1
    assert "page limit" in status["result"]["failure_reason"]


def test_sheet_callback_payload_comes_from_the_status_file(tmp_path, monkeypatch):
    import update_google_sheet as U
    monkeypatch.setattr(U, "BASE_DIR", tmp_path)
    d = tmp_path / "reports" / "REQ-20261123-009"
    d.mkdir(parents=True)
    (d / "request_status.json").write_text(json.dumps({"status": "Partial", "result": {"warnings": ["a", "b"]}}))
    captured = {}

    class Resp:
        status = 200
        def read(self): return b'{"ok": true}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=30):
        captured.update(json.loads(req.data.decode()))
        return Resp()

    monkeypatch.setattr(U, "urlopen", fake_urlopen)
    monkeypatch.setenv("REQUEST_ID", "REQ-20261123-009")
    monkeypatch.setenv("SHEETS_CALLBACK_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.setenv("SHEETS_CALLBACK_SECRET", "s3cret")
    assert U.main() == 0
    assert captured["status"] == "Partial" and captured["details"] == "a; b" and captured["request_id"] == "REQ-20261123-009"
