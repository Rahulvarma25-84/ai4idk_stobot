"""
Live swing scanner backed by the walk-forward-validated model.

    python -m swing.scanner                     # today's picks
    python -m swing.scanner --capital 500000 --risk-pct 1 --alert

Every pick carries the model's probability of hitting the target before the
stop, the historical hit rate actually observed for picks with that
probability (out-of-sample), and the main reasons behind the score.
"""

from __future__ import annotations

import argparse
import html as _html
import json
import logging
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

import lightgbm as lgb
import numpy as np
import pandas as pd

from swing.backtest import (MIN_PRICE, MIN_TURNOVER, MODEL_DIR, SECTOR_CAP, apply_calibrators,
                            expected_R)
from swing.data import CACHE_DIR, get_prices, load_universe
from swing.features import MODEL_FEATURES, build_features

logger = logging.getLogger("swing.scanner")
LATEST_PATH = CACHE_DIR / "latest_picks.json"

# Plain-language reading of each feature for "why this pick" explanations.
FEATURE_TEXT = {
    "ret_5": "1-week momentum", "ret_10": "2-week momentum", "ret_20": "1-month momentum",
    "ret_60": "3-month trend", "ret_120": "6-month trend", "ret_1": "yesterday's move",
    "rsi14": "RSI(14)", "rsi5": "short-term RSI", "dist_ma20": "position vs 20-day average",
    "dist_ma50": "position vs 50-day average", "dist_ma200": "position vs 200-day average",
    "ma20_slope": "20-day trend slope", "ma50_slope": "50-day trend slope",
    "atr_pct": "volatility (ATR %)", "atr_ratio": "volatility contraction",
    "bb_width": "Bollinger band width", "bb_width_rank": "band squeeze vs last 6 months",
    "vol_ratio": "today's volume vs average", "vol_ratio_5": "5-day volume vs average",
    "cmf20": "money flow (CMF)", "mfr5": "closes near day highs", "clv": "close location today",
    "obv_slope": "on-balance volume trend", "dist_hi20": "distance from 1-month high",
    "dist_lo20": "distance from 1-month low", "dist_hi252": "distance from 52-week high",
    "dist_lo252": "distance from 52-week low", "gap": "opening gap", "body": "candle body",
    "upper_wick": "selling wick", "lower_wick": "buying wick", "nr7": "narrowest range in 7 days",
    "up_days_10": "up-days in last 2 weeks", "rs_20": "1-month strength vs Nifty",
    "rs_60": "3-month strength vs Nifty", "log_turnover": "liquidity",
    "cs_rank_ret20": "momentum rank in universe", "cs_rank_rs60": "relative-strength rank",
    "cs_rank_volratio": "volume-surge rank", "sector_rel_20": "strength vs its sector",
    "sector_ret_20": "sector momentum", "nifty_dist_ma50": "Nifty vs 50-day average",
    "nifty_ret_20": "Nifty 1-month trend", "nifty_atr_pct": "market volatility",
    "nifty_rsi14": "Nifty RSI", "breadth_ma50": "market breadth",
    "breadth_chg_5": "breadth change this week", "tier_code": "market-cap tier",
    "legacy_score": "BuzzFlow v2 entry score",
}


@dataclass
class Pick:
    symbol: str
    company: str
    tier: str
    sector: str
    close: float
    stop_loss: float
    target: float
    stop_pct: float
    target_pct: float
    p_target: float
    p_stop: float
    expected_R: float
    qty: int
    capital_needed: float
    risk_amount: float
    reasons_for: List[str] = field(default_factory=list)
    reasons_against: List[str] = field(default_factory=list)


def load_model():
    booster = lgb.Booster(model_file=str(MODEL_DIR / "swing_lgbm.txt"))
    meta = json.loads((MODEL_DIR / "swing_meta.json").read_text())
    return booster, meta


def scan(capital: float = 100000, risk_pct: float = 1.0, top_k: Optional[int] = None,
         refresh: bool = True, prices: Optional[pd.DataFrame] = None) -> tuple[str, List[Pick]]:
    """Picks for the session after the latest bar. Pass `prices` to reuse an already-loaded frame."""
    booster, meta = load_model()
    top_k = top_k or meta["top_k"]
    if prices is None:
        prices = get_prices(max_age_hours=0 if refresh else 1e9)
    # Only the last ~400 sessions are needed for the longest lookbacks.
    recent_cut = prices["date"].drop_duplicates().nlargest(400).min()
    prices = prices[prices["date"] >= recent_cut]
    uni = load_universe()
    feats = build_features(prices, uni)
    asof = feats["date"].max()
    today = feats[(feats["date"] == asof) & (feats["turnover_20"] >= MIN_TURNOVER)
                  & (feats["close"] >= MIN_PRICE) & feats["ret_60"].notna()].copy()

    X = today[MODEL_FEATURES]
    # Raw model probabilities are overconfident; show and rank on calibrated ones.
    proba = apply_calibrators(booster.predict(X), meta["calibrators"])
    today["p_stop"], today["p_target"] = proba[:, 0], proba[:, 2]
    class_R = {t: {int(k): v for k, v in d.items()} for t, d in meta["class_R"].items()}
    today["ev_R"] = expected_R(proba, today["tier"], class_R)

    ranked = today[today["ev_R"] > 0].sort_values("ev_R", ascending=False)
    nf = len(MODEL_FEATURES)
    names = uni.set_index("ticker")["company"].to_dict()

    # Walk down the ranking: max SECTOR_CAP per sector, and skip stocks whose
    # single share would exceed 25% of capital (you couldn't take the trade).
    picks, per_sector = [], {}
    for _, r in ranked.iterrows():
        if len(picks) >= top_k:
            break
        if per_sector.get(r["category"], 0) >= SECTOR_CAP:
            continue
        risk_per_share = r["close"] - r["atr_sl"]
        qty = int((capital * risk_pct / 100) // risk_per_share) if risk_per_share > 0 else 0
        qty = min(qty, int(capital * 0.25 // r["close"]))   # never >25% of capital in one stock
        if qty < 1:
            continue
        per_sector[r["category"]] = per_sector.get(r["category"], 0) + 1
        c = booster.predict(r[MODEL_FEATURES].to_frame().T.astype(float),
                            pred_contrib=True)[0, 2 * (nf + 1): 3 * (nf + 1) - 1]
        order = np.argsort(c)
        pro = [FEATURE_TEXT.get(MODEL_FEATURES[i], MODEL_FEATURES[i]) for i in order[::-1][:3] if c[i] > 0]
        con = [FEATURE_TEXT.get(MODEL_FEATURES[i], MODEL_FEATURES[i]) for i in order[:2] if c[i] < 0]
        picks.append(Pick(
            symbol=r["ticker"], company=names.get(r["ticker"], ""), tier=r["tier"],
            sector=r["category"], close=round(float(r["close"]), 2),
            stop_loss=round(float(r["atr_sl"]), 2), target=round(float(r["atr_tp"]), 2),
            stop_pct=round(float(r["atr_sl"] / r["close"] - 1) * 100, 1),
            target_pct=round(float(r["atr_tp"] / r["close"] - 1) * 100, 1),
            p_target=round(float(r["p_target"]) * 100, 1), p_stop=round(float(r["p_stop"]) * 100, 1),
            expected_R=round(float(r["ev_R"]), 2),
            qty=qty, capital_needed=round(qty * float(r["close"]), 0),
            risk_amount=round(qty * float(risk_per_share), 0), reasons_for=pro, reasons_against=con))
    return f"{asof:%Y-%m-%d}", picks


def save_latest(asof: str, picks: List[Pick], capital: float, risk_pct: float) -> dict:
    """Persist the latest scan so the dashboard and Telegram bot can show it."""
    from datetime import datetime
    payload = {"asof": asof, "generated_at": datetime.now().isoformat(timespec="seconds"),
               "capital": capital, "risk_pct": risk_pct, "picks": [asdict(p) for p in picks]}
    LATEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    LATEST_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def format_report(asof: str, picks: List[Pick], meta: dict, html: bool = False) -> str:
    esc = _html.escape if html else (lambda s: s)
    b = (lambda s: f"<b>{esc(s)}</b>") if html else (lambda s: s)
    oos = next((v for k, v in meta["oos_summary"].items() if k.startswith("New model")), {})
    lines = [b(f"BuzzFlow swing picks for next session (data as of {asof})"),
             f"Model track record {meta['oos_period']} (out-of-sample): "
             f"target hit {oos.get('target_hit_rate')}%, win rate {oos.get('win_rate')}%, "
             f"avg {oos.get('avg_net_return_pct')}% net per trade over {oos.get('trades')} trades.", ""]
    if not picks:
        lines.append("No trade has positive expected value today. Sitting out is a position.")
    for i, p in enumerate(picks, 1):
        lines += [
            b(f"{i}. {p.symbol.replace('.NS', '')}  ({p.company}, {p.tier} cap, {p.sector})"),
            f"   Buy near ₹{p.close:,.2f} | Stop ₹{p.stop_loss:,.2f} ({p.stop_pct}%) | "
            f"Target ₹{p.target:,.2f} (+{p.target_pct}%) | max 15 trading days",
            f"   Chance of target before stop: {p.p_target}% (stop first: {p.p_stop}%); "
            f"expected {p.expected_R:+.2f}R per trade",
            f"   Size: {p.qty} shares ≈ ₹{p.capital_needed:,.0f}, risking ₹{p.risk_amount:,.0f}",
            f"   Why: {', '.join(p.reasons_for) or '—'}" + (f" | Watch: {', '.join(p.reasons_against)}"
                                                           if p.reasons_against else ""),
            ""]
    lines.append("Skip a pick if it opens beyond its stop or target. Not investment advice.")
    if html:
        lines = [ln if ln.startswith("<b>") else esc(ln) for ln in lines]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=100000, help="capital set aside for swing trading")
    ap.add_argument("--risk-pct", type=float, default=1.0, help="%% of capital risked per trade")
    ap.add_argument("--top", type=int, default=None)
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--alert", action="store_true", help="send to Telegram")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    asof, picks = scan(args.capital, args.risk_pct, args.top, refresh=not args.no_refresh)
    save_latest(asof, picks, args.capital, args.risk_pct)
    _, meta = load_model()
    if args.json:
        print(json.dumps({"asof": asof, "picks": [asdict(p) for p in picks]}, indent=2))
    else:
        print(format_report(asof, picks, meta))
    if args.alert:
        from alert_engine import AlertEngine
        AlertEngine().send(format_report(asof, picks, meta, html=True))


if __name__ == "__main__":
    main()
