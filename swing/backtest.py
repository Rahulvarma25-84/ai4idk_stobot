"""
Walk-forward backtest: legacy entry score vs. a trained model.

    python -m swing.backtest            # use cached dataset if present
    python -m swing.backtest --rebuild  # recompute features + outcomes

Writes reports/swing_backtest.md and models/swing_lgbm.txt + swing_meta.json.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression

from swing.data import CACHE_DIR, ROOT, get_prices, load_universe
from swing.features import MODEL_FEATURES, TIER_PARAMS, build_features
from swing.labels import HORIZON, add_outcomes

logger = logging.getLogger("swing.backtest")

DATASET_PATH = CACHE_DIR / "dataset.parquet"
MODEL_DIR = ROOT / "models"
REPORT_DIR = ROOT / "reports"
TEST_START_YEAR = 2020
MIN_TURNOVER = 2e7   # ₹2 crore median daily traded value
MIN_PRICE = 20.0
TOP_K = 5            # picks per day, fixed in advance (not tuned on test data)
SECTOR_CAP = 2       # max picks per sector per day (diversification; tested: no loss of edge)
TRAIN_EVERY_N_DAYS = 3
LGB_PARAMS = dict(objective="multiclass", num_class=3, n_estimators=400, learning_rate=0.03,
                  num_leaves=63, min_child_samples=500, subsample=0.7, subsample_freq=1,
                  colsample_bytree=0.7, reg_lambda=5.0, verbose=-1, n_jobs=-1)


# ── Dataset ────────────────────────────────────────────────────────────────

def build_dataset(rebuild: bool = False) -> pd.DataFrame:
    if DATASET_PATH.exists() and not rebuild:
        return pd.read_parquet(DATASET_PATH)
    t0 = time.time()
    prices = get_prices()
    df = build_features(prices, load_universe())
    df = add_outcomes(df, "legacy_sl", "legacy_tp", "leg")
    df = add_outcomes(df, "atr_sl", "atr_tp", "atr")
    f64 = df.select_dtypes("float64").columns
    df[f64] = df[f64].astype("float32")
    df.to_parquet(DATASET_PATH, index=False)
    logger.info(f"dataset built in {time.time() - t0:.0f}s: {len(df):,} rows")
    return df


def liquid(df: pd.DataFrame) -> pd.Series:
    return (df["turnover_20"] >= MIN_TURNOVER) & (df["close"] >= MIN_PRICE) & df["ret_60"].notna()


# ── Legacy system replica ──────────────────────────────────────────────────

def legacy_signals(df: pd.DataFrame, min_score: float = 65) -> pd.DataFrame:
    """Rows the current scanner (index='all') would have emitted, ranked by score."""
    d = df[df["tier"].isin(["large", "mid", "small"])].copy()
    par = {k: d["tier"].map({t: p[k] for t, p in TIER_PARAMS.items()}) for k in
           ("rsi_max", "quick_vol_floor", "vol_min", "ma50_floor", "delivery_min", "min_rr")}
    quick = ((d["close"] >= d["ma50"] * 0.97) & (d["rsi_legacy"] >= 30)
             & (d["rsi_legacy"] <= par["rsi_max"]) & (d["vol_ratio"] >= par["quick_vol_floor"] * 0.5))
    d = d[quick]
    par = {k: v.loc[d.index] for k, v in par.items()}
    d["qrank"] = d.groupby(["date", "tier"])["quick_score"].rank(ascending=False, method="first")
    keep = d["qrank"] <= 50
    small = d["tier"].isin(["small", "micro"])
    keep &= ~small | (d["delivery_score"] >= par["delivery_min"])
    keep &= d["nifty_bullish"].astype(bool)
    keep &= d["vol_ratio"] >= par["vol_min"]
    keep &= d["close"] >= d["ma50"] * par["ma50_floor"]
    keep &= d["rsi_legacy"] <= par["rsi_max"]
    keep &= ~small | (d["atr_ratio"] <= 1.8)
    keep &= d["legacy_rr"] >= par["min_rr"]
    keep &= d["legacy_score"] >= min_score
    d = d[keep].copy()
    d["rank"] = d.groupby(["date", "tier"])["legacy_score"].rank(ascending=False, method="first")
    cap = d["tier"].map({"large": 10, "mid": 8, "small": 5})
    return d[d["rank"] <= cap]


# ── Trade bookkeeping & metrics ────────────────────────────────────────────

def dedupe(sel: pd.DataFrame, prefix: str, score_col: str, top_k: int | None = None) -> pd.DataFrame:
    """No re-entry in a symbol while a previous trade in it is still open."""
    sel = sel[sel[f"{prefix}_outcome"] >= 0].sort_values(["date", score_col], ascending=[True, False])
    open_until: dict = {}
    keep, per_day = [], {}
    for i, t, dt, xd in zip(sel.index, sel["ticker"], sel["date"], sel[f"{prefix}_exit_date"]):
        if t in open_until and dt <= open_until[t]:
            continue
        if top_k is not None and per_day.get(dt, 0) >= top_k:
            continue
        keep.append(i)
        open_until[t] = xd
        per_day[dt] = per_day.get(dt, 0) + 1
    return sel.loc[keep]


def sector_cap(sel: pd.DataFrame, score_col: str, cap: int = SECTOR_CAP) -> pd.DataFrame:
    """Keep at most `cap` rows per (date, sector), best score first."""
    sel = sel.sort_values(["date", score_col], ascending=[True, False])
    return sel[sel.groupby(["date", "category"]).cumcount() < cap]


def summarize(tr: pd.DataFrame, prefix: str) -> dict:
    if tr.empty:
        return {"trades": 0}
    oc, r, R = tr[f"{prefix}_outcome"], tr[f"{prefix}_ret"], tr[f"{prefix}_R"]
    months = max(1.0, (tr["date"].max() - tr["date"].min()).days / 30.44)
    gains, losses = r[r > 0].sum(), -r[r <= 0].sum()
    cumR = R.fillna(0).cumsum()
    return {
        "trades": int(len(tr)),
        "trades_per_month": round(len(tr) / months, 1),
        "target_hit_rate": round(float((oc == 2).mean()) * 100, 1),
        "stop_rate": round(float((oc == 0).mean()) * 100, 1),
        "time_exit_rate": round(float((oc == 1).mean()) * 100, 1),
        "win_rate": round(float((r > 0).mean()) * 100, 1),
        "avg_net_return_pct": round(float(r.mean()) * 100, 2),
        "avg_R": round(float(R.mean()), 3),
        "profit_factor": round(float(gains / losses), 2) if losses > 0 else None,
        "avg_days_held": round(float(tr[f"{prefix}_held"].mean()), 1),
        "max_drawdown_R": round(float((cumR.cummax() - cumR).max()), 1),
    }


def by_year(tr: pd.DataFrame, prefix: str, base: pd.DataFrame | None = None) -> pd.DataFrame:
    rows = []
    for y, g in tr.groupby(tr["date"].dt.year):
        s = summarize(g, prefix)
        row = {"year": y, "trades": s["trades"], "target_hit_%": s["target_hit_rate"],
               "win_%": s["win_rate"], "avg_net_%": s["avg_net_return_pct"], "avg_R": s["avg_R"],
               "profit_factor": s["profit_factor"]}
        if base is not None:
            b = base[base["date"].dt.year == y]
            row["baseline_hit_%"] = round(float((b[f"{prefix}_outcome"] == 2).mean()) * 100, 1)
            row["baseline_avg_net_%"] = round(float(b[f"{prefix}_ret"].mean()) * 100, 2)
        rows.append(row)
    return pd.DataFrame(rows)


def decile_table(df: pd.DataFrame, score_col: str, prefix: str) -> pd.DataFrame:
    d = df[[score_col, f"{prefix}_outcome", f"{prefix}_R"]].dropna().astype({f"{prefix}_R": float})
    d = d[d[f"{prefix}_outcome"] >= 0]
    d["decile"] = pd.qcut(d[score_col].rank(method="first"), 10, labels=range(1, 11))
    total_tp = (d[f"{prefix}_outcome"] == 2).sum()
    g = d.groupby("decile", observed=True)
    out = pd.DataFrame({
        "rows": g.size(),
        "target_hit_%": g[f"{prefix}_outcome"].apply(lambda s: (s == 2).mean() * 100).round(1),
        "avg_R": g[f"{prefix}_R"].mean().round(3),
        "share_of_all_winners_%": g[f"{prefix}_outcome"].apply(lambda s: (s == 2).sum() / total_tp * 100).round(1),
    })
    return out.reset_index()


# ── Model ──────────────────────────────────────────────────────────────────

def _class_R(train: pd.DataFrame) -> dict:
    """Mean realised R (net of costs) per outcome class per tier, from training data."""
    out = {}
    for tier, g in train.groupby("tier"):
        out[tier] = {int(k): float(v) for k, v in g.groupby("atr_outcome")["atr_R"].mean().items()}
    return out


def expected_R(proba: np.ndarray, tiers: pd.Series, class_R: dict) -> np.ndarray:
    ev = np.zeros(len(tiers))
    for tier in tiers.unique():
        m = (tiers == tier).to_numpy()
        cr = class_R.get(tier) or class_R["large"]
        ev[m] = proba[m, 0] * cr.get(0, -1) + proba[m, 1] * cr.get(1, 0) + proba[m, 2] * cr.get(2, 1.6)
    return ev


def _train(train: pd.DataFrame) -> lgb.LGBMClassifier:
    days = np.sort(train["date"].unique())
    keep_days = set(days[::TRAIN_EVERY_N_DAYS])
    t = train[train["date"].isin(keep_days)]
    model = lgb.LGBMClassifier(**LGB_PARAMS)
    model.fit(t[MODEL_FEATURES], t["atr_outcome"].astype(int))
    return model


def fit_calibrators(pred: pd.DataFrame) -> dict:
    """Isotonic maps raw model probability -> observed frequency, per outcome class."""
    cal = {}
    for col, cls in (("raw_p_target", 2), ("raw_p_stop", 0)):
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1)
        iso.fit(pred[col].to_numpy(), (pred["atr_outcome"] == cls).to_numpy(float))
        cal[col] = {"x": iso.X_thresholds_.tolist(), "y": iso.y_thresholds_.tolist()}
    return cal


def apply_calibrators(raw: np.ndarray, cal: dict) -> np.ndarray:
    """raw: (n, 3) class probabilities [stop, time, target] -> calibrated, rows sum to 1."""
    pt = np.interp(raw[:, 2], cal["raw_p_target"]["x"], cal["raw_p_target"]["y"])
    ps = np.interp(raw[:, 0], cal["raw_p_stop"]["x"], cal["raw_p_stop"]["y"])
    total = pt + ps
    scale = np.where(total > 0.98, 0.98 / np.maximum(total, 1e-9), 1.0)
    pt, ps = pt * scale, ps * scale
    return np.column_stack([ps, 1 - pt - ps, pt])


def walk_forward(data: pd.DataFrame) -> pd.DataFrame:
    """Expanding-window yearly folds with a purge gap so labels never leak.

    The fold before TEST_START_YEAR is a calibration warm-up and is not reported.
    """
    preds = []
    last_year = int(data["date"].dt.year.max())
    for year in range(TEST_START_YEAR - 1, last_year + 1):
        start = pd.Timestamp(f"{year}-01-01")
        train = data[data["date"] < start - pd.Timedelta(days=int(HORIZON * 1.4) + 10)]
        test = data[data["date"].dt.year == year].copy()
        if test.empty:
            continue
        t0 = time.time()
        model = _train(train)
        raw = model.predict_proba(test[MODEL_FEATURES])
        test["raw_p_stop"], test["raw_p_target"] = raw[:, 0], raw[:, 2]
        if preds:
            proba = apply_calibrators(raw, fit_calibrators(pd.concat(preds)))
        else:
            proba = raw
        test["p_stop"], test["p_time"], test["p_target"] = proba[:, 0], proba[:, 1], proba[:, 2]
        test["ev_R"] = expected_R(proba, test["tier"], _class_R(train))
        preds.append(test)
        logger.info(f"fold {year}: train {len(train):,} rows -> test {len(test):,} rows "
                    f"({time.time() - t0:.0f}s)")
    out = pd.concat(preds)
    return out[out["date"].dt.year >= TEST_START_YEAR]


def calibration_table(pred: pd.DataFrame) -> pd.DataFrame:
    bins = [0, .2, .3, .4, .5, .6, .7, 1.0]
    d = pred[pred["atr_outcome"] >= 0]
    b = pd.cut(d["p_target"], bins)
    g = d.groupby(b, observed=True)
    return pd.DataFrame({
        "rows": g.size(),
        "raw_model_%": (g["raw_p_target"].mean() * 100).round(1),
        "predicted_%": (g["p_target"].mean() * 100).round(1),
        "actual_%": g["atr_outcome"].apply(lambda s: (s == 2).mean() * 100).round(1),
    }).reset_index().rename(columns={"p_target": "bucket"})


# ── Report ─────────────────────────────────────────────────────────────────

def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n/a"
    if isinstance(v, (float, np.floating)):
        return f"{int(v):,}" if float(v).is_integer() and abs(v) >= 100 else f"{float(v):.3g}" \
            if abs(v) < 1 else f"{float(v):,.2f}".rstrip("0").rstrip(".")
    if isinstance(v, (int, np.integer)):
        return f"{int(v):,}"
    return str(v)


def _md(df: pd.DataFrame) -> str:
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in df.astype(object).itertuples(index=False):
        lines.append("| " + " | ".join(_fmt(v) for v in row) + " |")
    return "\n".join(lines)


def _summary_table(rows: dict) -> str:
    keys = ["trades", "trades_per_month", "target_hit_rate", "stop_rate", "win_rate",
            "avg_net_return_pct", "avg_R", "profit_factor", "avg_days_held", "max_drawdown_R"]
    df = pd.DataFrame({name: {k: s.get(k) for k in keys} for name, s in rows.items()})
    df.insert(0, "metric", df.index)
    return _md(df.reset_index(drop=True))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    df = build_dataset(args.rebuild)
    df["date"] = pd.to_datetime(df["date"])
    period = df["date"] >= pd.Timestamp(f"{TEST_START_YEAR}-01-01")
    liq = liquid(df)
    span = f"{df.loc[period, 'date'].min():%Y-%m-%d} to {df.loc[period, 'date'].max():%Y-%m-%d}"

    # Baselines: every liquid stock-day taken blindly
    base_leg_rows = df[period & liq & (df["leg_outcome"] >= 0)].sort_values("date")
    base_atr_rows = df[period & liq & (df["atr_outcome"] >= 0)].sort_values("date")
    base_leg, base_atr = summarize(base_leg_rows, "leg"), summarize(base_atr_rows, "atr")
    for b in (base_leg, base_atr):
        b["trades_per_month"] = b["max_drawdown_R"] = None

    # Legacy system
    sig = legacy_signals(df[period])
    leg_all = dedupe(sig, "leg", "legacy_score")
    leg_top = dedupe(sig, "leg", "legacy_score", top_k=TOP_K)
    leg_dec = decile_table(df[period & liq], "legacy_score", "atr")

    # Model
    model_cols = list(dict.fromkeys(MODEL_FEATURES + [
        "date", "ticker", "tier", "category", "atr_outcome", "atr_R", "atr_ret", "atr_held",
        "atr_exit_date"]))
    data = df.loc[liq & (df["atr_outcome"] >= 0), model_cols]
    pred = walk_forward(data)
    pred[["date", "ticker", "tier", "raw_p_stop", "raw_p_target", "p_stop", "p_target", "ev_R",
          "atr_outcome", "atr_R", "atr_ret"]].to_parquet(CACHE_DIR / "oos_predictions.parquet", index=False)
    ml_sel = sector_cap(pred[pred["ev_R"] > 0], "ev_R")
    ml_top = dedupe(ml_sel, "atr", "ev_R", top_k=TOP_K)
    ml_dec = decile_table(pred, "ev_R", "atr")
    calib = calibration_table(pred)
    sens = []
    for k in (3, 5, 10):
        for thr in (0.0, 0.1, 0.2):
            s = summarize(dedupe(sector_cap(pred[pred["ev_R"] > thr], "ev_R"), "atr", "ev_R", top_k=k), "atr")
            sens.append({"top_k/day": k, "min_ev_R": thr, "trades": s["trades"],
                         "target_hit_%": s.get("target_hit_rate"), "avg_net_%": s.get("avg_net_return_pct"),
                         "avg_R": s.get("avg_R"), "profit_factor": s.get("profit_factor")})

    # Final model on all data, for live use
    MODEL_DIR.mkdir(exist_ok=True)
    final = _train(data)
    final.booster_.save_model(str(MODEL_DIR / "swing_lgbm.txt"))
    imp = pd.Series(final.booster_.feature_importance("gain"), index=MODEL_FEATURES)
    imp = (imp / imp.sum() * 100).sort_values(ascending=False).round(1)
    summaries = {
        "Baseline (legacy SL/TP, every liquid stock-day)": base_leg,
        "Current BuzzFlow engine (all signals)": summarize(leg_all, "leg"),
        f"Current engine, top {TOP_K}/day": summarize(leg_top, "leg"),
        "Baseline (ATR SL/TP, every liquid stock-day)": base_atr,
        f"New model, top {TOP_K}/day, EV>0, max {SECTOR_CAP}/sector": summarize(ml_top, "atr"),
    }
    meta = {
        "trained_at": datetime.now().isoformat(timespec="seconds"),
        "train_range": [str(data["date"].min().date()), str(data["date"].max().date())],
        "features": MODEL_FEATURES, "horizon_days": HORIZON, "top_k": TOP_K,
        "min_turnover": MIN_TURNOVER, "min_price": MIN_PRICE,
        "class_R": _class_R(data),
        "calibrators": fit_calibrators(pred),
        "calibration": calib.assign(bucket=calib["bucket"].astype(str)).to_dict(orient="records"),
        "oos_summary": summaries,
        "oos_by_year": json.loads(by_year(ml_top, "atr", base_atr_rows).to_json(orient="records")),
        "oos_period": span,
    }
    (MODEL_DIR / "swing_meta.json").write_text(json.dumps(meta, indent=2, default=str))

    REPORT_DIR.mkdir(exist_ok=True)
    rep = [
        "# BuzzFlow swing engine: walk-forward backtest",
        f"\nGenerated {datetime.now():%Y-%m-%d %H:%M}. Out-of-sample period: **{span}**. "
        f"Universe: {df['ticker'].nunique()} NSE stocks, liquid filter = median daily "
        f"turnover ≥ ₹{MIN_TURNOVER / 1e7:.0f} cr and price ≥ ₹{MIN_PRICE:.0f}.",
        "\nEntry at next day's open; stop assumed first when both levels touch in one day; "
        f"max hold {HORIZON} trading days; returns net of round-trip costs (0.30–0.60% by tier). "
        "R = return as a multiple of the initial risk (entry − stop).",
        "\n## Headline comparison\n", _summary_table(summaries),
        "\n## Does the current entry score rank stocks at all?\n",
        "All liquid stock-days in the test period bucketed by legacy score (10 = highest), "
        "outcome under the ATR stop/target rule:\n", _md(leg_dec),
        "\n## New model: ranking power (deciles of expected R)\n", _md(ml_dec),
        "\n## New model: calibration (does 50% mean 50%?)\n",
        "raw_model_% is the model's own probability; predicted_% is after calibrating on earlier "
        "years only; actual_% is what happened.\n", _md(calib),
        "\n## Year by year\n### Current engine (all signals)\n", _md(by_year(leg_all, "leg", base_leg_rows)),
        f"\n### New model (top {TOP_K}/day)\n", _md(by_year(ml_top, "atr", base_atr_rows)),
        "\n## Sensitivity (not used to pick the rule; the rule was fixed in advance)\n",
        _md(pd.DataFrame(sens)),
        "\n## Pick mix by cap tier (new model)\n",
        _md(ml_top["tier"].value_counts().rename_axis("tier").reset_index(name="trades")),
        "\n## Most important features (final model, % of total gain)\n",
        _md(imp.head(15).rename_axis("feature").reset_index(name="gain_%")),
        "\n## Known limitations\n",
        "- **Survivorship bias:** the universe is today's index members, so stocks that were "
        "delisted or fell out of indices are missing. This flatters absolute returns for every "
        "system equally; compare systems against each other and against the baseline.",
        "- News sentiment and the earnings blackout of the live engine are not reproducible "
        "historically and are held neutral / ignored.",
        "- Trade-level statistics; portfolio-level capital constraints are not simulated yet.",
    ]
    (REPORT_DIR / "swing_backtest.md").write_text("\n".join(rep), encoding="utf-8")
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("\n".join(rep))


if __name__ == "__main__":
    main()
