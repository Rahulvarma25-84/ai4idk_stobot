from datetime import date

import numpy as np
import pandas as pd
import pytest

from ipo import model as M
from ipo.nse import issue_kind, parse_band, parse_date, parse_lot, parse_subscription


def test_parse_band_variants():
    assert parse_band("Rs.100 to Rs.106") == (100.0, 106.0)
    assert parse_band("Rs. 875/- to Rs. 920/- per Equity Share") == (875.0, 920.0)
    assert parse_band("Rs. 99 per equity share") == (99.0, 99.0)
    assert parse_band("Rs.1,020 to Rs.1,075") == (1020.0, 1075.0)
    assert parse_band("-") == (None, None)


def test_parse_date_formats():
    assert parse_date("24-DEC-2026") == date(2026, 12, 24)
    assert parse_date("2026-12-24") == date(2026, 12, 24)
    assert parse_date("-") is None


def test_parse_lot():
    assert parse_lot({"issueInfo": {"dataList": [{"title": "Bid Lot", "value": "16  Equity Shares and in multiples thereof"}]}}) == 16
    assert parse_lot({"issueInfo": {"dataList": [{"title": "Lot Size", "value": "1,200 Equity Shares"}]}}) == 1200
    assert parse_lot({}) is None


def _cat(rows, key="activeCat"):
    if key == "activeCat":
        return {"activeCat": {"dataList": [{"category": "Category", "noOfShareOffered": "No.of shares", "noOfTotalMeant": "No. of times"}]
                              + [{"category": c, "noOfShareOffered": o, "noOfTotalMeant": t} for c, o, t in rows]}}
    return {"bidDetails": [{"category": c, "noOfSharesOffered": o, "noOfTime": t} for c, o, t in rows]}


ROWS = [("Qualified Institutional Buyers(QIBs)", "5047205", "125.51"),
        ("Foreign Institutional Investors(FIIs)", "", ""),
        ("Non Institutional Investors", "2523602", "50.60"),
        ("Non Institutional Investors(Bid amount of more than Ten Lakh Rupees)", "1682402", "55.81"),
        ("Non Institutional Investors(Bid amount of more than Two Lakh Rupees upto Ten Lakh Rupees)", "841200", "40.17"),
        ("Retail Individual Investors(RIIs)", "1682401", "25.74"),
        ("Employees", "32608", "17.81"),
        ("Total", "9285816.0", "86.69")]


def test_parse_subscription_prefers_consolidated_table():
    d = _cat(ROWS)
    d.update(_cat([(c, o, "1.0") for c, o, _ in ROWS], key="bidDetails"))  # NSE-only table, should be ignored
    s = parse_subscription(d)
    assert s["qib"] == 125.51 and s["nii"] == 50.60 and s["nii_big"] == 55.81 and s["nii_small"] == 40.17
    assert s["retail"] == 25.74 and s["employee"] == 17.81 and s["total"] == 86.69
    assert s["total_offered"] == 9285816.0 and s["retail_offered"] == 1682401


def test_parse_subscription_falls_back_to_bid_table_and_demand_graph():
    s = parse_subscription(_cat(ROWS, key="bidDetails"))
    assert s["total"] == 86.69
    sme = {"activeCat": {"dataList": [{"category": "Total", "noOfShareOffered": "0", "noOfTotalMeant": "0.00"}]},
           "demandGraphALL": {"TOTAL_BIDS": "6351600", "totalIssueSize": "3600000"}}
    s = parse_subscription(sme)
    assert s["total"] == pytest.approx(1.7643, abs=1e-3) and s["total_from_demand_graph"]


def test_issue_kind():
    assert issue_kind("Offer for Sale + Fresh Issue") == "both"
    assert issue_kind("Offer for Sale") == "ofs"
    assert issue_kind("Fresh Issue") == "fresh"
    assert issue_kind(None) == "unknown"


def test_p_up_reads_the_predicted_distribution():
    row = lambda *q: dict(zip(["q10", "q25", "q50", "q75", "q90"], q))
    assert M.p_up(row(-0.1, -0.05, 0.0, 0.05, 0.1)) == pytest.approx(0.5)
    assert M.p_up(row(-0.3, -0.2, -0.1, 0.0, 0.1)) == pytest.approx(0.25)
    high = M.p_up(row(0.05, 0.2, 0.4, 0.6, 0.8))
    low = M.p_up(row(-0.5, -0.4, -0.3, -0.2, -0.1))
    assert 0.9 < high <= 0.98 and 0.02 <= low < 0.1


def test_buckets():
    assert list(M.bucket([0.5, 3, 12, 99.9, 150]).astype(str)) == ["under 3x", "3–10x", "10–30x", "30–100x", "over 100x"]


def test_widen_keeps_median_and_scales_spread():
    P = pd.DataFrame([[-0.1, 0.0, 0.1, 0.2, 0.3]], columns=["q10", "q25", "q50", "q75", "q90"])
    W = M.widen(P, 1.5)
    assert W["q50"].iloc[0] == pytest.approx(0.1)
    assert W["q10"].iloc[0] == pytest.approx(-0.2) and W["q90"].iloc[0] == pytest.approx(0.4)
    assert M.widen(P, 1.0) is P


def test_heat_uses_only_earlier_listings():
    listed = pd.DataFrame({"listing_date": pd.to_datetime(["2026-01-01", "2026-02-01", "2026-03-01"]),
                           "gain_open": [0.1, 0.3, 0.9]})
    h = M.heat(pd.Timestamp("2026-03-01"), listed, days=60)
    assert h["heat_n"] == 2 and h["heat_gain"] == pytest.approx(0.2)  # the 1 March listing is not yet known


def test_format_ipo_escapes_html():
    from ipo.analyze import format_ipo
    a = {"symbol": "ABC", "company": "A & B <Ltd>", "segment": "MAIN", "status": "closed", "open_date": "2026-12-20",
         "close_date": "2026-12-22", "band": [100.0, 106.0], "lot": 140, "lot_value": 14840, "issue_size_cr": 500.0,
         "subscription": {"qib": 120.0, "nii": 40.0, "retail": 10.0, "total": 60.0},
         "estimate": {"q10": 0.05, "q25": 0.15, "q50": 0.3, "q75": 0.45, "q90": 0.6, "p_up": 0.93},
         "verdict": "apply", "if_allotted": {"q10": 742, "q50": 4452, "q90": 8904}, "allotment_odds": 0.1,
         "expected_per_application": 445, "comparables": [{"symbol": "X", "year": 2024, "total": 55.0, "gain_pct": 28.0}],
         "notes": []}
    text = format_ipo(a)
    assert "A &amp; B &lt;Ltd&gt;" in text and "<b>" in text
    assert "+30%" in text and "≥1 in 10" in text and "₹445" in text
