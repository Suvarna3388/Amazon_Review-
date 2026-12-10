"""The Positive / Negative sheets follow the Flipkart report layout."""
import sys
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import az_excel
from test_duplicates_append import reviews

WINDOW = (date(2026, 11, 22), date(2026, 12, 6))
FLIPKART_13 = ["User Name", "Ratings", "Short Review", "Review Description", "Date", "Consolidated Reason", "Run Date",
               "Variant", "Location", "Verified Purchase", "Possible Date Range", "Started At", "Source Sections"]


def build(tmp_path, neg=2, pos=3):
    n = reviews([(f"RN{i}", date(2026, 11, 25), f"bad {i}") for i in range(neg)])
    p = reviews([(f"RP{i}", date(2026, 11, 26), f"good {i}") for i in range(pos)])
    for r in p:
        r["Ratings"] = 5
    path = tmp_path / "r.xlsx"
    az_excel.update_workbook(str(path), "boAt Airdopes 219", "2026-12-06", {5: 100, 4: 50, 3: 20, 2: 10, 1: 30}, 3.9,
                             [], n, p, {}, date_range=WINDOW,
                             run_info={"duration": 2, "duration_unit": "weeks", "scraped_at": "2026-12-06 22:25:58"})
    return load_workbook(path)


def test_sheet_order_and_review_columns(tmp_path):
    wb = build(tmp_path)
    assert wb.sheetnames == ["Star Ratings", "Positive Reviews", "Negative Reviews", "Time"]
    pos = wb["Positive Reviews"]
    assert [c.value for c in pos[10]] [:13] == FLIPKART_13 and pos.cell(10, 14).value == "Review ID"
    neg = wb["Negative Reviews"]
    assert [c.value for c in neg[11]][:13] == FLIPKART_13           # one more star row -> table starts one row lower


def test_title_rows_and_summary_table(tmp_path):
    pos = build(tmp_path)["Positive Reviews"]
    assert pos["A1"].value == "Product Name: boAt Airdopes 219" and pos["A2"].value == "Positive Reviews (4-5 star)"
    assert pos["A3"].value == "Updated \u2013 Last 2 weeks (2026-11-22 to 2026-12-06) \u2013 2026-12-06 22:25"
    assert [pos.cell(4, c).value for c in (1, 2, 3)] == ["Rating", "Aggregate count, all dates (Star Ratings)",
                                                         "Individually extracted reviews in date range"]
    assert (pos["A5"].value, pos["B5"].value, pos["A6"].value, pos["B6"].value) == (5, 100, 4, 50)
    assert pos["C5"].value == "=COUNTIF($B$11:$B$13,A5)" and pos["B7"].value == "=SUM(B5:B6)"
    assert pos.freeze_panes == "A11"


def test_review_values_sit_under_the_right_headers(tmp_path):
    neg = build(tmp_path)["Negative Reviews"]
    head = [c.value for c in neg[11]]
    row = {h: neg.cell(12, i + 1).value for i, h in enumerate(head)}
    assert row["Ratings"] == 1 and row["Date"] and row["Review ID"] in ("RN0", "RN1")
    assert "Reason" not in head and "Helpful Votes" not in head and "Date Status" not in head


def test_rerun_on_the_new_layout_keeps_rows_and_adds_nothing(tmp_path):
    build(tmp_path)
    wb = build(tmp_path)                       # same file path, second run
    assert len(az_excel._existing_rows(wb["Negative Reviews"])) == 2
    assert len(az_excel._existing_rows(wb["Positive Reviews"])) == 3


def test_time_sheet_starts_with_the_flipkart_columns(tmp_path):
    t = build(tmp_path)["Time"]
    assert [c.value for c in t[1]][:10] == ["Request ID", "Product Name", "Requested Duration", "Duration Unit", "Start Date",
                                            "End Date", "Scraping Start Time", "Scraping Completion Time",
                                            "Report Generation Time", "Total Extracted Reviews"]


def test_workbook_in_the_old_amazon_layout_is_still_read(tmp_path):
    """Reports made by the previous version (header in row 4, 'Scraped At', Reason columns) keep all their rows."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Negative Reviews"
    old = ["User Name", "Ratings", "Short Review", "Review Description", "Date", "Reason", "Consolidated Reason",
           "Run Date", "Variant", "Location", "Helpful Votes", "Verified Purchase", "Date Status", "Possible Date Range",
           "Scraped At", "Source Sections", "Review ID"]
    ws.append(["Product Name: P"]); ws.append(["Negative Reviews (1-3 star)"]); ws.append(["note"]); ws.append(old)
    ws.append(["Ann", 1, "Bad", "Broke", "20 November 2026", "x", "Battery", "2026-11-23", "Black", "India", 2, "Yes",
               "Exact", "2026-11-20", "2026-11-23 10:00:00", "1-star: recent", "RX1"])
    path = tmp_path / "old.xlsx"
    wb.save(path)
    rows = az_excel._existing_rows(load_workbook(path)["Negative Reviews"])
    assert len(rows) == 1 and rows[0][az_excel.REVIEW_HEADERS.index("Started At")] == "2026-11-23 10:00:00"
    assert rows[0][az_excel._ID_COL] == "RX1"
