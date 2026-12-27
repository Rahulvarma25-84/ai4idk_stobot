from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from swing import bhav, live
from swing import momentum as mo


def panel(prices: dict, start="2026-01-05"):
    """Open = previous close, a small daily range, plenty of turnover."""
    c = pd.DataFrame(prices, dtype=float)
    c.index = pd.bdate_range(start, periods=len(c), name="date")
    o = c.shift(1).fillna(c.iloc[0])
    return {"open": o, "high": np.maximum(o, c) * 1.01, "low": np.minimum(o, c) * 0.99, "close": c, "turnover": c * 0 + 1e9}


def scores(W, table, exposure=1.0):
    idx = W["close"].index
    return {"score": pd.DataFrame(table, index=idx, columns=W["close"].columns), "exposure": pd.Series(exposure, index=idx)}


def test_side_cost_matches_a_hand_worked_order():
    # Rs 10,000 sold: brokerage 10, DP 20, GST 18% of 30.3, STT 10, exchange 0.3, slippage 10
    assert mo.side_cost(10000, True) == pytest.approx(10 + 20 + 0.18 * 30.3 + 10 + 0.3 + 10)
    assert mo.side_cost(1000, False) == pytest.approx(5 + 0.18 * 5.03 + 1 + 0.03 + 1 + 0.15)


def test_orders_fill_at_the_next_open_and_books_balance():
    W = panel({"A": np.linspace(100, 130, 15), "B": np.linspace(100, 90, 15)})
    t = np.zeros((15, 2)); t[:, 0] = 1; t[5:, 1] = 2          # B overtakes A in week 2
    rule = mo.Rule(stocks=1, keep=1)
    r = mo.simulate(W, scores(W, t), W["close"].index[0], capital=10000, rule=rule)
    a = r.trades.iloc[0]
    assert a.symbol == "A" and a.entry_date == W["close"].index[1] and a.entry == W["open"]["A"].iloc[1]
    assert a.exit_date == W["close"].index[6] and a.exit == W["open"]["A"].iloc[6]
    held = r.holdings[0]
    assert held["symbol"] == "B" and float(held["qty"]).is_integer()
    assert r.equity.iloc[-1] == pytest.approx(r.cash + held["value"])


def test_locked_stock_cannot_be_traded():
    W = panel({"A": [100.0] * 8})
    for k in ("high", "low"):
        W[k].iloc[1] = 100.0                                   # locked at one price on the fill day
    r = mo.simulate(W, scores(W, np.ones((8, 1))), W["close"].index[0], W["close"].index[4], rule=mo.Rule(stocks=1, keep=1))
    assert not r.holdings and r.trades.empty


def test_no_exposure_sells_everything():
    W = panel({"A": np.linspace(100, 120, 12)})
    s = scores(W, np.ones((12, 1)))
    s["exposure"].iloc[5:] = 0.0
    r = mo.simulate(W, s, W["close"].index[0], rule=mo.Rule(stocks=1, keep=1))
    assert not r.holdings and len(r.trades) == 1


def test_signals_do_not_look_ahead():
    rng = np.random.default_rng(3)
    W = panel({f"S{i}": 100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, 420))) for i in range(30)}, "2024-01-01")
    nifty = W["close"].mean(axis=1)
    cut = 400
    a = mo.signals(W, nifty)
    b = mo.signals({k: v.iloc[:cut] for k, v in W.items()}, nifty.iloc[:cut])
    pd.testing.assert_series_equal(a["score"].iloc[cut - 1], b["score"].iloc[-1])
    assert a["exposure"].iloc[cut - 1] == b["exposure"].iloc[-1]


def test_action_factor():
    assert bhav.action_factor("Bonus 1:1") == 0.5
    assert bhav.action_factor("Bonus 1:4") == 0.8
    assert bhav.action_factor("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share") == pytest.approx(0.2)
    assert bhav.action_factor("Interim Dividend - Rs 5 Per Share") == 1.0


def test_split_is_adjusted_only_when_the_price_moved(tmp_path, monkeypatch):
    monkeypatch.setattr(bhav, "ACTIONS", tmp_path / "a.parquet")
    d = pd.bdate_range("2026-01-05", periods=4, name="date")
    pd.DataFrame({"symbol": ["X", "Y"], "subject": ["", ""], "ex_date": [d[2]] * 2, "factor": [0.5, 0.5]}).to_parquet(bhav.ACTIONS)
    c = pd.DataFrame({"X": [200, 200, 101, 102.0], "Y": [50, 50, 51, 52.0]}, index=d)
    f = bhav._adjustments({"close": c, "open": c.assign(X=[200, 200, 100, 102.0])}, {})
    assert f["X"].tolist() == [0.5, 0.5, 1, 1] and f["Y"].tolist() == [1, 1, 1, 1]


def test_funds_are_not_companies():
    assert bhav.is_fund("GOLDBEES") and bhav.is_fund("NATCO-RE") and bhav.is_fund("ODDNAME", funds={"ODDNAME"})
    assert not bhav.is_fund("RELIANCE") and not bhav.is_fund("SILVERTUC", companies={"SILVERTUC"})


def test_publishing_rules():
    fri, mon = pd.Timestamp("2027-01-01"), pd.Timestamp("2027-01-04")
    assert live.before_next_open(fri, datetime(2027, 1, 3, 20, 0)) and live.before_next_open(fri, datetime(2027, 1, 4, 8, 0))
    assert not live.before_next_open(fri, datetime(2027, 1, 4, 9, 30))
    assert live.rebalance_due(mon, ["2027-01-01"]) and not live.rebalance_due(mon + pd.Timedelta(days=2), ["2027-01-04"])


def test_live_portfolio_only_trades_on_published_days(tmp_path, monkeypatch):
    monkeypatch.setenv("BUZZFLOW_DB", str(tmp_path / "t.db"))
    monkeypatch.setattr(live, "LATEST", tmp_path / "live.json")
    rng = np.random.default_rng(5)
    W = panel({f"S{i}": 100 * np.exp(np.cumsum(rng.normal(0.002, 0.01, 330))) for i in range(25)}, "2025-06-02")
    nifty = W["close"].mean(axis=1)
    idx = W["close"].index
    mondays = [i for i in range(300, 325) if idx[i].weekday() == 0]
    i = mondays[0]
    see = lambda n: ({k: v.iloc[:n + 1] for k, v in W.items()}, nifty.iloc[:n + 1])
    at = lambda n, h: datetime(idx[n].year, idx[n].month, idx[n].day, h, 0)
    missed = live.evening(True, at(i + 1, 10), *see(i))         # PC was off; run after the next open
    assert not missed["rebalanced"] and not live.published()
    first = live.evening(True, at(i + 1, 21), *see(i + 1))      # caught up that evening
    assert first["rebalanced"] and first["orders"] and not first["holdings"]
    second = live.evening(True, at(i + 2, 21), *see(i + 2))
    assert not second["rebalanced"] and {h["symbol"] for h in second["holdings"]} <= {o["symbol"] for o in first["orders"]}
    assert second["holdings"] and all(h["entry_date"] == f"{idx[i + 2]:%Y-%m-%d}" for h in second["holdings"])
    assert "Holding" in live.format_brief(second)


def test_full_disk_is_reported_and_the_nightly_limit_is_lower(monkeypatch, tmp_path):
    days = pd.DataFrame({"date": pd.to_datetime(["2026-12-23"]), "ticker": [bhav.NIFTY]})
    days.to_parquet(tmp_path / "prices.parquet")
    monkeypatch.setattr(bhav, "PRICES_PATH", tmp_path / "prices.parquet")
    monkeypatch.setattr(bhav, "BHAV_DIR", tmp_path / "bhav")
    monkeypatch.setattr(bhav, "_free_gb", lambda: 0.5)
    asked = []

    class FakeNSE:
        def get(self, url, **kw):
            asked.append(url)
            return (b"SYMBOL, SERIES, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, CLOSE_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, DELIV_PER\n"
                    b"ABC, EQ, 10, 10, 11, 9, 10.5, 100, 5, 40\n")
    monkeypatch.setattr("ipo.nse.NSE", FakeNSE)
    with pytest.raises(OSError, match="free some space"):      # the multi-year download refuses to start
        bhav.download(2026)
    assert not asked
    bhav.download(2026, min_free_gb=bhav.MIN_FREE_NIGHTLY_GB)  # one evening's small file still goes through
    assert len(asked) == 1 and (tmp_path / "bhav" / "2026-12.parquet").exists()


def test_parse_bhav_reads_text_and_mislabelled_excel():
    import io
    df = pd.DataFrame({"SYMBOL": ["ABC", "XYZ"], " SERIES": [" EQ", " GB"], " PREV_CLOSE": [10, 1], " OPEN_PRICE": [10, 1], " HIGH_PRICE": [11, 1],
                       " LOW_PRICE": [9, 1], " CLOSE_PRICE": [10.5, 1], " TTL_TRD_QNTY": [100, 1], " TURNOVER_LACS": [5, 1], " DELIV_PER": ["40", "-"]})
    book = io.BytesIO()
    df.to_excel(book, index=False)
    for raw in (df.to_csv(index=False).encode(), book.getvalue()):
        out = bhav.parse_bhav(raw, "2022-08-08")
        assert out["symbol"].tolist() == ["ABC"] and out["close"].iloc[0] == 10.5 and out["deliv_pct"].iloc[0] == 40


def test_a_rule_that_misses_a_pass_mark_is_tracking_only(monkeypatch):
    def meta(**kw):
        t = {"strategy": {"cagr_pct": 20.0, "max_drawdown_pct": 30.0, "win_rate_pct": 35.0}, "basket": {"cagr_pct": 15.0}, "nifty": {"cagr_pct": 9.0},
             "random_rankings_beaten": 12, "by_rebalance_weekday_cagr_pct": [18.0, 12.0]}
        return {"test_from": "2023-01-01", "stats": {"test": t | kw}}
    assert mo.failed_checks(meta()) == []
    assert mo.failed_checks(None) and mo.failed_checks(meta(basket={"cagr_pct": 21.0})) and mo.failed_checks(meta(random_rankings_beaten=10))
    assert mo.failed_checks(meta(by_rebalance_weekday_cagr_pct=[18.0, 8.0]))
    state = {"asof": "2027-01-04", "exposure": 1.0, "breadth_pct": 60, "paused": None, "orders": [], "holdings": [], "rebalanced": False}
    monkeypatch.setattr(live, "tested", lambda: meta())
    assert "Tracking only" not in live.format_brief(state)
    monkeypatch.setattr(live, "tested", lambda: meta(random_rankings_beaten=3))
    assert "Tracking only" in live.format_brief(state)


def test_a_retest_can_withdraw_a_pass_but_not_grant_one(tmp_path, monkeypatch):
    monkeypatch.setattr(mo, "META", tmp_path / "meta.json")
    monkeypatch.setattr(mo, "write_report", lambda m: None)

    def result(beaten, day):
        return {"tested_at": f"{day}T10:00:00", "stats": {"test": {
            "strategy": {"cagr_pct": 20.0, "max_drawdown_pct": 30.0}, "basket": {"cagr_pct": 15.0}, "nifty": {"cagr_pct": 9.0},
            "random_rankings_beaten": beaten, "by_rebalance_weekday_cagr_pct": [18.0]}}}
    seen = []
    for beaten, day in ((12, "2026-11-01"), (10, "2026-12-01"), (12, "2027-01-01")):
        mo.save(result(beaten, day))
        seen.append(live.tested()["failed_checks"])
    assert seen[0] == [] and "10 of 12" in seen[1][0] and "2026-12-01" in seen[2][0]
