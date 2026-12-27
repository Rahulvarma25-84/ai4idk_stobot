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


def _toy(n=80, seed=1):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.normal(size=(n, len(M.FEATURES))), columns=M.FEATURES)
    X["l_qib"] = rng.uniform(0, 5, n)
    return X, pd.Series(0.12 * X["l_qib"] - 0.25 + rng.normal(0, 0.03, n))


def test_model_survives_save_and_load(tmp_path, monkeypatch):
    import json
    X, y = _toy()
    models = M.fit(X, y)
    monkeypatch.setattr(M, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(M, "META", tmp_path / "ipo_meta.json")
    for q, b in models["trees"].items():
        b.save_model(str(tmp_path / f"ipo_q{int(q * 100)}.txt"))
    models["up"].save_model(str(tmp_path / "ipo_up.txt"))
    M.META.write_text(json.dumps({"quantiles": M.QUANTILES, "linear": models["lin"]}))
    loaded, _ = M.load_models()
    a, b = M.predict(models, X.head(9), 1.3), M.predict(loaded, X.head(9), 1.3)
    assert np.allclose(a, b)
    assert (a[M.QCOLS].diff(axis=1).iloc[:, 1:] >= -1e-9).all().all() and a["p_up"].between(0, 1).all()


def test_more_institutional_demand_raises_the_chance():
    X, y = _toy()
    row = X.head(1).copy()
    lo, hi = row.assign(l_qib=0.5), row.assign(l_qib=4.5)
    m = M.fit(X, y)
    assert M.predict(m, hi)["p_up"].iloc[0] > M.predict(m, lo)["p_up"].iloc[0] + 0.3


def test_early_calls_never_say_skip():
    from ipo.analyze import verdict
    assert [verdict(p, True) for p in (.95, .85, .6, .3)] == ["strong", "apply", "toss-up", "skip"]
    assert [verdict(p, False) for p in (.95, .85, .6, .3)] == ["strong", "apply", "wait", "wait"]


def test_book_locks_only_on_numbers_from_4pm_of_closing_day():
    from ipo.analyze import book_locked
    assert not book_locked("open", "2026-12-30", "2026-12-30T15:45:00")
    assert not book_locked("open", "2026-12-30", "2026-12-29T19:00:00")
    assert not book_locked("open", "2026-12-30", None)
    assert book_locked("open", "2026-12-30", "2026-12-30T16:00:00")
    assert book_locked("closed", "2026-12-30", None) and not book_locked("upcoming", "2026-12-30", None)


def test_parse_update_time():
    from ipo.nse import parse_update_time
    assert parse_update_time({"activeCat": {"updateTime": "Updated as on 10-Sep-2026 19:00:00"}}) == "2026-09-10T19:00:00"
    assert parse_update_time({"activeCat": {"updateTime": None}}) is None and parse_update_time({}) is None


def _closing(sym, p, locked):
    from ipo.analyze import verdict
    return {"symbol": sym, "company": f"{sym} & Co", "segment": "MAIN", "status": "open", "close_date": "2026-12-30",
            "open_date": "2026-12-28", "band": [100, 106], "notes": [], "subscription": {"total": 5.0}, "book_locked": locked,
            "data_time": "2026-12-30T16:03:00" if locked else "2026-12-30T14:15:00", "verdict": verdict(p, locked),
            "estimate": {"q10": -.1, "q25": 0, "q50": .1, "q75": .2, "q90": .3, "p_up": p}}


def test_closing_day_messages_say_what_to_do():
    from ipo.analyze import format_closing
    early = format_closing([_closing("GOOD", .95, False), _closing("WEAK", .3, False)], final=False)
    assert "Apply now and approve the mandate</b>: <b>GOOD</b>" in early
    assert "don't approve the UPI mandate yet</b>: <b>WEAK</b>" in early and "Skip" not in early
    final = format_closing([_closing("GOOD", .95, True), _closing("WEAK", .3, True)], final=True)
    assert "Approve the UPI mandate before 5 pm</b>: <b>GOOD</b>" in final and "let the mandate expire: <b>WEAK</b>" in final
    assert "before the 4 pm lock" not in final
    assert "before the 4 pm lock" in format_closing([_closing("LAG", .3, False)], final=True)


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


def test_final_call_goes_out_even_if_nothing_can_be_saved(monkeypatch):
    import sqlite3
    from ipo import analyze
    from swing import agent
    sent = []
    a = {"symbol": "ABC", "estimate": {"p_up": 0.95}, "book_locked": True}
    monkeypatch.setattr(agent.ledger, "get_state", lambda k: None)
    monkeypatch.setattr(agent, "notify", lambda text, dry: sent.append(text))
    monkeypatch.setattr(analyze, "closing_today", lambda: [a])
    monkeypatch.setattr(analyze, "format_closing", lambda c, final: "call")

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(analyze, "record_prediction", full)
    with pytest.raises(sqlite3.OperationalError):
        agent.ipo_final(force=True)
    assert sent == ["call"]


def test_nifty_falls_back_to_the_saved_copy(tmp_path, monkeypatch):
    import os
    import yfinance
    monkeypatch.setattr(M, "CACHE_DIR", tmp_path)
    (tmp_path / "ipo").mkdir()
    path = tmp_path / "ipo" / "nifty.parquet"
    pd.DataFrame({"close": [1.0, 2.0]}, index=pd.to_datetime(["2026-12-22", "2026-12-23"])).to_parquet(path)
    os.utime(path, (0, 0))                                     # old, so a refresh is attempted

    def down(*a, **k):
        raise ConnectionError("no internet")
    monkeypatch.setattr(yfinance, "download", down)
    assert M.nifty().iloc[-1] == 2.0


def test_failed_save_keeps_the_old_file(tmp_path):
    from swing.data import save_file, save_text
    f = tmp_path / "x.json"
    save_text(f, "old")

    def full(tmp):
        tmp.write_text("ha")
        raise OSError(28, "No space left on device")
    save_file(f, full, optional=True)
    with pytest.raises(OSError):
        save_file(f, full)
    assert f.read_text() == "old" and [p.name for p in tmp_path.iterdir()] == ["x.json"]
