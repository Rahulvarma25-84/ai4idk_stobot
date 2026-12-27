"""
Weekly momentum portfolio: the swing engine that survived testing.

Each week, among liquid NSE shares in an uptrend and within 15% of their 1-year high,
hold the ones with the strongest 6- and 12-month gains per unit of volatility. A holding
is kept while it stays near the top of the ranking and sold when it drops out, so winners
run. When the market weakens, fewer positions are held (none in a clear downtrend).

`simulate` is the only trading logic: the backtest and the live paper portfolio both run
through it, so the live record is directly comparable with the tested one.

    python -m swing.momentum backtest     # reports/momentum_backtest.md, models/momentum_meta.json
    python -m swing.momentum today        # what the portfolio would hold now
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from swing.data import NIFTY, PRICES_PATH, ROOT, save_text

logger = logging.getLogger("swing.momentum")
META = ROOT / "models" / "momentum_meta.json"
REPORT = ROOT / "reports" / "momentum_backtest.md"
TEST_FROM = "2023-01-01"  # settings were chosen on 2017-2022; see the report for what was seen of later years


@dataclass(frozen=True)
class Rule:
    stocks: int = 15            # positions when the market is healthy
    keep: int = 35              # a holding stays while ranked this high
    near_high: float = 0.85     # close at least this share of the 1-year high
    min_turnover: float = 5e7   # Rs 5 crore median daily value traded
    min_price: float = 30.0


RULE = Rule()
SLIPPAGE = 0.001  # per side


def side_cost(value: float, sell: bool) -> float:
    """Rupees to trade `value` of shares for delivery on Groww: brokerage 0.1% (min 5, max 20),
    STT 0.1%, exchange fees, stamp duty on buys, DP charge on sells, GST, plus slippage."""
    brokerage = min(20.0, max(5.0, 0.001 * value))
    gst = 0.18 * (brokerage + (20.0 if sell else 0.0) + 0.00003 * value)
    return (brokerage + gst + (0.001 + 0.00003 + SLIPPAGE) * value + (20.0 if sell else 0.00015 * value))


# ── Signals (each day uses only data up to that day's close) ───────────────

def _z(x: pd.DataFrame, ok: pd.DataFrame) -> pd.DataFrame:
    x = x.where(ok)
    return x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1), axis=0)


def signals(W: dict, nifty: pd.Series, rule: Rule = RULE) -> dict:
    C = W["close"].ffill(limit=5)
    ma200, ma50 = C.rolling(200, min_periods=180).mean(), C.rolling(50, min_periods=40).mean()
    liquid = ((W["turnover"].rolling(20, min_periods=15).median() > rule.min_turnover)
              & (W["close"] > rule.min_price) & ma200.notna())
    vol = C.pct_change(fill_method=None).rolling(120, min_periods=90).std()
    score = _z((C.shift(5) / C.shift(126) - 1) / vol, liquid) + _z((C.shift(21) / C.shift(252) - 1) / vol, liquid)
    near = C / C.rolling(252, min_periods=200).max()
    ok = liquid & (C > ma200) & (C > ma50) & (near > rule.near_high)
    breadth = ((C > ma50) & liquid).sum(axis=1) / liquid.sum(axis=1).clip(lower=1)
    n = nifty.reindex(C.index.union(nifty.index)).ffill()
    trend = (n > n.rolling(200).mean()).reindex(C.index)
    exposure = 0.5 * (breadth.rolling(5).mean() > 0.4) + 0.5 * trend.astype(float)
    ret = C.pct_change(fill_method=None).where(liquid.shift(1, fill_value=False)).mean(axis=1)
    return {"score": score.where(ok), "exposure": exposure, "breadth": breadth, "near_high": near,
            "gain_6m": C.shift(5) / C.shift(126) - 1, "basket": (1 + ret.fillna(0)).cumprod()}


def rebalance_days(idx: pd.DatetimeIndex, offset: int = 0) -> np.ndarray:
    """The first trading session of each calendar week (offset: that many sessions later, for testing)."""
    wk = idx.to_period("W")
    return np.roll(np.r_[True, wk[1:] != wk[:-1]], offset)


# ── Portfolio engine ───────────────────────────────────────────────────────

@dataclass
class Result:
    equity: pd.Series
    trades: pd.DataFrame
    holdings: list = field(default_factory=list)  # open positions at the end
    orders: list = field(default_factory=list)    # decided on the last day, to be filled at the next open
    cash: float = 0.0


def simulate(W: dict, S: dict, start, end=None, capital: float = 100000, rule: Rule = RULE,
             rebalance: np.ndarray | None = None) -> Result:
    """Signals at the close of a rebalance day, fills at the next open, whole shares only, real fees.
    A stock locked at one price all day can't be traded, so that order lapses until the next rebalance."""
    idx, cols = W["close"].index, W["close"].columns
    O, H, L = (W[k].to_numpy(float) for k in ("open", "high", "low"))
    C = W["close"].ffill().to_numpy(float)
    score = S["score"].to_numpy(float)
    exposure = S["exposure"].to_numpy(float)
    rebalance = rebalance_days(idx) if rebalance is None else rebalance
    a = idx.searchsorted(pd.Timestamp(start))
    b = len(idx) if end is None else idx.searchsorted(pd.Timestamp(end), side="right")
    cash, held, equity, trades, pending = float(capital), {}, [], [], []

    for t in range(a, b):
        for side, k in pending:                       # sells come first and fund the buys
            px = O[t, k]
            if not px > 0 or H[t, k] == L[t, k]:
                continue
            if side == "SELL":
                h = held.pop(k)
                fee = side_cost(h["qty"] * px, True)
                cash += h["qty"] * px - fee
                net = h["qty"] * (px - h["price"]) - fee - h["fee"]
                trades.append({"symbol": cols[k], "entry_date": h["date"], "exit_date": idx[t], "entry": h["price"],
                               "exit": px, "qty": h["qty"], "profit": net, "ret": net / (h["qty"] * h["price"]),
                               "days": t - h["t"]})
            else:
                budget = min(size, cash)
                qty = int((budget * 0.996) // px)
                if qty < 1 or budget < 0.5 * size:
                    continue
                fee = side_cost(qty * px, False)
                cash -= qty * px + fee
                held[k] = {"qty": qty, "price": px, "fee": fee, "date": idx[t], "t": t}
        pending = []
        value = cash + sum(h["qty"] * C[t, k] for k, h in held.items())
        equity.append(value)
        if not rebalance[t]:
            continue
        s = score[t]
        rank = [k for k in np.argsort(np.where(np.isfinite(s), -s, np.inf))[:rule.keep] if np.isfinite(s[k])]
        slots = int(round(rule.stocks * exposure[t]))
        stay = [k for k in rank if k in held][:slots]
        size = value / rule.stocks
        buys = [k for k in rank[:rule.stocks] if k not in held and C[t, k] <= size][:max(0, slots - len(stay))]
        pending = [("SELL", k) for k in held if k not in stay] + [("BUY", k) for k in buys]

    last = b - 1
    holdings = [{"symbol": cols[k], "qty": h["qty"], "entry": h["price"], "entry_date": h["date"], "days": last - h["t"],
                 "close": C[last, k], "ret": C[last, k] / h["price"] - 1, "value": h["qty"] * C[last, k]}
                for k, h in held.items()]
    orders = [{"side": sd, "symbol": cols[k], "close": C[last, k],
               "qty": held[k]["qty"] if sd == "SELL" else int(size * 0.996 // C[last, k])} for sd, k in pending]
    tr = pd.DataFrame(trades, columns=["symbol", "entry_date", "exit_date", "entry", "exit", "qty", "profit", "ret", "days"])
    return Result(pd.Series(equity, index=idx[a:b]), tr, holdings, orders, cash)


# ── Measurement ────────────────────────────────────────────────────────────

def stats(eq: pd.Series, trades: pd.DataFrame | None = None) -> dict:
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1 / 365)
    d = eq.pct_change().dropna()
    out = {"cagr_pct": round(((eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1) * 100, 1),
           "max_drawdown_pct": round(float((1 - eq / eq.cummax()).max() * 100), 1),
           "sharpe": round(float(d.mean() / d.std() * 252 ** 0.5), 2) if d.std() > 0 else None}
    if trades is not None and len(trades):
        w, l = trades[trades["ret"] > 0]["ret"], trades[trades["ret"] <= 0]["ret"]
        out |= {"trades": int(len(trades)), "trades_per_year": round(len(trades) / years), "win_rate_pct": round(len(w) / len(trades) * 100, 1),
                "avg_win_pct": round(float(w.mean() * 100), 1) if len(w) else None, "avg_loss_pct": round(float(l.mean() * 100), 1) if len(l) else None,
                "avg_trade_pct": round(float(trades["ret"].mean() * 100), 2), "avg_days": round(float(trades["days"].mean()))}
    return out


def nifty_series() -> pd.Series:
    return pd.read_parquet(PRICES_PATH, columns=["date", "close"],
                           filters=[("ticker", "==", NIFTY)]).set_index("date")["close"].sort_index()


def _year_returns(eq: pd.Series) -> dict:
    last = eq.groupby(eq.index.year).last()
    first = last.shift(1).fillna(eq.iloc[0])
    return {int(y): round(float(v) * 100, 1) for y, v in (last / first - 1).items()}


def backtest(since: str = "2020-01-01", capital: float = 100000) -> dict:
    """Test on every NSE share that was liquid at the time, delisted ones included."""
    from swing.bhav import load_panel
    W, nifty = load_panel(since), nifty_series()
    S = signals(W, nifty)
    idx = W["close"].index
    start = idx[min(265, len(idx) - 2)]  # a year of history is needed before the first signal
    run = lambda a, b=None, **kw: simulate(W, S, a, b, kw.pop("capital", capital), **kw)
    full = run(start)
    basket, nif = S["basket"][start:], nifty.reindex(idx).ffill()[start:]
    out = {"tested_at": datetime.now().isoformat(timespec="seconds"), "rule": asdict(RULE), "capital": capital,
           "period": f"{start:%Y-%m-%d} to {idx[-1]:%Y-%m-%d}", "test_from": TEST_FROM,
           "shares_ever_eligible": int(S["score"].notna().any().sum()), "stats": {}, "by_year": []}
    for name, a, b in (("full", start, None), ("before", start, "2022-12-31"), ("test", TEST_FROM, None)):
        r = run(a, b)
        out["stats"][name] = {"strategy": stats(r.equity, r.trades), "basket": stats(basket[a:b]), "nifty": stats(nif[a:b])}
    test = out["stats"]["test"]
    # Is it the ranking, or just the filters and luck? Same rules with the ranking shuffled.
    rng = np.random.default_rng(7)
    rand = []
    for _ in range(12):  # a fixed random preference per stock, so turnover stays realistic
        noise = pd.DataFrame(np.broadcast_to(rng.random(S["score"].shape[1]), S["score"].shape), idx, S["score"].columns)
        shuffled = dict(S, score=noise.where(S["score"].notna()))
        rand.append(stats(simulate(W, shuffled, TEST_FROM, None, capital).equity)["cagr_pct"])
    test["random_ranking_cagr_pct"] = [min(rand), round(float(np.median(rand)), 1), max(rand)]
    test["random_rankings_beaten"] = int(sum(test["strategy"]["cagr_pct"] > x for x in rand))
    other = [stats(run(TEST_FROM, rebalance=rebalance_days(idx, o)).equity)["cagr_pct"] for o in range(5)]
    test["by_rebalance_weekday_cagr_pct"] = other
    big = run(TEST_FROM, capital=capital * 10)
    test["at_10x_capital"] = stats(big.equity, big.trades)
    ys, yb, yn = _year_returns(full.equity), _year_returns(basket), _year_returns(nif)
    for y in ys:
        t = full.trades[full.trades["exit_date"].dt.year == y]
        out["by_year"].append({"year": y, "strategy_pct": ys[y], "basket_pct": yb.get(y), "nifty_pct": yn.get(y),
                               "trades": int(len(t)), "win_rate_pct": round(float((t["ret"] > 0).mean() * 100), 1) if len(t) else None})
    r = run(TEST_FROM)
    p = r.trades["profit"]
    for k in (5, 10):
        test[f"profit_share_of_best_{k}_trades_pct"] = round(float(p.nlargest(k).sum() / p.sum() * 100)) if p.sum() > 0 else None
    # Could the lead be luck? Resample the monthly lead in 3-month blocks.
    m = np.log(pd.DataFrame({"s": r.equity, "basket": basket[TEST_FROM:], "nifty": nif[TEST_FROM:]}).resample("ME").last()).diff().dropna()
    for k in ("basket", "nifty"):
        d = (m["s"] - m[k]).to_numpy()
        starts = rng.integers(0, len(d) - 2, (4000, max(1, len(d) // 3)))
        lead = d[starts[:, :, None] + np.arange(3)].mean(axis=(1, 2)) * 1200
        test[f"chance_lead_over_{k}_is_real_pct"] = round(float((lead > 0).mean() * 100))
    out["failed_checks"] = failed_checks(out)
    return out


def failed_checks(m: dict | None) -> list:
    """The pass marks, set before the rule was tested on the full NSE history. Any failure means the orders are
    shown as tracking only, not as suggestions. A monthly re-test can withdraw a pass but never grant one:
    re-rolling the same test until it passes proves nothing."""
    if not m:
        return ["the rule hasn't been tested yet (python -m swing.momentum backtest)"]
    t = m["stats"]["test"]
    s, b, n = (t[k]["cagr_pct"] for k in ("strategy", "basket", "nifty"))
    checks = [(s > b and s > n, f"returned {s}% a year against {b}% for all liquid shares and {n}% for Nifty"),
              (t["random_rankings_beaten"] >= 11, f"beat only {t['random_rankings_beaten']} of 12 random rankings"),
              (min(t["by_rebalance_weekday_cagr_pct"]) > n, "lost to Nifty when rebalanced on another weekday"),
              (t["strategy"]["max_drawdown_pct"] <= 40, f"fell {t['strategy']['max_drawdown_pct']}% from its peak")]
    failed = [why for ok, why in checks if not ok]
    if not failed and m.get("failed_on"):
        failed = [f"failed its test on {m['failed_on']}, and passing the same test later doesn't undo that; it needs a good live record"]
    return failed


def save(m: dict) -> None:
    """Store a test result, remembering the first time the rule failed."""
    before = json.loads(META.read_text(encoding="utf-8")) if META.exists() else {}
    m["failed_on"] = before.get("failed_on") or (m["tested_at"][:10] if failed_checks(m) else None)
    m["failed_checks"] = failed_checks(m)
    save_text(META, json.dumps(m, indent=1))
    write_report(m)


def write_report(m: dict) -> None:
    t, f, r = m["stats"]["test"], m["stats"]["before"], m["rule"]
    row = lambda n, x: (f"| {n} | {x['cagr_pct']}% | {x['max_drawdown_pct']}% | {x['sharpe']} | "
                        f"{x.get('trades_per_year', '')} | {str(x['win_rate_pct']) + '%' if 'win_rate_pct' in x else ''} |")
    head = ["| | Return per year | Worst fall | Sharpe | Trades a year | Win rate |", "|---|---|---|---|---|---|"]
    s = t["strategy"]
    L = ["# Weekly momentum portfolio: backtest", "",
         f"Generated {m['tested_at']}. Data: NSE daily files, {m['period']}, including companies later delisted "
         f"({m['shares_ever_eligible']} different shares qualified at some point).", "",
         f"Rule: once a week hold up to {r['stocks']} liquid shares (Rs {r['min_turnover'] / 1e7:.0f} crore+ traded daily) in an uptrend and within "
         f"{(1 - r['near_high']) * 100:.0f}% of their 1-year high, ranked by 6- and 12-month gain per unit of volatility. Sell when a holding "
         f"leaves the top {r['keep']} or breaks its uptrend. Hold half as many when the market weakens, none in a clear downtrend.",
         f"Orders fill at the next day's open, whole shares only, starting with Rs {m['capital']:,.0f}, after Groww's fees, taxes on trades "
         "(STT, stamp duty, GST) and 0.1% slippage each way. Income tax on gains is not deducted.", "",
         f"## Test years: {m['test_from'][:4]} onwards", "",
         "The settings were chosen on 2017-2022 (Yahoo prices of today's index members). These later years are mostly, not fully, unseen: "
         "an earlier 10-stock version and one alternative rule were run on them once with Yahoo prices, and the better of the two was kept. "
         "Expect live results to be somewhat worse than this table.", "", *head,
         row("**This strategy**", s), row("All liquid shares, equal weight, no costs", t["basket"]), row("Nifty 50", t["nifty"]), "",
         f"- Average win {s['avg_win_pct']:+}%, average loss {s['avg_loss_pct']:+}%, held about {s['avg_days']} trading days. "
         "It wins less than half the time and makes money because wins are much bigger than losses.",
         f"- Same rules with the ranking shuffled at random (12 runs): {t['random_ranking_cagr_pct'][0]}% to {t['random_ranking_cagr_pct'][2]}% a year, "
         f"middle {t['random_ranking_cagr_pct'][1]}%. The real ranking beat {t['random_rankings_beaten']} of 12.",
         f"- Rebalancing on a different day of the week: {', '.join(str(x) + '%' for x in t['by_rebalance_weekday_cagr_pct'])} a year.",
         f"- The best 5 trades made {t['profit_share_of_best_5_trades_pct']}% of the profit and the best 10 made {t['profit_share_of_best_10_trades_pct']}%: "
         "without a few big winners there is no profit.",
         f"- Chance that the lead is real rather than luck: {t['chance_lead_over_basket_is_real_pct']}% against all liquid shares, "
         f"{t['chance_lead_over_nifty_is_real_pct']}% against Nifty (95% is the usual bar for proof).",
         f"- With 10 times the capital (lower fees per rupee): {t['at_10x_capital']['cagr_pct']}% a year.", "",
         "## Pass marks (set before this test was run on the full NSE history)", "",
         "Beat all liquid shares and Nifty; beat 11 of 12 random rankings; beat Nifty on every rebalance weekday; never fall more than 40%.", "",
         ("**Passed all four**: orders are published as paper-trading suggestions." if not m["failed_checks"] else
          "**Failed**, so orders are for tracking only: " + "; ".join(m["failed_checks"]) + "."), "",
         "## Earlier years (used while choosing the rule)", "", *head, row("This strategy", f["strategy"]), row("All liquid shares", f["basket"]),
         row("Nifty 50", f["nifty"]), "", "## Year by year", "", "| Year | Strategy | All liquid shares | Nifty 50 | Trades closed | Win rate |", "|---|---|---|---|---|---|"]
    L += [f"| {y['year']} | {y['strategy_pct']}% | {y['basket_pct']}% | {y['nifty_pct']}% | {y['trades']} | {y['win_rate_pct']}% |" for y in m["by_year"]]
    L += ["", "## Limits", "",
          "- A few years is a short test. Expect worse than this live, and falls at least as deep as the worst shown.",
          "- Momentum can lose for a year or more, usually when the market turns suddenly.",
          "- Stocks locked in a circuit all day are treated as untradable; partial fills are not modelled."]
    save_text(REPORT, "\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser(description="Weekly momentum portfolio")
    ap.add_argument("command", choices=["backtest", "today"])
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.command == "backtest":
        res = backtest()
        save(res)
        print(REPORT.read_text(encoding="utf-8"))
    else:
        from swing import live
        print(live.format_brief(live.evening(publish=False), html_mode=False))


if __name__ == "__main__":
    main()
