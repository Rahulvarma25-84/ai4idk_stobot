"""
Feature engineering shared by the backtest and the live scanner.

Two things are computed for every (date, ticker), using only data
available at that day's close:

1. A faithful vectorised replica of the legacy entry score in
   scoring_engine.py / scanner_v2.py / delivery_engine.py, so the current
   system can be measured on history. News sentiment cannot be
   reconstructed historically and is held at neutral (50), as are the
   hard-coded 'fundamentals' and 'pattern' inputs the live code also fixes.

2. A broader feature set for the model (trend, momentum, volatility
   compression, volume/accumulation, relative strength vs Nifty and sector,
   market regime and breadth).
"""

from __future__ import annotations

import logging
from typing import Dict, List

import numpy as np
import pandas as pd

from swing.data import NIFTY

logger = logging.getLogger(__name__)

# Cap-tier risk parameters: identical to ScoringEngine.cap_tier_params.
TIER_PARAMS: Dict[str, dict] = {
    "large": dict(atr_sl_mult=1.5, atr_target_mult=2.5, min_rr=1.2, max_sl_pct=0.92,
                  min_target_pct=1.05, delivery_min=40, sentiment_weight=0.10,
                  vol_min=1.2, rsi_max=75, ma50_floor=0.98, quick_vol_floor=1.2),
    "mid":   dict(atr_sl_mult=1.7, atr_target_mult=3.0, min_rr=1.3, max_sl_pct=0.91,
                  min_target_pct=1.06, delivery_min=45, sentiment_weight=0.10,
                  vol_min=1.3, rsi_max=73, ma50_floor=0.98, quick_vol_floor=1.3),
    "small": dict(atr_sl_mult=2.0, atr_target_mult=3.5, min_rr=1.5, max_sl_pct=0.90,
                  min_target_pct=1.07, delivery_min=50, sentiment_weight=0.12,
                  vol_min=1.5, rsi_max=70, ma50_floor=0.97, quick_vol_floor=1.5),
    "micro": dict(atr_sl_mult=2.5, atr_target_mult=4.0, min_rr=1.8, max_sl_pct=0.88,
                  min_target_pct=1.08, delivery_min=55, sentiment_weight=0.15,
                  vol_min=1.5, rsi_max=70, ma50_floor=0.97, quick_vol_floor=1.5),
}

# Round-trip cost for a delivery swing trade: STT 0.1%x2, stamp duty,
# exchange + SEBI fees, GST, DP charge, plus slippage (higher in small caps).
ROUND_TRIP_COST = {"large": 0.0030, "mid": 0.0035, "small": 0.0050, "micro": 0.0060}

MODEL_FEATURES: List[str] = [
    "ret_1", "ret_5", "ret_10", "ret_20", "ret_60", "ret_120",
    "rsi14", "rsi5", "dist_ma20", "dist_ma50", "dist_ma200",
    "ma20_slope", "ma50_slope", "atr_pct", "atr_ratio", "bb_width", "bb_width_rank",
    "vol_ratio", "vol_ratio_5", "cmf20", "mfr5", "clv", "obv_slope",
    "dist_hi20", "dist_lo20", "dist_hi252", "dist_lo252", "gap", "body", "upper_wick",
    "lower_wick", "nr7", "up_days_10", "rs_20", "rs_60", "log_turnover",
    "cs_rank_ret20", "cs_rank_rs60", "cs_rank_volratio", "sector_rel_20", "sector_ret_20",
    "nifty_dist_ma50", "nifty_ret_20", "nifty_atr_pct", "nifty_rsi14",
    "breadth_ma50", "breadth_chg_5", "tier_code", "legacy_score",
]
TIER_CODE = {"large": 0, "mid": 1, "small": 2, "micro": 3}


def _rsi_simple(close: pd.Series, n: int = 14, minp: int = 5) -> pd.Series:
    """RSI exactly as the legacy scanner computes it (simple rolling means)."""
    d = close.diff()
    gain = d.clip(lower=0).rolling(n, min_periods=minp).mean()
    loss = (-d.clip(upper=0)).rolling(n, min_periods=minp).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    return rsi.where(~((loss == 0) & (gain > 0)), 100.0)


def _rsi_wilder(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    return rsi.where(~((loss == 0) & (gain > 0)), 100.0)


def _per_ticker(g: pd.DataFrame, tier: str) -> pd.DataFrame:
    o, h, l, c, v = (g[k].astype(float) for k in ("open", "high", "low", "close", "volume"))
    f = pd.DataFrame(index=g.index)
    f["date"], f["ticker"] = g["date"], g["ticker"]
    f["open"], f["high"], f["low"], f["close"], f["volume"] = o, h, l, c, v

    # ── Legacy replica ──────────────────────────────────────────────────
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr7 = tr.rolling(7, min_periods=3).mean()
    atr14 = tr.rolling(14, min_periods=5).mean()
    atr20 = tr.rolling(20, min_periods=5).mean()
    vol20 = v.rolling(20, min_periods=5).mean()
    ma20 = c.rolling(20, min_periods=5).mean()
    ma50 = c.rolling(50, min_periods=20).mean()
    support = l.rolling(20, min_periods=5).min()
    resist = h.rolling(20, min_periods=5).max()
    rsi_l = _rsi_simple(c)
    vol_ratio = v / vol20.clip(lower=1)
    atr_ratio = atr7 / atr20.clip(lower=1e-3)
    ret4 = (c / c.shift(4) - 1) * 100  # live code: close[-1] vs close[-5]
    gap = (o / c.shift(1) - 1) * 100

    rng = (h - l).replace(0, np.nan)
    clv01 = (c - l) / rng
    mfr5 = clv01.rolling(5, min_periods=1).mean()
    mfv = (((c - l) - (h - c)) / rng * v).fillna(0)
    cmf20 = mfv.rolling(20, min_periods=1).sum() / v.rolling(20, min_periods=1).sum().replace(0, np.nan)
    vol_recent = v.rolling(3).mean()
    vol_prior = v.shift(3).rolling(5).mean()
    vol_trend = (ret4 / 100) * ((vol_recent - vol_prior) / vol_prior.clip(lower=1)) * 100
    delivery = (0.35 * ((mfr5 - 0.3) / 0.4 * 100).clip(0, 100)
                + 0.45 * ((cmf20 + 0.2) / 0.4 * 100).clip(0, 100)
                + 0.20 * (50 + vol_trend * 5).clip(0, 100))

    p = TIER_PARAMS[tier]
    f["tier"] = tier
    f["atr14"], f["support20"], f["resist20"] = atr14, support, resist
    f["ma20"], f["ma50"], f["rsi_legacy"] = ma20, ma50, rsi_l
    f["vol_ratio"], f["atr_ratio"], f["ret4"], f["gap_pct"] = vol_ratio, atr_ratio, ret4, gap
    f["delivery_score"] = delivery
    f["compression"] = (100 - atr_ratio * 50).clip(lower=0)
    pvr = (c - support) / (resist - support).clip(lower=1e-3)
    f["position_score"] = ((1 - pvr) * 100).clip(0, 100)
    f["sentiment_neutral"] = min(100.0, 50 * (1 + max(0.0, p["sentiment_weight"] - 0.10))) \
        if tier in ("small", "micro") else 50.0

    # Legacy stop / target (scanner_v2._analyze_stock)
    sl = np.maximum(support, c - p["atr_sl_mult"] * atr14)
    sl = np.maximum(sl, c * p["max_sl_pct"])
    atr_tgt = c + p["atr_target_mult"] * atr14
    tgt = np.where(resist > c * 1.03, np.minimum(resist * 0.98, atr_tgt), atr_tgt)
    tgt = np.maximum(tgt, c * p["min_target_pct"])
    f["legacy_sl"], f["legacy_tp"] = sl, tgt
    f["legacy_rr"] = (tgt - c) / (c - sl).clip(lower=0.01)

    # Phase-1 quick filter score
    f["quick_score"] = (0.4 * (100 - (rsi_l - 55).abs() * 3).clip(lower=0)
                        + 0.3 * (vol_ratio * 50).clip(upper=100)
                        + 0.3 * np.where(c > ma20, 80, 30))

    # New-model stop / target: pure ATR multiples of the signal-day close
    f["atr_sl"] = c - p["atr_sl_mult"] * atr14
    f["atr_tp"] = c + p["atr_target_mult"] * atr14

    # ── Model features ─────────────────────────────────────────────────
    for n in (1, 5, 10, 20, 60, 120):
        f[f"ret_{n}"] = c / c.shift(n) - 1
    f["rsi14"], f["rsi5"] = _rsi_wilder(c, 14), _rsi_wilder(c, 5)
    ma200 = c.rolling(200, min_periods=150).mean()
    f["dist_ma20"], f["dist_ma50"], f["dist_ma200"] = c / ma20 - 1, c / ma50 - 1, c / ma200 - 1
    f["ma20_slope"], f["ma50_slope"] = ma20 / ma20.shift(5) - 1, ma50 / ma50.shift(10) - 1
    f["atr_pct"] = atr14 / c
    std20 = c.rolling(20, min_periods=15).std()
    f["bb_width"] = 2 * std20 / ma20
    f["bb_width_rank"] = f["bb_width"].rolling(120, min_periods=60).rank(pct=True)
    f["vol_ratio_5"] = v.rolling(5).mean() / vol20.clip(lower=1)
    f["cmf20"], f["mfr5"], f["clv"] = cmf20, mfr5, clv01
    obv = (np.sign(c.diff()).fillna(0) * v).cumsum()
    f["obv_slope"] = (obv - obv.shift(10)) / (vol20 * 10).clip(lower=1)
    hi20, lo20 = h.rolling(20, min_periods=15).max(), l.rolling(20, min_periods=15).min()
    hi252, lo252 = h.rolling(252, min_periods=120).max(), l.rolling(252, min_periods=120).min()
    f["dist_hi20"], f["dist_lo20"] = c / hi20 - 1, c / lo20 - 1
    f["dist_hi252"], f["dist_lo252"] = c / hi252 - 1, c / lo252 - 1
    f["gap"] = gap / 100
    f["body"] = (c - o) / o
    f["upper_wick"] = (h - np.maximum(o, c)) / rng
    f["lower_wick"] = (np.minimum(o, c) - l) / rng
    f["nr7"] = ((h - l) <= (h - l).rolling(7).min()).astype(float)
    f["up_days_10"] = (c.diff() > 0).astype(float).rolling(10).mean()
    turnover = (c * v).rolling(20, min_periods=10).median()
    f["turnover_20"] = turnover
    f["log_turnover"] = np.log10(turnover.clip(lower=1))
    f["tier_code"] = TIER_CODE[tier]
    f64 = f.select_dtypes("float64").columns
    f[f64] = f[f64].astype("float32")
    return f


def _nifty_frame(prices: pd.DataFrame) -> pd.DataFrame:
    n = prices[prices["ticker"] == NIFTY].sort_values("date").set_index("date")
    c, h, l = n["close"], n["high"], n["low"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    out = pd.DataFrame(index=n.index)
    out["nifty_close"] = c
    out["nifty_bullish"] = c > c.rolling(20).mean()          # MarketRegime.get()
    out["nifty_ret4"] = (c / c.shift(4) - 1) * 100            # scanner _get_nifty_return
    out["nifty_dist_ma50"] = c / c.rolling(50).mean() - 1
    out["nifty_ret_20"] = c / c.shift(20) - 1
    out["nifty_ret_60"] = c / c.shift(60) - 1
    out["nifty_atr_pct"] = tr.rolling(14).mean() / c
    out["nifty_rsi14"] = _rsi_wilder(c, 14)
    return out


def build_features(prices: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
    prices = prices[prices["volume"].fillna(0) > 0] if NIFTY not in prices["ticker"].values else \
        prices[(prices["volume"].fillna(0) > 0) | (prices["ticker"] == NIFTY)]
    meta = universe.set_index("ticker")[["cap_tier", "category"]]
    frames = []
    for t, g in prices[prices["ticker"] != NIFTY].groupby("ticker", sort=False):
        if t not in meta.index or len(g) < 80:
            continue
        tier = meta.at[t, "cap_tier"]
        if tier not in TIER_PARAMS:
            continue
        f = _per_ticker(g.sort_values("date").reset_index(drop=True), tier)
        f["category"] = meta.at[t, "category"]
        frames.append(f)
    df = pd.concat(frames, ignore_index=True)

    nifty = _nifty_frame(prices)
    all_dates = pd.Index(sorted(df["date"].unique()))
    nifty = nifty.reindex(all_dates.union(nifty.index)).ffill().reindex(all_dates)
    for col in nifty.columns:
        mapped = df["date"].map(nifty[col])
        df[col] = mapped.eq(True) if col == "nifty_bullish" else mapped.astype("float32")

    # Legacy entry score (neutral sentiment / fundamentals / pattern)
    rs = (50 + (df["ret4"] - df["nifty_ret4"]) * 5).clip(0, 100)
    raw = (0.30 * df["delivery_score"] + 0.20 * df["compression"] + 0.15 * rs
           + 0.10 * df["position_score"] + 0.10 * df["sentiment_neutral"] + 0.10 * 50 + 0.05 * 50)
    penalty = np.where(df["gap_pct"].abs() > 5, 20, 0) + np.where(df["rsi_legacy"] > 80, 20, 0)
    df["legacy_score"] = (raw - penalty).clip(0, 100)

    # Relative strength vs Nifty
    df["rs_20"] = df["ret_20"] - df["nifty_ret_20"]
    df["rs_60"] = df["ret_60"] - df["nifty_ret_60"]

    # Cross-sectional features (per date)
    gd = df.groupby("date")
    df["cs_rank_ret20"] = gd["ret_20"].rank(pct=True)
    df["cs_rank_rs60"] = gd["rs_60"].rank(pct=True)
    df["cs_rank_volratio"] = gd["vol_ratio"].rank(pct=True)
    above = (df["dist_ma50"] > 0).astype(float).where(df["dist_ma50"].notna())
    breadth = above.groupby(df["date"]).mean()
    breadth_chg = breadth - breadth.shift(5)
    df["breadth_ma50"] = df["date"].map(breadth)
    df["breadth_chg_5"] = df["date"].map(breadth_chg)
    sector_ret = df.groupby(["date", "category"])["ret_20"].transform("median")
    df["sector_ret_20"] = sector_ret
    df["sector_rel_20"] = df["ret_20"] - sector_ret

    num = df.select_dtypes("number").columns
    for col in num:
        if df[col].dtype == "float64":
            df[col] = df[col].astype("float32")
        if df[col].dtype.kind == "f" and not np.isfinite(df[col].fillna(0).to_numpy()).all():
            df[col] = df[col].where(np.isfinite(df[col]))
    logger.info(f"features: {len(df):,} rows, {df['ticker'].nunique()} tickers")
    return df
