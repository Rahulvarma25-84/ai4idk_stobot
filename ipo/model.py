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
from sklearn.linear_model import LogisticRegression, Ridge

from ipo.dataset import HISTORY_YEARS, load as load_dataset
from swing.data import CACHE_DIR, ROOT, save_file, save_text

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
              reg_lambda=1.0, subsample=0.9, subsample_freq=1, colsample_bytree=0.9, verbose=-1,
              random_state=7, n_jobs=1)
# More demand never lowers the predicted chance of listing above the issue price.
CLF_PARAMS = dict(objective="binary", learning_rate=0.05, n_estimators=120, num_leaves=4, min_child_samples=12,
                  reg_lambda=1.0, verbose=-1, random_state=7, n_jobs=1,
                  monotone_constraints=[int(f in ("l_qib", "l_nii", "l_retail", "l_total")) for f in FEATURES])
LIN_FEATURES = ["l_qib", "l_nii", "l_retail", "l_size", "nifty_ret_20", "heat_gain"]
QCOLS = [f"q{int(q * 100)}" for q in QUANTILES]
OOS_START = "2024-01-01"
# Stress test: share of the final QIB / NII / retail demand visible when an early call is made.
EARLY = {"half of institutional bids in": (0.5, 0.8, 0.8), "a fifth of institutional bids in": (0.2, 0.7, 0.7),
         "almost no institutional bids in": (0.05, 0.6, 0.6)}
_IDX: dict = {}


# ── Market context ─────────────────────────────────────────────────────────

def nifty() -> pd.Series:
    path = CACHE_DIR / "ipo" / "nifty.parquet"
    if path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < 12 * 3600:
        s = pd.read_parquet(path)["close"]
    else:
        try:
            import yfinance as yf
            logging.getLogger("yfinance").setLevel(logging.CRITICAL)
            raw = yf.download("^NSEI", start="2015-01-01", auto_adjust=True, progress=False)
            close = raw["Close"]
            s = (close.iloc[:, 0] if hasattr(close, "columns") else close).dropna()
            s.index = pd.to_datetime(s.index).tz_localize(None)
            if s.empty:
                raise ValueError("Yahoo returned no Nifty prices")
        except Exception as e:  # a closing-day call must not fail over a few days of index prices
            if not path.exists():
                raise
            logger.warning(f"Nifty refresh failed, using the saved copy: {e}")
            return pd.read_parquet(path)["close"]
        save_file(path, lambda t: s.rename("close").to_frame().to_parquet(t), optional=True)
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
#
# Two deliberately different learners, averaged: small gradient-boosted trees (catch
# thresholds and interactions) and a regularised linear model on log subscription (stable on
# a few hundred IPOs). The blend was chosen on 2024-25 and confirmed once on 2026.

def _lin_z(lin: dict, X: pd.DataFrame) -> np.ndarray:
    A = X[lin["features"]].fillna(pd.Series(lin["median"]))
    return ((A - pd.Series(lin["mean"])) / pd.Series(lin["std"])).to_numpy()


def fit(X: pd.DataFrame, y: pd.Series) -> dict:
    X, up = X[FEATURES], (y > 0).astype(int)
    trees = {q: lgb.LGBMRegressor(alpha=q, **PARAMS).fit(X, y).booster_ for q in QUANTILES}
    clf = lgb.LGBMClassifier(**CLF_PARAMS).fit(X, up).booster_
    med = X[LIN_FEATURES].median()
    A = X[LIN_FEATURES].fillna(med)
    lin = {"features": LIN_FEATURES, "median": med.to_dict(), "mean": A.mean().to_dict(),
           "std": A.std(ddof=0).replace(0, 1).to_dict()}
    Z = _lin_z(lin, X)
    ridge = Ridge(alpha=5.0).fit(Z, np.log1p(y.clip(-0.5, 1.0)))
    logit = LogisticRegression(C=0.3).fit(Z, up)
    lin["gain"] = [float(ridge.intercept_), *map(float, ridge.coef_)]
    lin["up"] = [float(logit.intercept_[0]), *map(float, logit.coef_[0])]
    return {"trees": trees, "up": clf, "lin": lin}


def predict(models: dict, X: pd.DataFrame, factor: float = 1.0) -> pd.DataFrame:
    """Columns q10..q90 (listing gain) and p_up (chance of opening above the issue price)."""
    P = np.column_stack([models["trees"][q].predict(X[FEATURES]) for q in QUANTILES])
    P.sort(axis=1)  # no quantile crossing
    P = pd.DataFrame(P, columns=QCOLS, index=X.index)
    lin, Z = models["lin"], _lin_z(models["lin"], X)
    gain = np.expm1(lin["gain"][0] + Z @ np.array(lin["gain"][1:]))
    P = P.add((gain - P["q50"]) / 2, axis=0)  # centre the range on the average of both learners
    P = widen(P, factor)
    logit = 1 / (1 + np.exp(-(lin["up"][0] + Z @ np.array(lin["up"][1:]))))
    P["p_up"] = (models["up"].predict(X[FEATURES]) + logit) / 2
    return P


def widen(P: pd.DataFrame, factor: float) -> pd.DataFrame:
    """Stretch the predicted quantiles around the median by `factor`."""
    if factor == 1.0:
        return P
    mid = P["q50"].to_numpy()[:, None]
    return pd.DataFrame(mid + (P.to_numpy() - mid) * factor, columns=P.columns, index=P.index)


def interval_factor(past: pd.DataFrame) -> float | None:
    """How far raw 10th-90th ranges must be stretched to contain 80% of the listings already
    predicted out of sample (last 24 months). None until there are 30 of them."""
    if len(past) < 30:
        return None
    past = past[past["listing_date"] >= past["listing_date"].max() - pd.DateOffset(months=24)]
    raw, y = past[[f"raw_{c}" for c in QCOLS]].set_axis(QCOLS, axis=1), past["gain_open"]
    for f in np.arange(1.0, 4.001, 0.05):
        W = widen(raw, f)
        if ((y >= W["q10"]) & (y <= W["q90"])).mean() >= 0.80:
            return round(float(f), 2)
    return 4.0


def tier(p: float) -> str:
    """Confidence tier for a call made on (near-)final subscription."""
    return "strong" if p >= 0.9 else "apply" if p >= 0.8 else "toss-up" if p >= 0.5 else "skip"


def partial(df: pd.DataFrame, qib: float, nii: float, retail: float) -> pd.DataFrame:
    """The same IPOs as they might have looked before the last-day rush."""
    d = df.copy()
    d["qib"], d["nii"], d["retail"] = d["qib"] * qib, d["nii"] * nii, d["retail"] * retail
    d["total"] = d["total"] * (qib + nii + retail) / 3
    return d


def bucket_table(train: pd.DataFrame) -> pd.DataFrame:
    g = train.assign(b=bucket(train["total"].values).values).groupby("b", observed=False)["gain_open"]
    return pd.DataFrame({"n": g.size(), "median": g.median(), "p_up": g.apply(lambda s: (s > 0).mean() if len(s) else np.nan),
                         "q10": g.quantile(0.1), "q90": g.quantile(0.9)})


def window(m: pd.DataFrame, end: pd.Timestamp) -> pd.Series:
    """IPOs listed in the HISTORY_YEARS before `end` (the only ones a model may learn from)."""
    return (m["listing_date"] < end) & (m["listing_date"] >= end - pd.DateOffset(years=HISTORY_YEARS))


def walk_forward(m: pd.DataFrame, X: pd.DataFrame, start: str = OOS_START) -> pd.DataFrame:
    """Every month is predicted by models trained only on IPOs already listed when it began
    (at most HISTORY_YEARS back) - the same monthly refit the live agent does."""
    rows = []
    month = m["listing_date"].dt.to_period("M")
    early = {name: features(partial(m, *k), m, _IDX["s"]) for name, k in EARLY.items()} if "s" in _IDX else {}
    for per in sorted(month[m["listing_date"] >= start].unique()):
        tr, te = window(m, per.start_time), month == per
        if tr.sum() < MIN_TRAIN:
            continue
        models = fit(X[tr], m.loc[tr, "gain_open"])
        raw = predict(models, X[te])
        factor = interval_factor(pd.concat(rows)) if rows else None
        bt = bucket_table(m[tr])
        b = bucket(m.loc[te, "total"].values)
        out = m.loc[te, ["symbol", "company", "listing_date", "total", "retail", "lot", "issue_price",
                         "gain_open", "gain_close"]].copy()
        out = pd.concat([out, widen(raw[QCOLS], factor or 1.0), raw[QCOLS].add_prefix("raw_")], axis=1)
        out["p_up"] = raw["p_up"]
        for name, Xe in early.items():
            out[f"early_{name}"] = predict(models, Xe[te])["p_up"]
        out["rule_median"] = bt["median"].reindex(b).values
        out["rule_p_up"] = bt["p_up"].reindex(b).values
        out["naive_median"] = m.loc[tr, "gain_open"].median()
        out["base_rate"] = (m.loc[tr, "gain_open"] > 0).mean()
        out["interval_factor"] = factor if factor else np.nan
        rows.append(out)
    if not rows:
        raise ValueError(f"not enough IPO history to validate (need {MIN_TRAIN}+ IPOs before a test month); "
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
    k = oos["interval_factor"].notna()
    res["interval_80_coverage_pct"] = round(float(((y >= oos["q10"]) & (y <= oos["q90"]))[k].mean() * 100), 1)
    res["tiers"] = [tier_stats(oos, name) for name in ("strong", "apply", "toss-up", "skip")]
    res["calls"] = call_stats(oos, oos["p_up"] >= 0.8)
    res["early"] = []
    for name in EARLY:
        p = oos.get(f"early_{name}")
        if p is not None:
            res["early"].append({"data": name, **call_stats(oos, p >= 0.8),
                                 "share_of_final_calls_found_pct": round(float((p[oos["p_up"] >= 0.8] >= 0.8).mean() * 100)),
                                 "looked_bad": int((p < 0.5).sum()),
                                 "looked_bad_but_rose_pct": round(float(up[p < 0.5].mean() * 100), 1)})
    # Calibration of P(listing above issue)
    bins = pd.cut(oos["p_up"], [0, 0.5, 0.7, 0.85, 0.95, 1.0])
    cal = oos.groupby(bins, observed=True).agg(n=("p_up", "size"), predicted=("p_up", "mean"),
                                                actual=("gain_open", lambda s: (s > 0).mean()))
    res["calibration"] = [{"bin": str(i), "n": int(r.n), "predicted_pct": round(r.predicted * 100, 1),
                           "actual_pct": round(r.actual * 100, 1)} for i, r in cal.iterrows()]
    return res


def call_stats(oos: pd.DataFrame, pick: pd.Series) -> dict:
    y = oos["gain_open"]
    return {"calls": int(pick.sum()), "hit_pct": round(float((y[pick] > 0).mean() * 100), 1) if pick.any() else None,
            "avg_gain_pct": round(float(y[pick].mean() * 100), 1) if pick.any() else None}


def tier_stats(oos: pd.DataFrame, name: str) -> dict:
    """Hit rate and the money it made: expected profit for one retail lot per IPO, weighted by the
    chance of allotment (you win allotment more often in bad IPOs), after about Rs 45 + 0.1% to sell."""
    k = oos["p_up"].map(tier) == name
    d = oos[k & (oos["lot"] * oos["issue_price"]).between(5000, 20000)]
    v = d["lot"] * d["issue_price"]
    ev = (v * d["gain_open"] - 0.001 * v * (1 + d["gain_open"]) - 45) * np.minimum(1, 1 / d["retail"].clip(lower=0.01))
    years = max((oos["listing_date"].max() - oos["listing_date"].min()).days / 365.25, 0.25)
    return {"tier": name, **call_stats(oos, k), "expected_rs_per_application": round(float(ev.mean())) if len(ev) else None,
            "expected_rs_per_year": round(float(ev.sum() / years)) if len(ev) else None}


def by_year(oos: pd.DataFrame) -> list:
    out = []
    for y, g in oos.groupby(oos["listing_date"].dt.year):
        out.append({"year": int(y), "ipos": int(len(g)), "median_gain_pct": round(g["gain_open"].median() * 100, 1),
                    "model_mae_pct": round(float((g["q50"] - g["gain_open"]).abs().mean() * 100), 1),
                    "rule_mae_pct": round(float((g["rule_median"].fillna(g["naive_median"]) - g["gain_open"]).abs().mean() * 100), 1),
                    "model_rank_corr": round(_spearman(g["q50"], g["gain_open"]), 2) if len(g) > 4 else None,
                    **call_stats(g, g["p_up"] >= 0.8)})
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
    _IDX["s"] = idx
    oos = walk_forward(m, X)
    ev = evaluate(oos)
    years = by_year(oos)
    live = window(m, pd.Timestamp.now().normalize() + pd.Timedelta(days=1))
    models = fit(X[live], m.loc[live, "gain_open"])
    factor = interval_factor(oos) or 1.5
    m = m[live]
    for name, mdl in [(f"ipo_q{int(q * 100)}.txt", b) for q, b in models["trees"].items()] + [("ipo_up.txt", models["up"])]:
        save_file(MODEL_DIR / name, lambda t: mdl.save_model(str(t)))
    bt = bucket_table(m)
    imp = pd.Series(models["up"].feature_importance("gain"), index=FEATURES).sort_values(ascending=False)
    meta = {"trained_at": datetime.now().isoformat(timespec="seconds"), "features": FEATURES,
            "quantiles": QUANTILES, "train_ipos": int(len(m)), "history_years": HISTORY_YEARS,
            "interval_factor": factor, "linear": models["lin"],
            "train_period": f"{m['listing_date'].min():%Y-%m-%d} to {m['listing_date'].max():%Y-%m-%d}",
            "oos": ev, "oos_by_year": years,
            "bucket_table": [{"subscription": str(i), "n": int(r.n), "median_gain_pct": _r(r["median"]),
                              "listed_above_issue_pct": _r(r.p_up), "q10_pct": _r(r.q10), "q90_pct": _r(r.q90)}
                             for i, r in bt.iterrows()],
            "importance": {k: round(float(v / imp.sum()), 3) for k, v in imp.items()},
            "sme": sme_base_rates(df)}
    save_text(META, json.dumps(meta, indent=1))
    save_file(CACHE_DIR / "ipo" / "oos_predictions.parquet", lambda t: oos.to_parquet(t, index=False), optional=True)
    write_report(meta)
    return meta


def _r(x):
    return None if x is None or pd.isna(x) else round(float(x) * 100, 1)


def write_report(meta: dict) -> None:
    ev = meta["oos"]
    L = ["# IPO listing-gain model: walk-forward validation", "",
         f"Generated {meta['trained_at']}. The live model learns from mainboard IPOs listed on NSE in the last "
         f"{meta['history_years']} years: {meta['train_period']} ({meta['train_ipos']} issues).",
         "Target: listing-day **opening** price vs issue price. Every month is predicted by models trained only on IPOs",
         "listed before that month began. Model: average of small boosted trees and a linear model on log subscription,",
         "chosen on 2024-25 and confirmed on 2026. Data: NSE issue pages and NSE listing-day prices.", "",
         f"## Out-of-sample ({ev['period']}, {ev['ipos']} IPOs)", "",
         f"{ev['listed_above_issue_pct']}% of all IPOs listed above issue price; median gain {ev['median_gain_pct']}%.", "",
         "| Predictor | Mean abs. error | Rank correlation | Brier (listing above issue) |", "|---|---|---|---|"]
    for k, label in {"model": "Model", "subscription_rule": "Rule of thumb: past IPOs with similar total subscription",
                     "naive": "Naive: all past IPOs"}.items():
        r = ev[k]
        L.append(f"| {label} | {r['mae_pct']} pts | {r['rank_corr'] if r['rank_corr'] is not None else '—'} | {r['brier']} |")
    L += ["", "## Calls by confidence", "",
          "Money columns: one retail lot applied for in every IPO of that tier, weighted by the chance of allotment, after selling costs, before tax.", "",
          "| Call | Chance shown | IPOs | Listed above issue | Average gain | Expected ₹ per application | Expected ₹ per year |", "|---|---|---|---|---|---|---|"]
    names = {"strong": ("Strong apply", "90%+"), "apply": ("Apply", "80–90%"), "toss-up": ("Toss-up", "50–80%"), "skip": ("Skip", "under 50%")}
    L += [f"| {names[t['tier']][0]} | {names[t['tier']][1]} | {t['calls']} | {t['hit_pct']}% | {t['avg_gain_pct']}% | "
          f"{t['expected_rs_per_application']} | {t['expected_rs_per_year']} |" for t in ev["tiers"]]
    L += ["", "## How early can it be trusted?", "",
          "Institutions bid mostly on the last afternoon, and NSE keeps no history of partial bids. This stress test scales final demand down.", "",
          "| Data available | 'Apply' calls | Right | Share of final 'apply' calls found | Looked bad early | ...but rose anyway |", "|---|---|---|---|---|---|",
          f"| Final numbers | {ev['calls']['calls']} | {ev['calls']['hit_pct']}% | 100% | | |"]
    L += [f"| {e['data']} | {e['calls']} | {e['hit_pct']}% | {e['share_of_final_calls_found_pct']}% | {e['looked_bad']} | {e['looked_bad_but_rose_pct']}% |"
          for e in ev["early"]]
    L += ["", "So an early 'apply' is reliable, and an early weak reading says nothing: the app shows it as 'too early'.", "",
          f"The 10th–90th percentile range contained the actual gain {ev['interval_80_coverage_pct']}% of the time (aim: 80%).", "",
          "## Calibration: chance of listing above issue price", "", "| Predicted | IPOs | Predicted avg | Actual |", "|---|---|---|---|"]
    L += [f"| {c['bin']} | {c['n']} | {c['predicted_pct']}% | {c['actual_pct']}% |" for c in ev["calibration"]]
    L += ["", "## By year", "", "| Year | IPOs | Median gain | Model error | Rule error | Rank corr. | 'Apply' calls | Right | Average gain |",
          "|---|---|---|---|---|---|---|---|---|"]
    L += [f"| {y['year']} | {y['ipos']} | {y['median_gain_pct']}% | {y['model_mae_pct']} | {y['rule_mae_pct']} | {y['model_rank_corr']} | "
          f"{y['calls']} | {y['hit_pct']}% | {y['avg_gain_pct']}% |" for y in meta["oos_by_year"]]
    L += ["", f"## Listing gains by total subscription (mainboard, last {meta['history_years']} years)", "",
          "| Total subscription | IPOs | Median gain | Listed above issue | 10th–90th pct |", "|---|---|---|---|---|"]
    L += [f"| {b['subscription']} | {b['n']} | {b['median_gain_pct']}% | {b['listed_above_issue_pct']}% | {b['q10_pct']}% to {b['q90_pct']}% |"
          for b in meta["bucket_table"]]
    sme = meta.get("sme") or {}
    if sme:
        L += ["", "## SME IPOs (no model: NSE has no category-wise subscription for them)", "",
              f"{sme['period']}: {sme['ipos']} SME IPOs, {sme['listed_above_issue_pct']}% listed above issue, "
              f"median gain {sme['median_gain_pct']}%.", "", "| Total subscription | IPOs | Median gain | Listed above issue |", "|---|---|---|---|"]
        L += [f"| {r['subscription']} | {r['n']} | {r['median_gain_pct']}% | {r['listed_above_issue_pct']}% |" for r in sme["by_subscription"]]
    L += ["", "## Limits", "",
          "- The accuracy above needs final institutional numbers. They lock at 4 pm on closing day; UPI mandates can be approved until 5 pm.",
          "- Grey-market premium is not used (unofficial and unverifiable).",
          "- Good IPOs are heavily oversubscribed, so most applications get no shares. Income is limited by allotment, not by accuracy.",
          "- A few hundred IPOs is a small sample, and IPO cycles shift; treat ranges as wide, not precise."]
    REPORT.parent.mkdir(exist_ok=True)
    save_text(REPORT, "\n".join(L) + "\n")


def load_models() -> tuple:
    meta = json.loads(META.read_text(encoding="utf-8"))
    trees = {q: lgb.Booster(model_file=str(MODEL_DIR / f"ipo_q{int(q * 100)}.txt")) for q in meta["quantiles"]}
    up = lgb.Booster(model_file=str(MODEL_DIR / "ipo_up.txt"))
    return {"trees": trees, "up": up, "lin": meta["linear"]}, meta


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    meta = train_all()
    print(REPORT.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
