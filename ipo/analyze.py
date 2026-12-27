"""
Live IPO analysis: open, upcoming and just-closed IPOs with an evidence-based
listing-gain estimate, retail allotment odds and expected profit per
application. Every estimate made after bidding closes is stored and scored
against the actual listing, so the model keeps a live track record.

    python -m ipo.analyze            # print the current report
    python -m ipo.analyze --record   # also store estimates / score listed ones
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import List, Optional

import numpy as np
import pandas as pd

from ipo import model as M
from ipo.dataset import SEGMENTS, listing_bar, load as load_dataset, past_issues
from ipo.nse import NSE, NSEError, issue_kind, parse_band, parse_date, parse_lot, parse_subscription, to_float
from swing.ledger import db_path

logger = logging.getLogger("ipo.analyze")
APPLY_MEDIAN = 0.10   # validated decision threshold (see reports/ipo_backtest.md)


# ── Prediction ledger ──────────────────────────────────────────────────────

@contextmanager
def _db():
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS ipo_predictions (
        symbol TEXT NOT NULL, stage TEXT NOT NULL, segment TEXT, company TEXT, close_date TEXT,
        issue_price REAL, lot INTEGER, subscription TEXT, q10 REAL, q25 REAL, q50 REAL, q75 REAL, q90 REAL,
        p_up REAL, made_at TEXT, listing_date TEXT, list_open REAL, actual_gain REAL, scored_at TEXT,
        PRIMARY KEY(symbol, stage))""")
    try:
        with c:
            yield c
    finally:
        c.close()


def record_prediction(a: dict, stage: str) -> None:
    e = a.get("estimate") or {}
    with _db() as c:
        c.execute("""INSERT INTO ipo_predictions(symbol, stage, segment, company, close_date, issue_price, lot,
                     subscription, q10, q25, q50, q75, q90, p_up, made_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(symbol, stage) DO UPDATE SET subscription=excluded.subscription, q10=excluded.q10,
                     q25=excluded.q25, q50=excluded.q50, q75=excluded.q75, q90=excluded.q90, p_up=excluded.p_up,
                     made_at=excluded.made_at""",
                  (a["symbol"], stage, a["segment"], a["company"], a["close_date"], a["issue_price"], a.get("lot"),
                   json.dumps(a.get("subscription") or {}), e.get("q10"), e.get("q25"), e.get("q50"), e.get("q75"),
                   e.get("q90"), e.get("p_up"), datetime.now().isoformat(timespec="seconds")))


def score_listed(nse: NSE, past: pd.DataFrame) -> List[dict]:
    """Fill in actual listing gains for stored estimates whose IPO has listed."""
    scored = []
    with _db() as c:
        pending = [dict(r) for r in c.execute("SELECT * FROM ipo_predictions WHERE scored_at IS NULL")]
    for p in pending:
        row = past[past["symbol"] == p["symbol"]]
        if row.empty or pd.isna(row["listing_date"].iloc[0]) or row["listing_date"].iloc[0] > date.today():
            continue
        r = row.iloc[0]
        try:
            bar = listing_bar(nse, p["symbol"], SEGMENTS[r["securityType"]][2], r["listing_date"], {})
        except NSEError as e:
            logger.warning(f"listing price for {p['symbol']} unavailable: {e}")
            continue
        if not bar:
            continue
        price = r["issue_price"] or p["issue_price"]
        gain = bar["list_open"] / price - 1
        with _db() as c:
            c.execute("UPDATE ipo_predictions SET listing_date=?, list_open=?, actual_gain=?, issue_price=?, scored_at=? "
                      "WHERE symbol=? AND stage=?", (str(r["listing_date"]), bar["list_open"], gain, price,
                                                     datetime.now().isoformat(timespec="seconds"), p["symbol"], p["stage"]))
        scored.append(dict(p, list_open=bar["list_open"], actual_gain=gain, issue_price=price))
    return scored


def track_record(stage: str = "final") -> dict:
    with _db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM ipo_predictions WHERE stage=? ORDER BY close_date DESC", (stage,))]
    done = [r for r in rows if r["actual_gain"] is not None and r["q50"] is not None]
    out = {"stage": stage, "predicted": len(rows), "scored": len(done), "rows": rows[:40]}
    if done:
        err = [abs(r["q50"] - r["actual_gain"]) for r in done]
        inside = [r["q10"] <= r["actual_gain"] <= r["q90"] for r in done]
        flagged = [r for r in done if r["q50"] >= APPLY_MEDIAN]
        out.update(mae_pct=round(float(np.mean(err)) * 100, 1),
                   in_range_pct=round(float(np.mean(inside)) * 100, 1),
                   direction_right_pct=round(float(np.mean([(r["q50"] > 0) == (r["actual_gain"] > 0) for r in done])) * 100, 1),
                   flagged=len(flagged),
                   flagged_avg_gain_pct=round(float(np.mean([r["actual_gain"] for r in flagged])) * 100, 1) if flagged else None)
    return out


# ── Analysis ───────────────────────────────────────────────────────────────

class Analyzer:
    def __init__(self, nse: Optional[NSE] = None):
        self.nse = nse or NSE()
        self.boosters, self.meta = M.load_models()
        self.data = load_dataset()
        self.main = M.mainboard(self.data)
        self.idx = M.nifty()
        X = M.features(self.main, self.main, self.idx)
        cols = ["l_qib", "l_nii", "l_retail", "l_size"]
        self._knn = X[cols]
        self._knn_mu, self._knn_sd = self._knn.mean(), self._knn.std().replace(0, 1)
        self._knn_cols = cols

    def comparables(self, feats: pd.Series, k: int = 5) -> List[dict]:
        z = (self._knn - self._knn_mu) / self._knn_sd
        q = (feats[self._knn_cols] - self._knn_mu) / self._knn_sd
        d = ((z - q) ** 2).sum(axis=1, min_count=1)
        d = d[z.notna().all(axis=1)]
        out = []
        for i in d.nsmallest(k).index:
            r = self.main.loc[i]
            out.append({"symbol": r["symbol"], "company": r["company"], "year": int(r["listing_date"].year),
                        "total": round(float(r["total"]), 1), "gain_pct": round(float(r["gain_open"]) * 100, 1)})
        return out

    def analyse(self, issue: dict) -> dict:
        """issue: symbol, company, segment (MAIN/SME), open_date, close_date, band text, issue type text."""
        sym, seg = issue["symbol"], issue["segment"]
        lo, hi = parse_band(issue.get("band"))
        a = {"symbol": sym, "company": issue.get("company"), "segment": seg, "status": issue["status"],
             "open_date": str(issue.get("open_date") or ""), "close_date": str(issue.get("close_date") or ""),
             "band": [lo, hi], "issue_price": to_float(issue.get("issue_price")) or hi,
             "issue_kind": issue_kind(issue.get("issue_type")),
             "lot": None, "subscription": {}, "estimate": None, "notes": []}
        try:
            detail = self.nse.ipo_detail(sym, "EQ" if seg == "MAIN" else "SME")
        except NSEError as e:
            a["notes"].append(f"NSE detail unavailable: {e}")
            detail = {}
        a["lot"] = parse_lot(detail)
        sub = parse_subscription(detail)
        a["subscription"] = {k: round(v, 2) for k, v in sub.items() if not k.endswith("_offered") and k != "total_from_demand_graph"}
        price = a["issue_price"]
        if a["lot"] and price:
            a["lot_value"] = round(a["lot"] * price)
        offered = sub.get("total_offered")
        a["issue_size_cr"] = round(offered * price / 1e7, 1) if offered and price else None
        if a["status"] == "upcoming" or not sub.get("total"):
            a["notes"].append("No bids yet: an estimate appears once bidding has data.")
            return a

        retail_x = sub.get("retail") if seg == "MAIN" else sub.get("total")
        if retail_x:
            a["allotment_odds"] = 1.0 if retail_x <= 1 else round(1 / retail_x, 4)

        if seg == "SME":
            sme = self.meta.get("sme") or {}
            lbl = str(M.bucket([sub["total"]]).iloc[0])
            br = next((r for r in sme.get("by_subscription", []) if r["subscription"] == lbl), None)
            a["base_rate"] = dict(br or {}, scope=f"SME IPOs {sme.get('period', '')}")
            a["notes"].append("SME issue: no model (NSE publishes no category-wise SME subscription). "
                              "Shown: how past SME IPOs with similar total subscription listed.")
            return a

        row = pd.DataFrame([{"qib": sub.get("qib"), "nii": sub.get("nii"), "retail": sub.get("retail"),
                             "total": sub.get("total"), "issue_size_cr": a["issue_size_cr"], "issue_price": price,
                             "issue_kind": a["issue_kind"], "close_date": pd.Timestamp(date.today())}])
        X = M.features(row, self.main, self.idx)
        P = M.predict_live(self.boosters, X, self.meta.get("interval_factor", 1.0)).iloc[0]
        est = {k: round(float(v), 4) for k, v in P.items()}
        est["p_up"] = round(M.p_up(P), 3)
        a["estimate"] = est
        a["comparables"] = self.comparables(X.iloc[0])
        bt = next((b for b in self.meta["bucket_table"] if b["subscription"] == str(M.bucket([sub["total"]]).iloc[0])), None)
        a["base_rate"] = bt
        if a.get("lot_value"):
            a["if_allotted"] = {k: round(a["lot_value"] * est[k]) for k in ("q10", "q50", "q90")}
            if a.get("allotment_odds"):
                a["expected_per_application"] = round(a["allotment_odds"] * a["lot_value"] * est["q50"])
        a["verdict"] = ("apply" if est["q50"] >= APPLY_MEDIAN else "marginal" if est["q50"] > 0 else "avoid")
        # Backtest: the model and the subscription rule of thumb are about equally accurate, so say when they part ways
        if bt and bt.get("median_gain_pct") is not None and bt.get("n", 0) >= 8:
            rule_apply = bt["median_gain_pct"] >= APPLY_MEDIAN * 100
            if rule_apply != (a["verdict"] == "apply"):
                a["notes"].append(f"The model and the rule of thumb disagree here (past IPOs subscribed {bt['subscription']} "
                                  f"listed a median {bt['median_gain_pct']:+.0f}%): treat this one as a closer call.")
        if a["status"] == "open":
            a["notes"].append("Bidding is still open: final subscription (especially QIB) usually rises on the last day, "
                              "so this estimate leans low.")
        return a

    def current(self) -> List[dict]:
        today = date.today()
        bidding_over = datetime.now().hour >= 17  # bids close at 5 pm on the last day
        issues = []
        for r in self.nse.current_issues() + self.nse.upcoming_issues():
            seg = "SME" if "sme" in str(r.get("series") or r.get("segment") or "").lower() else "MAIN"
            o, c = parse_date(r.get("issueStartDate")), parse_date(r.get("issueEndDate"))
            status = ("upcoming" if o and o > today else
                      "open" if c and (c > today or (c == today and not bidding_over)) else "closed")
            issues.append({"symbol": r.get("symbol"), "company": r.get("companyName"), "segment": seg,
                           "open_date": o, "close_date": c, "band": r.get("issuePrice"),
                           "issue_type": r.get("issueType"), "status": status})
        # Closed in the last 10 days and not listed yet (from the past-issues list)
        seen = {i["symbol"] for i in issues}
        past = past_issues(self.nse, max_age_hours=3)
        recent = past[past["listing_date"].isna() & past["close_date"].notna()
                      & (past["close_date"] >= today - timedelta(days=10)) & (past["close_date"] <= today)]
        for _, r in recent.iterrows():
            if r["symbol"] not in seen:
                issues.append({"symbol": r["symbol"], "company": r["company"],
                               "segment": "SME" if r["securityType"] == "SME" else "MAIN",
                               "open_date": r["open_date"], "close_date": r["close_date"], "band": r["priceRange"],
                               "issue_type": r["issueType"], "status": "closed", "issue_price": r["issue_price"]})
        dedup = {(i["symbol"]): i for i in issues if i["symbol"]}
        out = []
        for i in dedup.values():
            try:
                out.append(self.analyse(i))
            except Exception as e:
                logger.exception(f"analysis of {i['symbol']} failed")
                out.append(dict(i, open_date=str(i.get("open_date") or ""), close_date=str(i.get("close_date") or ""),
                                band=list(parse_band(i.get("band"))), issue_price=None, notes=[f"analysis failed: {e}"]))
        order = {"open": 0, "closed": 1, "upcoming": 2}
        out.sort(key=lambda a: (order.get(a["status"], 3), a["segment"] != "MAIN", a.get("close_date") or ""))
        return out


# ── Report formatting ──────────────────────────────────────────────────────

def _e(s) -> str:
    return html.escape(str(s))


def _pct(x, d=0) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def _inr(x) -> str:
    return "—" if x is None else ("−" if x < 0 else "") + f"₹{abs(x):,.0f}"


def _odds(p) -> str:
    return "—" if not p else "certain" if p >= 1 else f"≥1 in {1 / p:,.0f}"


def format_ipo(a: dict, html_mode: bool = True) -> str:
    b = (lambda s: f"<b>{_e(s)}</b>") if html_mode else str
    e = _e if html_mode else str
    status = {"open": f"open till {a['close_date']}", "closed": f"closed {a['close_date']}, awaiting listing",
              "upcoming": f"opens {a['open_date']}"}.get(a["status"], a["status"])
    seg = " · SME" if a["segment"] == "SME" else ""
    L = [f"{b(a['company'] or a['symbol'])} ({e(a['symbol'])}{seg}) — {e(status)}"]
    band = a.get("band") or [None, None]
    terms = []
    if band[1]:
        terms.append(f"₹{band[0]:,.0f}–{band[1]:,.0f}" if band[0] != band[1] else f"₹{band[1]:,.0f}")
    if a.get("lot"):
        terms.append(f"lot {a['lot']} (₹{a.get('lot_value', 0):,.0f})")
    if a.get("issue_size_cr"):
        terms.append(f"₹{a['issue_size_cr']:,.0f} cr")
    if terms:
        L.append(" · ".join(terms))
    s = a.get("subscription") or {}
    if s.get("total"):
        parts = [f"{lbl} {s[k]:.1f}x" for k, lbl in (("qib", "QIB"), ("nii", "NII"), ("retail", "Retail")) if s.get(k)]
        L.append(f"Subscribed {s['total']:.1f}x" + (f" ({', '.join(parts)})" if parts else ""))
    est = a.get("estimate")
    if est:
        verdict = {"apply": "✅ Worth applying", "marginal": "➖ Marginal", "avoid": "⚠️ Likely weak listing"}[a["verdict"]]
        L.append(f"{verdict}: expected listing {_pct(est['q50'])} (likely {_pct(est['q10'])} to {_pct(est['q90'])}), "
                 f"{est['p_up'] * 100:.0f}% chance above issue price")
        if a.get("if_allotted"):
            ia = a["if_allotted"]
            L.append(f"If allotted 1 lot: {_inr(ia['q50'])} (range {_inr(ia['q10'])} to {_inr(ia['q90'])}) · "
                     f"allotment odds {_odds(a.get('allotment_odds'))}"
                     + (f" · ≈{_inr(a['expected_per_application'])} per application" if a.get("expected_per_application") is not None else ""))
        br = a.get("base_rate") or {}
        if br.get("n"):
            L.append(f"Rule of thumb: past IPOs subscribed {br['subscription']} listed a median {br['median_gain_pct']:+.0f}%, "
                     f"{br['listed_above_issue_pct']:.0f}% above issue ({br['n']} IPOs)")
        if a.get("comparables"):
            L.append("Similar past IPOs: " + ", ".join(f"{c['symbol']} {c['year']} {c['total']:.0f}x → {c['gain_pct']:+.0f}%"
                                                      for c in a["comparables"][:4]))
    elif a.get("base_rate") and a["segment"] == "SME":
        br = a["base_rate"]
        if br.get("n"):
            L.append(f"Past SME IPOs subscribed {br['subscription']}: {br['listed_above_issue_pct']:.0f}% listed above issue, "
                     f"median {br['median_gain_pct']:+.0f}% ({br['n']} IPOs)")
        if a.get("allotment_odds"):
            L.append(f"Allotment odds {_odds(a['allotment_odds'])}")
    for n in a.get("notes") or []:
        L.append(f"<i>{e(n)}</i>" if html_mode else f"  note: {n}")
    return "\n".join(L)


def format_report(analyses: List[dict], meta: dict, html_mode: bool = True, scored: Optional[List[dict]] = None) -> str:
    scored = [s for s in scored or [] if s.get("stage") == "final"]
    if not analyses and not scored:
        return ""
    b = (lambda s: f"<b>{s}</b>") if html_mode else str
    e = _e if html_mode else str
    ev = meta.get("oos", {})
    L = [b("🆕 IPO watch")]
    if scored:
        L += ["", b("Listed")]
        for s in scored:
            L.append(f"{'✅' if s['actual_gain'] > 0 else '🔻'} {e(s['company'] or s['symbol'])} opened "
                     f"{_pct(s['actual_gain'], 1)} vs issue (estimate {_pct(s['q50'])}, likely {_pct(s['q10'])} to {_pct(s['q90'])})")
    for a in analyses:
        L += ["", format_ipo(a, html_mode)]
    if ev:
        L += ["", f"<i>Model tested on {ev.get('ipos')} past mainboard IPOs: typical error ±{ev.get('model', {}).get('mae_pct')} pts "
                  f"(rule of thumb ±{ev.get('subscription_rule', {}).get('mae_pct')}); "
                  f"the actual gain fell in the 'likely' range {ev.get('interval_80_coverage_pct')}% of the time. "
                  f"Not investment advice.</i>" if html_mode else
              f"Model tested on {ev.get('ipos')} past mainboard IPOs: typical error ±{ev.get('model', {}).get('mae_pct')} pts "
              f"(rule of thumb ±{ev.get('subscription_rule', {}).get('mae_pct')})."]
    return "\n".join(L)


LATEST = M.CACHE_DIR / "ipo" / "latest.json"


def load_latest() -> Optional[dict]:
    return json.loads(LATEST.read_text(encoding="utf-8")) if LATEST.exists() else None


def run(record: bool = False) -> tuple:
    """Returns (analyses, model meta, estimates scored against today's listings).
    With record=True (the scheduled runs) it also adds newly listed IPOs to the
    history, stores estimates and scores listed ones."""
    nse = NSE()
    if record:
        from ipo.dataset import build
        try:
            build()  # cached: only new listings hit NSE
        except Exception:
            logger.exception("IPO history refresh failed; using the cached dataset")
    an = Analyzer(nse)
    analyses = an.current()
    LATEST.parent.mkdir(parents=True, exist_ok=True)
    LATEST.write_text(json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"),
                                  "analyses": analyses}, default=str), encoding="utf-8")
    scored = []
    if record:
        for a in analyses:
            if a.get("estimate") and a["status"] == "closed":
                record_prediction(a, "final")
            elif a.get("estimate") and a["status"] == "open" and a["close_date"] == date.today().isoformat():
                record_prediction(a, "last_day")
        scored = score_listed(nse, past_issues(nse, max_age_hours=3))
    return analyses, an.meta, scored


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    analyses, meta, scored = run(args.record)
    if args.json:
        print(json.dumps(analyses, indent=1, default=str))
    else:
        print(format_report(analyses, meta, html_mode=False, scored=scored) or "No open, upcoming or just-closed IPOs.")


if __name__ == "__main__":
    main()
