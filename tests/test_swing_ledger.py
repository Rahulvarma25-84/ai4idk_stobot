"""The paper ledger must judge trades exactly like the backtest does."""

import numpy as np
import pandas as pd
import pytest

from swing.features import ROUND_TRIP_COST
from swing.labels import HORIZON, _simulate
from swing.ledger import evaluate_trade

CODE = {0: "STOP", 1: "TIME", 2: "TARGET"}


def random_path(rng, n):
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    open_ = close * np.exp(rng.normal(0, 0.01, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.012, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.012, n)))
    dates = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close})


@pytest.mark.parametrize("seed", range(300))
def test_ledger_matches_backtest_simulator(seed):
    rng = np.random.default_rng(seed)
    n = HORIZON + 3
    df = random_path(rng, n)
    c0 = df["close"].iloc[0]
    stop, target = c0 * (1 - rng.uniform(0.02, 0.08)), c0 * (1 + rng.uniform(0.03, 0.12))
    sl, tp = np.full(n, stop), np.full(n, target)
    e, oc, xp, hd = _simulate(*(df[k].to_numpy() for k in ("open", "high", "low", "close")), sl, tp, HORIZON)

    ev = evaluate_trade(df.iloc[1:1 + HORIZON], stop, target, "large")
    if oc[0] == -1:
        assert ev["status"] == "SKIPPED"
        return
    assert ev["status"] == "CLOSED"
    assert ev["outcome"] == CODE[int(oc[0])]
    assert ev["days_held"] == hd[0]
    assert ev["exit_price"] == pytest.approx(xp[0])
    assert ev["net_return"] == pytest.approx(xp[0] / e[0] - 1 - ROUND_TRIP_COST["large"])


def test_open_trade_reports_unrealised():
    df = pd.DataFrame({"date": pd.bdate_range("2025-01-01", periods=3),
                       "open": [100, 101, 102], "high": [101, 102, 103],
                       "low": [99.5, 100.5, 101.5], "close": [100.5, 101.5, 102.5]})
    ev = evaluate_trade(df, stop=95, target=110, tier="large")
    assert ev["status"] == "OPEN" and ev["days_held"] == 3
    assert ev["net_return"] == pytest.approx(102.5 / 100 - 1)


def test_no_bars_yet_is_pending():
    empty = pd.DataFrame(columns=["date", "open", "high", "low", "close"])
    assert evaluate_trade(empty, 95, 110, "large") == {"status": "PENDING"}
