"""
Trade outcome simulation (triple barrier) used for labels and backtests.

Rules, chosen to be realistic and conservative:
  * Signal at day t close; entry at day t+1 OPEN.
  * If t+1 opens beyond the stop or the target, the trade is not taken.
  * Each following day: an open through the stop/target fills at the open;
    otherwise a low <= stop fills at the stop, a high >= target at the target.
    If both are touched the same day, the STOP is assumed first.
  * If neither is hit within `horizon` days, exit at that day's close.
  * Returns are net of round-trip costs (see ROUND_TRIP_COST).

Outcome codes: -1 not taken / not enough future data, 0 stop, 1 time exit, 2 target.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from swing.features import ROUND_TRIP_COST

HORIZON = 15
MIN_RISK = 0.005  # floor for R-multiple maths; stops closer than 0.5% are not realistic fills


def _sorted_by_ticker_date(df: pd.DataFrame) -> bool:
    """True if rows are grouped contiguously by ticker and dates ascend within each."""
    t = df["ticker"].to_numpy()
    d = df["date"].to_numpy()
    same = t[1:] == t[:-1]
    if not (d[1:][same] > d[:-1][same]).all():
        return False
    return df["ticker"].nunique() == int((~same).sum()) + 1


def _simulate(o, h, l, c, sl, tp, horizon):
    n = len(c)
    pos = np.arange(n)
    entry = np.full(n, np.nan)
    entry[:-1] = o[1:]
    outcome = np.full(n, -1, dtype=np.int8)
    exit_px = np.full(n, np.nan)
    held = np.zeros(n, dtype=np.int16)

    valid = (pos + horizon < n) & np.isfinite(sl) & np.isfinite(tp) & np.isfinite(entry) & (sl < tp)
    active = valid & (entry > sl) & (entry < tp)
    done = ~active

    for k in range(1, horizon + 1):
        idx = np.minimum(pos + k, n - 1)
        oo, hh, ll, cc = o[idx], h[idx], l[idx], c[idx]
        if k >= 2:
            m = ~done & (oo <= sl)
            exit_px[m], outcome[m], held[m] = oo[m], 0, k
            done |= m
            m = ~done & (oo >= tp)
            exit_px[m], outcome[m], held[m] = oo[m], 2, k
            done |= m
        m = ~done & (ll <= sl)
        exit_px[m], outcome[m], held[m] = sl[m], 0, k
        done |= m
        m = ~done & (hh >= tp)
        exit_px[m], outcome[m], held[m] = tp[m], 2, k
        done |= m
        if k == horizon:
            m = ~done
            exit_px[m], outcome[m], held[m] = cc[m], 1, k
            done |= m
    return entry, outcome, exit_px, held


def add_outcomes(df: pd.DataFrame, sl_col: str, tp_col: str, prefix: str,
                 horizon: int = HORIZON) -> pd.DataFrame:
    """Simulate a trade from every row; adds {prefix}_outcome/_ret/_R/_held/_exit_date."""
    if not _sorted_by_ticker_date(df):
        df = df.sort_values(["ticker", "date"]).reset_index(drop=True)
    n = len(df)
    outcome = np.full(n, -1, dtype=np.int8)
    ret = np.full(n, np.nan)
    r_mult = np.full(n, np.nan)
    held = np.zeros(n, dtype=np.int16)
    exit_date = np.full(n, np.datetime64("NaT"), dtype="datetime64[ns]")
    entry_px = np.full(n, np.nan)

    cost = df["tier"].map(ROUND_TRIP_COST).to_numpy()
    O, H, L, C = (df[k].to_numpy(np.float64) for k in ("open", "high", "low", "close"))
    SL, TP = df[sl_col].to_numpy(np.float64), df[tp_col].to_numpy(np.float64)
    D = df["date"].to_numpy()
    for _, idx in df.groupby("ticker", sort=False).indices.items():
        e, oc, xp, hd = _simulate(O[idx], H[idx], L[idx], C[idx], SL[idx], TP[idx], horizon)
        taken = oc >= 0
        dates = D[idx]
        xd = np.full(len(idx), np.datetime64("NaT"), dtype="datetime64[ns]")
        xd[taken] = dates[np.minimum(np.arange(len(idx)) + hd, len(idx) - 1)[taken]]
        r = xp / e - 1 - cost[idx]
        risk = np.maximum((e - SL[idx]) / e, MIN_RISK)
        outcome[idx], held[idx], exit_date[idx], entry_px[idx] = oc, hd, xd, e
        ret[idx] = np.where(taken, r, np.nan)
        r_mult[idx] = np.where(taken, r / np.where(risk > 0, risk, np.nan), np.nan)

    df[f"{prefix}_outcome"] = outcome
    df[f"{prefix}_ret"] = ret.astype(np.float32)
    df[f"{prefix}_R"] = r_mult.astype(np.float32)
    df[f"{prefix}_held"] = held
    df[f"{prefix}_exit_date"] = exit_date
    df[f"{prefix}_entry"] = entry_px
    return df
