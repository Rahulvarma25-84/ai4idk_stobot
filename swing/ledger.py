"""
Paper-trade ledger: every published pick is recorded and followed with the
exact rules used in the backtest (swing/labels.py), so the live record is
directly comparable with the backtested one.

Lifecycle: PENDING (signal published) -> OPEN (entered at next open)
           or SKIPPED (next open was beyond stop/target)
           -> CLOSED with outcome TARGET / STOP / TIME.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional

import pandas as pd

from swing.data import ROOT
from swing.features import ROUND_TRIP_COST
from swing.labels import HORIZON, MIN_RISK


def db_path() -> Path:
    p = Path(os.getenv("BUZZFLOW_DB", "buzzflow.db"))
    return p if p.is_absolute() else ROOT / p


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
    c.execute("""
        CREATE TABLE IF NOT EXISTS v3_paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_date TEXT NOT NULL, symbol TEXT NOT NULL, company TEXT, tier TEXT, sector TEXT,
            signal_close REAL, stop_loss REAL NOT NULL, target REAL NOT NULL,
            p_target REAL, p_stop REAL, expected_R REAL, qty INTEGER, risk_amount REAL,
            status TEXT NOT NULL DEFAULT 'PENDING', outcome TEXT,
            entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
            last_close REAL, net_return REAL, r_multiple REAL, days_held INTEGER,
            model_trained_at TEXT, created_at TEXT, updated_at TEXT,
            UNIQUE(signal_date, symbol))""")
    c.execute("CREATE TABLE IF NOT EXISTS v3_agent_state (key TEXT PRIMARY KEY, value TEXT)")
    return c


@contextmanager
def _db():
    """Commit on success and always close (Windows keeps open SQLite files locked)."""
    c = _conn()
    try:
        with c:
            yield c
    finally:
        c.close()


# ── State (last processed date, pause switch, ...) ─────────────────────────

def get_state(key: str, default: Optional[str] = None) -> Optional[str]:
    with _db() as c:
        row = c.execute("SELECT value FROM v3_agent_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(key: str, value: Optional[str]) -> None:
    with _db() as c:
        if value is None:
            c.execute("DELETE FROM v3_agent_state WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO v3_agent_state(key, value) VALUES(?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# ── Trade evaluation (mirrors swing.labels._simulate) ──────────────────────

def evaluate_trade(bars: pd.DataFrame, stop: float, target: float, tier: str,
                   horizon: int = HORIZON) -> dict:
    """bars: daily OHLC strictly after the signal date, oldest first."""
    if bars.empty:
        return {"status": "PENDING"}
    o, h, l, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    dates = [d.strftime("%Y-%m-%d") for d in pd.to_datetime(bars["date"])]
    entry = o[0]
    res = {"entry_date": dates[0], "entry_price": float(entry)}
    if not (stop < entry < target):
        return res | {"status": "SKIPPED", "outcome": "GAP_SKIP"}

    exit_px = outcome = None
    k = 0
    for k in range(1, min(horizon, len(bars)) + 1):
        i = k - 1
        if k >= 2 and o[i] <= stop:
            exit_px, outcome = o[i], "STOP"
        elif k >= 2 and o[i] >= target:
            exit_px, outcome = o[i], "TARGET"
        elif l[i] <= stop:
            exit_px, outcome = stop, "STOP"
        elif h[i] >= target:
            exit_px, outcome = target, "TARGET"
        elif k == horizon:
            exit_px, outcome = c[i], "TIME"
        if outcome:
            break

    risk = max((entry - stop) / entry, MIN_RISK)
    if outcome is None:
        unreal = c[k - 1] / entry - 1
        return res | {"status": "OPEN", "last_close": float(c[k - 1]), "days_held": k,
                      "net_return": float(unreal), "r_multiple": float(unreal / risk)}
    net = exit_px / entry - 1 - ROUND_TRIP_COST.get(tier, 0.005)
    return res | {"status": "CLOSED", "outcome": outcome, "exit_date": dates[k - 1],
                  "exit_price": float(exit_px), "last_close": float(c[k - 1]), "days_held": k,
                  "net_return": float(net), "r_multiple": float(net / risk)}


# ── Ledger operations ──────────────────────────────────────────────────────

def add_picks(signal_date: str, picks: Iterable, model_trained_at: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    with _db() as c:
        for p in picks:
            cur = c.execute("""
                INSERT OR IGNORE INTO v3_paper_trades
                (signal_date, symbol, company, tier, sector, signal_close, stop_loss, target,
                 p_target, p_stop, expected_R, qty, risk_amount, model_trained_at, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (signal_date, p.symbol, p.company, p.tier, p.sector, p.close, p.stop_loss, p.target,
                 p.p_target, p.p_stop, p.expected_R, p.qty, p.risk_amount, model_trained_at, now, now))
            n += cur.rowcount
    return n


def update(prices: pd.DataFrame) -> List[dict]:
    """Re-evaluate every PENDING/OPEN trade; return the trades whose status changed."""
    events = []
    now = datetime.now().isoformat(timespec="seconds")
    with _db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM v3_paper_trades WHERE status IN ('PENDING','OPEN')")]
        for r in rows:
            bars = prices[(prices["ticker"] == r["symbol"])
                          & (prices["date"] > pd.Timestamp(r["signal_date"]))].sort_values("date")
            ev = evaluate_trade(bars.head(HORIZON), r["stop_loss"], r["target"], r["tier"])
            if ev["status"] == "PENDING":
                continue
            cols = ["status", "outcome", "entry_date", "entry_price", "exit_date", "exit_price",
                    "last_close", "net_return", "r_multiple", "days_held"]
            c.execute(f"UPDATE v3_paper_trades SET {', '.join(f'{k}=?' for k in cols)}, updated_at=? "
                      f"WHERE id=?", [ev.get(k) for k in cols] + [now, r["id"]])
            if ev["status"] != r["status"]:
                events.append(r | ev | {"previous_status": r["status"]})
    return events


def trades(status: Optional[Iterable[str]] = None, limit: int = 500) -> List[dict]:
    with _db() as c:
        if status:
            st = list(status)
            q = f"SELECT * FROM v3_paper_trades WHERE status IN ({','.join('?' * len(st))}) " \
                f"ORDER BY signal_date DESC, id DESC LIMIT ?"
            return [dict(r) for r in c.execute(q, st + [limit])]
        return [dict(r) for r in c.execute(
            "SELECT * FROM v3_paper_trades ORDER BY signal_date DESC, id DESC LIMIT ?", (limit,))]


def record() -> dict:
    closed = sorted(trades(["CLOSED"], limit=100000), key=lambda t: t["exit_date"] or "")
    out = {"closed": len(closed), "open": len(trades(["OPEN"])), "pending": len(trades(["PENDING"])),
           "skipped": len(trades(["SKIPPED"]))}
    if not closed:
        return out
    r = pd.Series([t["net_return"] for t in closed])
    R = pd.Series([t["r_multiple"] for t in closed])
    gains, losses = r[r > 0].sum(), -r[r <= 0].sum()
    last20 = R.tail(20)
    return out | {
        "target_hit_rate": round(sum(t["outcome"] == "TARGET" for t in closed) / len(closed) * 100, 1),
        "win_rate": round(float((r > 0).mean()) * 100, 1),
        "avg_net_return_pct": round(float(r.mean()) * 100, 2),
        "avg_R": round(float(R.mean()), 3),
        "profit_factor": round(float(gains / losses), 2) if losses > 0 else None,
        "last20_avg_R": round(float(last20.mean()), 3) if len(last20) >= 20 else None,
        "total_R": round(float(R.sum()), 2),
    }
