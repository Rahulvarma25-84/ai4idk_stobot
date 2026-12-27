"""
Live paper portfolio for the weekly momentum rule.

Each evening: fetch NSE's daily file, replay the portfolio through the backtest's own engine,
and once a week publish the orders for the next open. A rebalance counts only if it was
published before that open, so the paper record can never be improved in hindsight.
"""

from __future__ import annotations

import html
import json
import logging
import os
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from swing import ledger
from swing import momentum as mo
from swing.data import CACHE_DIR

logger = logging.getLogger("swing.live")
LATEST = CACHE_DIR / "swing_live.json"
WARMUP_DAYS = 420  # calendar days of history the signals need


def _table(c):
    c.execute("""CREATE TABLE IF NOT EXISTS swing_rebalances (
        signal_date TEXT PRIMARY KEY, published_at TEXT NOT NULL, capital REAL NOT NULL, exposure REAL, orders TEXT NOT NULL)""")


def published() -> list:
    with ledger._db() as c:
        _table(c)
        return [dict(r) for r in c.execute("SELECT * FROM swing_rebalances ORDER BY signal_date")]


def before_next_open(asof: pd.Timestamp, now: datetime) -> bool:
    """True while orders based on `asof` can still be placed for the next session's 9:15 am open."""
    nxt = asof + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return now.replace(tzinfo=None) < datetime(nxt.year, nxt.month, nxt.day, 9, 0)


def rebalance_due(asof: pd.Timestamp, done: list) -> bool:
    """Once per calendar week, on the first session that could be published in time."""
    return asof.to_period("W") not in {pd.Timestamp(d).to_period("W") for d in done}


def evening(publish: bool = True, now: datetime | None = None, W: dict | None = None, nifty: pd.Series | None = None) -> dict:
    now = now or datetime.now()
    log = published()
    nifty = mo.nifty_series() if nifty is None else nifty
    first = pd.Timestamp(log[0]["signal_date"]) if log else nifty.index[-1]
    if W is None:
        from swing.bhav import load_panel
        W = load_panel(f"{first - timedelta(days=WARMUP_DAYS):%Y-%m-%d}")
    S, idx = mo.signals(W, nifty), W["close"].index
    asof = idx[-1]
    capital = log[0]["capital"] if log else float(os.getenv("SWING_CAPITAL", 100000))
    paused = ledger.get_state("paused")
    done = [r["signal_date"] for r in log]
    due = not paused and rebalance_due(asof, done) and before_next_open(asof, now)
    days = {pd.Timestamp(d) for d in done} | ({asof} if due else set())
    state = {"asof": f"{asof:%Y-%m-%d}", "generated_at": now.isoformat(timespec="seconds"), "paused": paused, "rebalanced": due,
             "exposure": float(S["exposure"].iloc[-1]), "breadth_pct": round(float(S["breadth"].iloc[-1]) * 100),
             "max_stocks": mo.RULE.stocks, "capital": capital, "orders": [], "holdings": [], "trades": [], "value": capital, "cash": capital}
    if days:
        r = mo.simulate(W, S, min(days), None, capital, rebalance=np.asarray(idx.isin(sorted(days))))
        gain = S["gain_6m"].iloc[-1]
        near = S["near_high"].iloc[-1]
        state.update(
            value=round(float(r.equity.iloc[-1])), cash=round(r.cash), started=f"{min(days):%Y-%m-%d}",
            return_pct=round((float(r.equity.iloc[-1]) / capital - 1) * 100, 2),
            drawdown_pct=round(float((1 - r.equity / r.equity.cummax()).iloc[-1]) * 100, 1),
            nifty_pct=round(float(nifty.iloc[-1] / nifty[:min(days)].iloc[-1] - 1) * 100, 2),
            holdings=[dict(h, entry_date=f"{h['entry_date']:%Y-%m-%d}", ret_pct=round(h.pop("ret") * 100, 1), entry=round(h["entry"], 2),
                           close=round(h["close"], 2), value=round(h["value"])) for h in sorted(r.holdings, key=lambda h: -h["ret"])],
            orders=[dict(o, close=round(o["close"], 2), gain_6m_pct=round(float(gain[o["symbol"]]) * 100),
                         below_high_pct=round((1 - float(near[o["symbol"]])) * 100, 1)) for o in r.orders],
            trades=[{"symbol": t.symbol, "entry_date": f"{t.entry_date:%Y-%m-%d}", "exit_date": f"{t.exit_date:%Y-%m-%d}", "entry": round(t.entry, 2),
                     "exit": round(t.exit, 2), "profit": round(t.profit), "ret_pct": round(t.ret * 100, 1), "days": int(t.days)}
                    for t in r.trades.iloc[::-1].itertuples()],
            fills_today=[t["symbol"] for t in r.trades.to_dict("records") if t["exit_date"] == asof]
            + [h["symbol"] for h in r.holdings if h["entry_date"] == asof])
    if publish:
        if due:
            with ledger._db() as c:
                _table(c)
                c.execute("INSERT OR IGNORE INTO swing_rebalances VALUES(?,?,?,?,?)",
                          (state["asof"], state["generated_at"], capital, state["exposure"], json.dumps(state["orders"])))
        tmp = LATEST.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
        tmp.replace(LATEST)
    return state


def load_latest() -> dict | None:
    return json.loads(LATEST.read_text(encoding="utf-8")) if LATEST.exists() else None


def tested() -> dict | None:
    return json.loads(mo.META.read_text(encoding="utf-8")) if mo.META.exists() else None


def format_brief(s: dict, html_mode: bool = True) -> str:
    b = (lambda x: f"<b>{html.escape(str(x))}</b>") if html_mode else str
    e = (lambda x: html.escape(str(x))) if html_mode else str
    m = tested()
    L = [b("📈 Swing portfolio") + f" (paper), prices as of {e(s['asof'])}"]
    failed = mo.failed_checks(m)
    if failed:
        L.append(b("Tracking only: don't place these orders.") + " " + e("The rule failed its test: " + "; ".join(failed) + "."))
    mood = {1.0: "healthy: full size", 0.5: "weak: half size", 0.0: "downtrend: staying in cash"}.get(s["exposure"], "")
    L.append(f"Market {mood} · {s['breadth_pct']}% of liquid shares above their 50-day average")
    if s.get("started"):
        L.append(f"Value ₹{s['value']:,.0f} ({s['return_pct']:+.1f}% since {e(s['started'])}, Nifty {s['nifty_pct']:+.1f}%) · cash ₹{s['cash']:,.0f}")
    if s["paused"]:
        L += ["", f"⏸ Rebalancing paused: {e(s['paused'])}. Send /resume to restart."]
    sells, buys = ([o for o in s["orders"] if o["side"] == sd] for sd in ("SELL", "BUY"))
    if sells:
        L += ["", b("Sell at the next open")] + [f"🔻 {b(o['symbol'])} · {o['qty']} sh · last ₹{o['close']:,.2f}" for o in sells]
    if buys:
        L += ["", b("Buy at the next open")]
        L += [f"🔹 {b(o['symbol'])} · {o['qty']} sh near ₹{o['close']:,.2f} (₹{o['qty'] * o['close']:,.0f}) · "
              f"6-month gain {o['gain_6m_pct']:+d}%, {o['below_high_pct']:.0f}% below its high" for o in buys]
    if s["rebalanced"] and not s["orders"]:
        L += ["", "No changes this week."]
    if s["holdings"]:
        L += ["", b(f"Holding {len(s['holdings'])}")]
        L.append(", ".join(f"{e(h['symbol'])} {h['ret_pct']:+.0f}%" for h in s["holdings"]))
    if m:
        t = m["stats"]["test"]["strategy"]
        tail = (f"Tested {m['test_from'][:4]} onwards on all NSE shares incl. delisted: {t['cagr_pct']:+}% a year, worst fall {t['max_drawdown_pct']}%, "
                f"{t['win_rate_pct']:.0f}% of trades won. Paper trading. Not investment advice.")
        L += ["", f"<i>{e(tail)}</i>" if html_mode else tail]
    return "\n".join(L)
