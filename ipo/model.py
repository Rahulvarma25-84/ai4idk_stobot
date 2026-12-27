"""
Listing-gain model for mainboard IPOs, validated walk-forward by year.

    python -m ipo.model      # train, validate, write models/ipo_*.txt, models/ipo_meta.json,
                             # reports/ipo_backtest.md

Target: listing-day opening price vs issue price (what you get selling at the
open). Inputs are known before listing: final subscription by category, issue
size and type, market trend, and how recent IPOs listed. Each test year is
predicted by models trained only on earlier years, and the model is compared
with the rule of thumb investors already use (median gain of past IPOs with
similar total subscription). SME issues get historical base rates only: NSE
publishes no category-wise subscription for them.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timedelta

import lightgbm as lgb
import numpy as np
import pandas as pd

from ipo.dataset import HISTORY_YEARS, load as load_dataset
from swing.data import CACHE_DIR, ROOT

logger = logging.getLogger("ipo.model")
MODEL_DIR = ROOT / "models"
META = MODEL_DIR / "ipo_meta.json"
REPORT = ROOT / "reports" / "ipo_backtest.md"
QUANTILES = [0.1, 0.25, 0.5, 0.75, 0.9]
MIN_TRAIN = 40   # IPOs needed before a year can be tested
FEATURES = ["l_qib", "l_nii", "l_retail", "l_total", "l_size", "l_price", "ofs_only", "fresh_only",
            "nifty_ret_20", "nifty_vs_50", "heat_gain", "heat_n"]
BUCKETS = [0, 3, 10, 30, 100, np.inf]
BUCKET_LABELS = ["under 3x", "3–10x", "10–30x", "30–100x", "over 100x"]
PARAMS = dict(objective="quantile", learning_rate=0.05, n_estimators=250, num_leaves=4, min_child_samples=12,
              reg_lambda=1.0, subsample=0.9, subsample_freq=1, colsample_bytree=0.9, verbose=-1)


# ── Market context ─────────────────────────────────────────────────────────

def nifty() -> pd.Series:
    path = CACHE_DIR / "ipo" / "nifty.parquet"
    if path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < 12 * 3600:
        s = pd.read_parquet(path)["close"]
    else:
        import yfinance as yf
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        raw = yf.download("^NSEI", start="2015-01-01", auto_adjust=True, progress=False)
        close = raw["Close"]
        s = (close.iloc[:, 0] if hasattr(close, "columns") else close).dropna()
        s.index = pd.to_datetime(s.index).tz_localize(None)
        path.parent.mkdir(parents=True, exist_ok=True)
        s.rename("close").to_frame().to_parquet(path)
    return s


def market_features(asof: pd.Timestamp, idx: pd.Series) -> dict:
    hist = idx[idx.index <= asof]
    if len(hist) < 60:
        return {"nifty_ret_20": np.nan, "nifty_vs_50": np.nan}
    return {"nifty_ret_20": hist.iloc[-1] / hist.iloc[-21] - 1,
            "nifty_vs_50": hist.iloc[-1] / hist.tail(50).mean() - 1}


def heat(asof: pd.Timestamp, listed: pd.DataFrame, days: int = 60) -> dict:
    """How mainboard IPOs listed in the previous `days` days did (known before asof)."""
    w = listed[(listed["listing_date"] < asof) & (listed["listing_date"] >= asof - timedelta(days=days))]
    return {"heat_gain": w["gain_open"].mean() if len(w) else np.nan, "heat_n": float(len(w))}


def features(df: pd.DataFrame, listed: pd.DataFrame, idx: pd.Series) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    for c in ("qib", "nii", "retail", "total"):
        out[f"l_{c}"] = np.log1p(pd.to_numeric(df.get(c), errors="coerce"))
    out["l_size"] = np.log(pd.to_numeric(df["issue_size_cr"], errors="coerce").clip(lower=1))
    out["l_price"] = np.log(pd.to_numeric(df["issue_price"], errors="coerce").clip(lower=1))
    out["ofs_only"] = (df["issue_kind"] == "ofs").astype(float)
    out["fresh_only"] = (df["issue_kind"] == "fresh").astype(float)
    ctx = [dict(**market_features(pd.Timestamp(d), idx), **heat(pd.Timestamp(d), listed))
           for d in df["close_date"]]
    ctx = pd.DataFrame(ctx, index=df.index)
    return pd.concat([out, ctx], axis=1)[FEATURES].astype(float)


def mainboard(df: pd.DataFrame) -> pd.DataFrame:
    fpo = df["company"].fillna("").str.contains(r"\bFPO\b", case=False) | df["symbol"].str.endswith("FPO")
    m = df[(df["segment"] == "MAIN") & df["gain_open"].notna() & (df["total"] > 0) & ~fpo
           & (df["issue_price"] > 0) & df["close_date"].notna()].copy()
    # NSE's listing-day "previous close" is the issue price: drop rows where they disagree (bad joins)
    ok = m["list_prev_close"].isna() | ((m["list_prev_close"] / m["issue_price"] - 1).abs() < 0.02)
    return m[ok].sort_values("listing_date").reset_index(drop=True)


def bucket(total) -> pd.Series:
    return pd.cut(pd.Series(total, dtype=float), BUCKETS, labels=BUCKET_LABELS, right=False)


# ── Training / prediction ──────────────────────────────────────────────────

def fit(X: pd.DataFrame, y: pd.Series) -> dict:
    models = {}
    for q in QUANTILES:
        m = lgb.LGBMRegressor(alpha=q, random_state=7, **PARAMS)  # LightGBM forbids monotone constraints here
        m.fit(X, y)
        models[q] = m
    return models


def predict(models: dict, X: pd.DataFrame, factor: float = 1.0) -> pd.DataFrame:
    P = np.column_stack([models[q].predict(X) for q in QUANTILES])
    P.sort(axis=1)  # no quantile crossing
    return widen(pd.DataFrame(P, columns=[f"q{int(q * 100)}" for q in QUANTILES], index=X.index), factor)


def widen(P: pd.DataFrame, factor: float) -> pd.DataFrame:
    """Stretch the predicted quantiles around the median by `factor`."""
    if factor == 1.0:
        return P
    mid = P["q50"].to_numpy()[:, None]
    return pd.DataFrame(mid + (P.to_numpy() - mid) * factor, columns=P.columns, index=P.index)


def interval_factor(m: pd.DataFrame, X: pd.DataFrame, tr: pd.Series) -> float:
    """Quantile trees trained on a few hundred IPOs give ranges that are too narrow out of sample.
    Hold out the last calendar year of the training window, train on the years before it, and find
    how far the 10th-90th range must be stretched to contain 80% of that held-out year. Uses only
    training data, so the walk-forward test stays honest."""
    years = m.loc[tr, "listing_date"].dt.year
    if years.empty:
        return 1.0
    inner = tr & (m["listing_date"].dt.year < years.max())
    cal = tr & (m["listing_date"].dt.year == years.max())
    if inner.sum() < MIN_TRAIN or cal.sum() < 20:
        return 1.0
    P = predict(fit(X[inner], m.loc[inner, "gain_open"]), X[cal])
    y = m.loc[cal, "gain_open"]
    for f in np.arange(1.0, 3.001, 0.05):
        W = widen(P, f)
        if ((y >= W["q10"]) & (y <= W["q90"])).mean() >= 0.80:
            return round(float(f), 2)
    return 3.0


def p_up(row) -> float:
    """P(listing above issue price) read off the predicted quantiles (piecewise linear)."""
    qs = np.array([row[f"q{int(q * 100)}"] for q in QUANTILES])
    ps = np.array(QUANTILES)
    if qs[0] > 0:      # zero lies below the 10th percentile: extend the lower tail linearly
        slope = (ps[1] - ps[0]) / max(qs[1] - qs[0], 1e-6)
        cdf0 = max(0.02, ps[0] - slope * qs[0])
    elif qs[-1] < 0:   # zero lies above the 90th percentile
        slope = (ps[-1] - ps[-2]) / max(qs[-1] - qs[-2], 1e-6)
        cdf0 = min(0.98, ps[-1] + slope * -qs[-1])
    else:
        cdf0 = float(np.interp(0.0, qs, ps))
    return float(1 - cdf0)


def bucket_table(train: pd.DataFrame) -> pd.DataFrame:
    g = train.assign(b=bucket(train["total"].values).values).groupby("b", observed=False)["gain_open"]
    return pd.DataFrame({"n": g.size(), "median": g.median(), "p_up": g.apply(lambda s: (s > 0).mean() if len(s) else np.nan),
                         "q10": g.quantile(0.1), "q90": g.quantile(0.9)})


def window(m: pd.DataFrame, end: pd.Timestamp) -> pd.Series:
    """IPOs listed in the HISTORY_YEARS before `end` (the only ones a model may learn from)."""
    return (m["listing_date"] < end) & (m["listing_date"] >= end - pd.DateOffset(years=HISTORY_YEARS))


def walk_forward(m: pd.DataFrame, X: pd.DataFrame) -> pd.DataFrame:
    """Each calendar year is predicted by models trained only on the up-to-HISTORY_YEARS
    years before it."""
    rows = []
    for year in sorted(m["listing_date"].dt.year.unique()):
        tr = window(m, pd.Timestamp(year, 1, 1))
        te = m["listing_date"].dt.year == year
        if tr.sum() < MIN_TRAIN or te.sum() == 0:
            continue
        models = fit(X[tr], m.loc[tr, "gain_open"])
        factor = interval_factor(m, X, tr)
        P = predict(models, X[te], factor)
        bt = bucket_table(m[tr])
        b = bucket(m.loc[te, "total"].values)
        out = m.loc[te, ["symbol", "company", "listing_date", "total", "gain_open", "gain_close"]].copy()
        out = pd.concat([out, P], axis=1)
        out["p_up"] = P.apply(p_up, axis=1).values
        out["rule_median"] = bt["median"].reindex(b).values
        out["rule_p_up"] = bt["p_up"].reindex(b).values
        out["naive_median"] = m.loc[tr, "gain_open"].median()
        out["base_rate"] = (m.loc[tr, "gain_open"] > 0).mean()
        out["interval_factor"] = factor
        rows.append(out)
    if not rows:
        raise ValueError(f"not enough IPO history to validate (need {MIN_TRAIN}+ IPOs before a test year); "
                         f"run python -m ipo.dataset first")
    return pd.concat(rows, ignore_index=True)


def _spearman(a, b) -> float:
    return float(pd.Series(a).rank().corr(pd.Series(b).rank()))


def evaluate(oos: pd.DataFrame) -> dict:
    y = oos["gain_open"]
    up = (y > 0).astype(float)
    res = {"ipos": int(len(oos)), "period": f"{oos['listing_date'].min():%Y-%m-%d} to {oos['listing_date'].max():%Y-%m-%d}",
           "listed_above_issue_pct": round(up.mean() * 100, 1), "median_gain_pct": round(y.median() * 100, 1)}
    for name, col, pcol in [("model", "q50", "p_up"), ("subscription_rule", "rule_median", "rule_p_up"),
                            ("naive", "naive_median", "base_rate")]:
        pred = oos[col].fillna(oos["naive_median"])
        pp = oos[pcol].fillna(oos["base_rate"]).clip(0.01, 0.99)
        res[name] = {"mae_pct": round(float((pred - y).abs().mean() * 100), 2),
                     "rank_corr": round(_spearman(pred, y), 3) if name != "naive" else None,
                     "brier": round(float(((pp - up) ** 2).mean()), 4)}
    res["interval_80_coverage_pct"] = round(float(((y >= oos["q10"]) & (y <= oos["q90"])).mean() * 100), 1)
    # Decision rule: apply only when the median estimate is a gain of at least 10%
    def decision(pick):
        return {"share_of_ipos_pct": round(pick.mean() * 100, 1),
                "listed_above_issue_pct": round(float((y[pick] > 0).mean() * 100), 1) if pick.any() else None,
                "avg_gain_pct": round(float(y[pick].mean() * 100), 1) if pick.any() else None,
                "skipped_avg_gain_pct": round(float(y[~pick].mean() * 100), 1) if (~pick).any() else None}
    res["apply_if_median_ge_10pct"] = decision(oos["q50"] >= 0.10)
    res["rule_apply_if_median_ge_10pct"] = decision(oos["rule_median"].fillna(oos["naive_median"]) >= 0.10)
    # Calibration of P(listing above issue)
    bins = pd.cut(oos["p_up"], [0, 0.5, 0.7, 0.85, 0.95, 1.0])
    cal = oos.groupby(bins, observed=True).agg(n=("p_up", "size"), predicted=("p_up", "mean"),
                                                actual=("gain_open", lambda s: (s > 0).mean()))
    res["calibration"] = [{"bin": str(i), "n": int(r.n), "predicted_pct": round(r.predicted * 100, 1),
                           "actual_pct": round(r.actual * 100, 1)} for i, r in cal.iterrows()]
    return res


def by_year(oos: pd.DataFrame) -> list:
    out = []
    for y, g in oos.groupby(oos["listing_date"].dt.year):
        out.append({"year": int(y), "ipos": int(len(g)), "median_gain_pct": round(g["gain_open"].median() * 100, 1),
                    "model_mae_pct": round(float((g["q50"] - g["gain_open"]).abs().mean() * 100), 1),
                    "rule_mae_pct": round(float((g["rule_median"].fillna(g["naive_median"]) - g["gain_open"]).abs().mean() * 100), 1),
                    "model_rank_corr": round(_spearman(g["q50"], g["gain_open"]), 2) if len(g) > 4 else None})
    return out


def sme_base_rates(df: pd.DataFrame) -> dict:
    s = df[(df["segment"] == "SME") & df["gain_open"].notna() & (df["issue_price"] > 0)].copy()
    if s.empty:
        return {}
    recent = s[s["listing_date"] >= s["listing_date"].max() - pd.Timedelta(days=730)]
    rows = []
    b = bucket(recent["total"].values)
    for lbl in BUCKET_LABELS:
        g = recent["gain_open"][(b == lbl).values]
        if len(g):
            rows.append({"subscription": lbl, "n": int(len(g)), "median_gain_pct": round(g.median() * 100, 1),
                         "listed_above_issue_pct": round((g > 0).mean() * 100, 1)})
    return {"period": f"{recent['listing_date'].min():%Y-%m-%d} to {recent['listing_date'].max():%Y-%m-%d}",
            "ipos": int(len(recent)), "median_gain_pct": round(recent["gain_open"].median() * 100, 1),
            "listed_above_issue_pct": round((recent["gain_open"] > 0).mean() * 100, 1), "by_subscription": rows}


# ── Main ───────────────────────────────────────────────────────────────────

def train_all():
    df = load_dataset()
    m = mainboard(df)
    idx = nifty()
    X = features(m, m, idx)
    logger.info(f"{len(m)} mainboard IPOs with subscription and listing price "
                f"({m['listing_date'].min():%Y-%m-%d} to {m['listing_date'].max():%Y-%m-%d})")
    oos = walk_forward(m, X)
    ev = evaluate(oos)
    years = by_year(oos)
    live = window(m, pd.Timestamp.now().normalize() + pd.Timedelta(days=1))
    models = fit(X[live], m.loc[live, "gain_open"])
    factor = interval_factor(m, X, live)
    m = m[live]
    MODEL_DIR.mkdir(exist_ok=True)
    for q, mdl in models.items():
        mdl.booster_.save_model(str(MODEL_DIR / f"ipo_q{int(q * 100)}.txt"))
    bt = bucket_table(m)
    imp = pd.Series(models[0.5].booster_.feature_importance("gain"), index=FEATURES).sort_values(ascending=False)
    meta = {"trained_at": datetime.now().isoformat(timespec="seconds"), "features": FEATURES,
            "quantiles": QUANTILES, "train_ipos": int(len(m)), "history_years": HISTORY_YEARS,
            "interval_factor": factor,
            "train_period": f"{m['listing_date'].min():%Y-%m-%d} to {m['listing_date'].max():%Y-%m-%d}",
            "oos": ev, "oos_by_year": years,
            "bucket_table": [{"subscription": str(i), "n": int(r.n), "median_gain_pct": _r(r["median"]),
                              "listed_above_issue_pct": _r(r.p_up), "q10_pct": _r(r.q10), "q90_pct": _r(r.q90)}
                             for i, r in bt.iterrows()],
            "importance": {k: round(float(v / imp.sum()), 3) for k, v in imp.items()},
            "sme": sme_base_rates(df)}
    META.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    oos.to_parquet(CACHE_DIR / "ipo" / "oos_predictions.parquet", index=False)
    write_report(meta)
    return meta


def _r(x):
    return None if x is None or pd.isna(x) else round(float(x) * 100, 1)


def write_report(meta: dict) -> None:
    ev = meta["oos"]
    L = ["# IPO listing-gain model: walk-forward validation", "",
         f"Generated {meta['trained_at']}. The live model learns from mainboard IPOs listed on NSE in the last "
         f"{meta['history_years']} years: {meta['train_period']} ({meta['train_ipos']} issues).",
         "Target: listing-day **opening** price vs issue price. Each test year is predicted by models trained only on",
         f"the (up to) {meta['history_years']} years before it. Data: NSE issue pages (final consolidated subscription)",
         "and NSE listing-day prices.", "",
         f"## Out-of-sample ({ev['period']}, {ev['ipos']} IPOs)", "",
         f"{ev['listed_above_issue_pct']}% listed above issue price; median gain {ev['median_gain_pct']}%.", "",
         "| Predictor | Mean abs. error | Rank correlation | Brier (listing above issue) |", "|---|---|---|---|"]
    names = {"model": "Model (subscription + size + market + recent IPOs)",
             "subscription_rule": "Rule of thumb: median of past IPOs with similar total subscription",
             "naive": "Naive: median of all past IPOs"}
    for k, label in names.items():
        r = ev[k]
        L.append(f"| {label} | {r['mae_pct']} pts | {r['rank_corr'] if r['rank_corr'] is not None else '—'} | {r['brier']} |")
    L += ["", f"80% prediction interval (10th–90th percentile) contained the actual gain {ev['interval_80_coverage_pct']}% of the time. "
          "Ranges are stretched by a factor learned on each training window's last year (quantile trees alone run too narrow); "
          f"the live model uses {meta.get('interval_factor', 1.0)}x.", "",
          "### Decision rule: apply only when the median estimate is a gain of at least 10%", "",
          "| Using | Flags | Of those, listed above issue | Their average gain | Skipped IPOs' average gain |", "|---|---|---|---|---|"]
    for label, key in [("Model", "apply_if_median_ge_10pct"), ("Rule of thumb", "rule_apply_if_median_ge_10pct")]:
        a = ev.get(key)
        if a:
            L.append(f"| {label} | {a['share_of_ipos_pct']}% of IPOs | {a['listed_above_issue_pct']}% | {a['avg_gain_pct']}% | {a['skipped_avg_gain_pct']}% |")
    L += ["",
          "### Calibration: chance of listing above issue price", "", "| Predicted | IPOs | Predicted avg | Actual |", "|---|---|---|---|"]
    L += [f"| {c['bin']} | {c['n']} | {c['predicted_pct']}% | {c['actual_pct']}% |" for c in ev["calibration"]]
    L += ["", "## By year", "", "| Year | IPOs | Median gain | Model error | Rule error | Model rank corr. |", "|---|---|---|---|---|---|"]
    L += [f"| {y['year']} | {y['ipos']} | {y['median_gain_pct']}% | {y['model_mae_pct']} | {y['rule_mae_pct']} | {y['model_rank_corr']} |"
          for y in meta["oos_by_year"]]
    L += ["", f"## Listing gains by total subscription (mainboard, last {meta['history_years']} years)", "",
          "| Total subscription | IPOs | Median gain | Listed above issue | 10th–90th pct |", "|---|---|---|---|---|"]
    L += [f"| {b['subscription']} | {b['n']} | {b['median_gain_pct']}% | {b['listed_above_issue_pct']}% | {b['q10_pct']}% to {b['q90_pct']}% |"
          for b in meta["bucket_table"]]
    L += ["", "## What drives the model", "", ", ".join(f"{k} {v:.0%}" for k, v in meta["importance"].items()), ""]
    sme = meta.get("sme") or {}
    if sme:
        L += ["## SME IPOs (no model: NSE has no category-wise subscription for them)", "",
              f"{sme['period']}: {sme['ipos']} SME IPOs, {sme['listed_above_issue_pct']}% listed above issue, "
              f"median gain {sme['median_gain_pct']}%.", "", "| Total subscription | IPOs | Median gain | Listed above issue |", "|---|---|---|---|"]
        L += [f"| {r['subscription']} | {r['n']} | {r['median_gain_pct']}% | {r['listed_above_issue_pct']}% |" for r in sme["by_subscription"]]
    L += ["", "## Limits", "",
          "- Final subscription is known only after bidding closes. Before that, the live figure is a lower bound,",
          "  and QIB demand usually arrives on the last day, so estimates made mid-issue lean low.",
          "- Grey-market premium is not used (unofficial and unverifiable).",
          "- Allotment is a lottery for retail when oversubscribed; expected value per application accounts for that.",
          "- A few hundred IPOs is a small sample, and IPO cycles shift; treat ranges as wide, not precise."]
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")


def load_models() -> tuple:
    meta = json.loads(META.read_text(encoding="utf-8"))
    boosters = {q: lgb.Booster(model_file=str(MODEL_DIR / f"ipo_q{int(q * 100)}.txt")) for q in meta["quantiles"]}
    return boosters, meta


def predict_live(boosters: dict, X: pd.DataFrame, factor: float = 1.0) -> pd.DataFrame:
    P = np.column_stack([boosters[q].predict(X[FEATURES]) for q in QUANTILES])
    P.sort(axis=1)
    return widen(pd.DataFrame(P, columns=[f"q{int(q * 100)}" for q in QUANTILES], index=X.index), factor)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    meta = train_all()
    print(REPORT.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
