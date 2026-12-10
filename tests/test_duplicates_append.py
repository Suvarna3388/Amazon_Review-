"""No review is ever written twice; APPEND keeps earlier reviews; Drive storage speaks the web-app protocol."""
import base64
import sys
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_excel
import drive_store
from az_common import DEFAULT_SELECTORS as SEL
from az_parsing import parse_reviews_detailed
from fakes import page_html, review_html
from request_flow import ReportRequest


def reviews(specs):
    """specs: [(review id, day, body text)] -> parsed review records (1-star, so they land on the Negative sheet)."""
    html = page_html([review_html(i, rating=1, when=d, rid=rid, body=body) for i, (rid, d, body) in enumerate(specs)])
    revs = parse_reviews_detailed(html, SEL)["reviews"]
    for r in revs:
        r.update(Reason="x", **{"Consolidated Reason": "x"})
    return revs


def ids(path, sheet="Negative Reviews"):
    return [r[az_excel._ID_COL] for r in az_excel._existing_rows(load_workbook(path)[sheet])]


def write(path, revs, window, **kw):
    az_excel.update_workbook(str(path), "P", "2026-12-06", {}, None, [], revs, [], {}, date_range=window, **kw)


NOV = (date(2026, 11, 1), date(2026, 12, 6))


def test_same_review_twice_in_one_run_is_written_once(tmp_path):
    a = reviews([("R1", date(2026, 11, 20), "same text")])
    write(tmp_path / "a.xlsx", a + a, NOV)
    assert ids(tmp_path / "a.xlsx") == ["R1"]


def test_rerunning_never_adds_the_review_again(tmp_path):
    a = reviews([("R1", date(2026, 11, 20), "x"), ("R2", date(2026, 11, 21), "y")])
    for _ in range(3):
        write(tmp_path / "a.xlsx", a, NOV)
    assert sorted(ids(tmp_path / "a.xlsx")) == ["R1", "R2"]


def test_different_reviews_with_identical_text_are_both_kept(tmp_path):
    a = reviews([("R1", date(2026, 11, 20), "Good"), ("R2", date(2026, 11, 20), "Good")])
    write(tmp_path / "a.xlsx", a, NOV)
    assert sorted(ids(tmp_path / "a.xlsx")) == ["R1", "R2"]


def test_duplicates_already_stored_in_a_workbook_are_collapsed(tmp_path):
    path = tmp_path / "a.xlsx"
    write(path, reviews([("R1", date(2026, 11, 20), "x")]), NOV)
    wb = load_workbook(path)
    ws = wb["Negative Reviews"]
    last = ws.max_row
    for c in range(1, ws.max_column + 1):               # a hand-made duplicate of the last review row
        ws.cell(last + 1, c, ws.cell(last, c).value)
    wb.save(path)
    assert len(ids(path)) == 2
    write(path, [], NOV)
    assert ids(path) == ["R1"]


def test_append_keeps_reviews_of_earlier_windows_but_a_plain_run_drops_them(tmp_path):
    old = reviews([("R1", date(2026, 10, 5), "old")])
    new = reviews([("R2", date(2026, 11, 25), "new")])
    first = (date(2026, 10, 1), date(2026, 10, 31))
    write(tmp_path / "a.xlsx", old, first)
    write(tmp_path / "a.xlsx", new, NOV, append=True)
    assert sorted(ids(tmp_path / "a.xlsx")) == ["R1", "R2"]
    write(tmp_path / "b.xlsx", old, first)
    write(tmp_path / "b.xlsx", new, NOV)                # not appending: the report covers the new range only
    assert ids(tmp_path / "b.xlsx") == ["R2"]


def test_append_does_not_duplicate_a_review_seen_in_both_runs(tmp_path):
    a = reviews([("R1", date(2026, 11, 20), "x")])
    write(tmp_path / "a.xlsx", a, NOV)
    write(tmp_path / "a.xlsx", a + reviews([("R2", date(2026, 11, 22), "y")]), NOV, append=True)
    assert sorted(ids(tmp_path / "a.xlsx")) == ["R1", "R2"]


def test_report_key_is_stable_and_ignores_case():
    k = drive_store.report_key("Me@X.com ", "b0bxyz1234")
    assert k == drive_store.report_key("me@x.com", "B0BXYZ1234") and len(k) == 64
    assert k != drive_store.report_key("me@x.com", "B0AAAAAAAA")


def test_fetch_existing_downloads_the_stored_file(tmp_path):
    calls = []

    def fake_post(payload, timeout=0):
        calls.append(payload["action"])
        if payload["action"] == "drive_lookup":
            return {"ok": True, "found": True, "record": {"file_id": "F1"}}
        return {"ok": True, "data": base64.b64encode(b"XLSXDATA").decode()}
    old = drive_store._post
    drive_store._post = fake_post
    try:
        rec = drive_store.fetch_existing("me@x.com", "B0BXYZ1234", str(tmp_path / "r.xlsx"))
    finally:
        drive_store._post = old
    assert rec == {"file_id": "F1"} and (tmp_path / "r.xlsx").read_bytes() == b"XLSXDATA"
    assert calls == ["drive_lookup", "drive_download"]


def test_nothing_stored_means_a_fresh_report(tmp_path):
    old = drive_store._post
    drive_store._post = lambda payload, timeout=0: {"ok": True, "found": False}
    try:
        assert drive_store.fetch_existing("me@x.com", "B0BXYZ1234", str(tmp_path / "r.xlsx")) is None
    finally:
        drive_store._post = old
    assert not (tmp_path / "r.xlsx").exists()


def test_save_sends_the_workbook_base64(tmp_path):
    sent = {}

    def fake_post(payload, timeout=0):
        sent.update(payload)
        return {"ok": True, "record": {"updates": 2}}
    old = drive_store._post
    drive_store._post = fake_post
    try:
        rec = drive_store.save("me@x.com", "B0BXYZ1234", "REQ-20261206-001", "https://u", "P", "P.xlsx", b"abc")
    finally:
        drive_store._post = old
    assert rec == {"updates": 2} and sent["action"] == "drive_save" and base64.b64decode(sent["data"]) == b"abc"
    assert sent["key"] == drive_store.report_key("me@x.com", "B0BXYZ1234")


def _req(**kw):
    base = {"REQUEST_ID": "REQ-20261206-001", "PRODUCT_URL": "https://www.amazon.in/x/dp/B0BXYZ1234",
            "DURATION": "2", "DURATION_UNIT": "weeks", "RECIPIENT_EMAIL": "me@x.com", "END_DATE": "2026-12-06"}
    base.update(kw)
    return ReportRequest.from_mapping(base)


def test_append_flag_in_the_request():
    assert _req(APPEND="true").append is True and _req(APPEND="Yes").append is True
    assert _req().append is False and _req(APPEND="false").append is False and _req(APPEND="").append is False


# ---- the whole request with APPEND ----
def _run_with_append(tmp_path, monkeypatch, append, stored):
    from test_pipeline import _data, _env
    from datetime import timedelta
    from fakes import make_list
    newest = date.today() - timedelta(days=1)
    run_request, sent = _env(monkeypatch, tmp_path, {s: make_list(s, 4, newest=newest) for s in (1, 2, 3, 4, 5)})
    calls = {"fetch": [], "save": []}

    def fetch(email, asin, target):
        calls["fetch"].append((email, asin))
        if stored:                                            # the report stored in Drive: copy it into place
            Path(target).write_bytes(stored)
            return {"file_id": "F1"}
        return None

    def save(email, asin, request_id, url, name, file_name, data):
        calls["save"].append((email, asin, file_name, len(data)))
        return {"updates": 2}
    monkeypatch.setattr(drive_store, "fetch_existing", fetch)
    monkeypatch.setattr(drive_store, "save", save)
    code = run_request.run(_data(APPEND="true" if append else ""))
    import json
    status = json.loads((tmp_path / "reports" / "REQ-20261123-001" / "request_status.json").read_text())
    return code, status, calls


def test_append_run_loads_the_stored_report_and_saves_it_back(tmp_path, monkeypatch):
    code, status, calls = _run_with_append(tmp_path, monkeypatch, True, None)
    assert code == 0 and calls["fetch"] == [("reports@example.com", "B0BXYZ1234")] and len(calls["save"]) == 1
    assert status["append"] == {"requested": True, "stored_report_found": False, "saved_to_drive": True, "updates": 2}


def test_plain_run_never_touches_drive(tmp_path, monkeypatch):
    code, status, calls = _run_with_append(tmp_path, monkeypatch, False, None)
    assert code == 0 and calls == {"fetch": [], "save": []} and status["append"]["requested"] is False


def test_drive_failure_does_not_lose_the_report(tmp_path, monkeypatch):
    from test_pipeline import _data, _env
    from fakes import make_list
    from datetime import timedelta
    newest = date.today() - timedelta(days=1)
    run_request, sent = _env(monkeypatch, tmp_path, {s: make_list(s, 3, newest=newest) for s in (1, 2, 3, 4, 5)})

    def boom(*a, **k):
        raise RuntimeError("Drive is down")
    monkeypatch.setattr(drive_store, "fetch_existing", boom)
    monkeypatch.setattr(drive_store, "save", boom)
    assert run_request.run(_data(APPEND="true")) == 0 and len(sent) == 1      # the report is still e-mailed
