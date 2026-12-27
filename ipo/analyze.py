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
from ipo.nse import NSE, NSEError, issue_kind, parse_band, parse_date, parse_lot, parse_subscription, parse_update_time, to_float
from swing.data import save_text
from swing.ledger import db_path

logger = logging.getLogger("ipo.analyze")
APPLY_P = 0.80        # validated decision threshold (see reports/ipo_backtest.md)
BOOK_LOCKS = "16:00"  # institutions can't bid after 4 pm on closing day, nor ever lower or withdraw a bid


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
    c.execute("""CREATE TABLE IF NOT EXISTS ipo_snapshots (
        symbol TEXT NOT NULL, taken_at TEXT NOT NULL, nse_time TEXT, segment TEXT, close_date TEXT,
        qib REAL, nii REAL, nii_big REAL, nii_small REAL, retail REAL, total REAL,
        PRIMARY KEY(symbol, taken_at))""")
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


def snapshot(nse: Optional[NSE] = None) -> int:
    """Store live subscription of every open issue. NSE keeps no history of partial bids, so
    this builds the data needed to learn how last-day demand really arrives."""
    nse, now, n = nse or NSE(), datetime.now(), 0
    for r in nse.current_issues():
        o, cl = parse_date(r.get("issueStartDate")), parse_date(r.get("issueEndDate"))
        if not r.get("symbol") or (o and o > now.date()) or (cl and cl < now.date()):
            continue
        seg = _segment(r)
        try:
            detail = nse.ipo_detail(r["symbol"], "EQ" if seg == "MAIN" else "SME")
        except NSEError as e:
            logger.warning(f"snapshot {r['symbol']}: {e}")
            continue
        sub = parse_subscription(detail)
        if not sub.get("total"):
            continue
        with _db() as c:
            c.execute("INSERT OR REPLACE INTO ipo_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (r["symbol"], now.isoformat(timespec="seconds"), parse_update_time(detail), seg, str(cl or ""),
                       *[sub.get(k) for k in ("qib", "nii", "nii_big", "nii_small", "retail", "total")]))
        n += 1
    return n


def _segment(row: dict) -> str:
    return "SME" if "sme" in str(row.get("series") or row.get("segment") or "").lower() else "MAIN"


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
        flagged = [r for r in done if (r["p_up"] or 0) >= APPLY_P]
        out.update(mae_pct=round(float(np.mean(err)) * 100, 1),
                   in_range_pct=round(float(np.mean(inside)) * 100, 1),
                   direction_right_pct=round(float(np.mean([(r["q50"] > 0) == (r["actual_gain"] > 0) for r in done])) * 100, 1),
                   flagged=len(flagged),
                   flagged_hit_pct=round(float(np.mean([r["actual_gain"] > 0 for r in flagged])) * 100, 1) if flagged else None,
                   flagged_avg_gain_pct=round(float(np.mean([r["actual_gain"] for r in flagged])) * 100, 1) if flagged else None)
    return out


# ── Analysis ───────────────────────────────────────────────────────────────

def book_locked(status: str, close_date: str, data_time: Optional[str]) -> bool:
    """True once institutional demand is final: bidding is over, or NSE's numbers are from 4 pm or later on closing day."""
    if status != "open":
        return status == "closed"
    return bool(data_time) and data_time[:10] == close_date and data_time[11:16] >= BOOK_LOCKS


def verdict(p_up: float, locked: bool) -> str:
    """strong / apply / toss-up / skip on final numbers. Before the book locks only a high reading
    means anything (about half of the IPOs that look weak early still list higher), so: apply or wait."""
    if locked:
        return M.tier(p_up)
    return M.tier(p_up) if p_up >= APPLY_P else "wait"


class Analyzer:
    def __init__(self, nse: Optional[NSE] = None):
        self.nse = nse or NSE()
        self.models, self.meta = M.load_models()
        self.data = load_dataset()
        self.main = M.mainboard(self.data)
        self.idx = M.nifty()
        X = M.features(self.main, self.main, self.idx)
        cols = ["l_qib", "l_nii", "l_retail", "l_size"]
        self._knn = X[cols]
        self._knn_mu, self._knn_sd = self._knn.mean(), self._knn.std().replace(0, 1)
        self._knn_cols = cols

    def mood(self, days: int = 60) -> dict:
        """How mainboard IPOs listed recently: the backdrop for issues with no bids yet."""
        r = self.main[self.main["listing_date"] >= pd.Timestamp(date.today() - timedelta(days=days))]["gain_open"]
        return {"days": days, "ipos": int(len(r)), "up_pct": round(float((r > 0).mean() * 100)) if len(r) else None,
                "median_pct": round(float(r.median() * 100), 1) if len(r) else None}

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
        a["data_time"] = parse_update_time(detail)
        sub = parse_subscription(detail)
        a["subscription"] = {k: round(v, 2) for k, v in sub.items() if not k.endswith("_offered") and k != "total_from_demand_graph"}
        price = a["issue_price"]
        if a["lot"] and price:
            a["lot_value"] = round(a["lot"] * price)
        offered = sub.get("total_offered")
        a["issue_size_cr"] = round(offered * price / 1e7, 1) if offered and price else None
        if a["status"] == "upcoming" or not sub.get("total"):
            # Size, price, market mood and how recent IPOs did were tested as a pre-bidding signal: no better than the average.
            a["notes"].append("No bids yet, so no call: before bidding opens nothing we tested predicts the listing."
                              + (f" Applying early gains nothing (allotment is a draw). The call comes on {pd.Timestamp(a['close_date']):%d %b}: "
                                 "what to apply for at 2:30 pm, approve or cancel just after 4 pm." if seg == "MAIN" and a["close_date"] else ""))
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
        P = M.predict(self.models, X, self.meta.get("interval_factor", 1.0)).iloc[0]
        est = {k: round(float(v), 4) for k, v in P.items()}
        a["estimate"] = est
        a["comparables"] = self.comparables(X.iloc[0])
        bt = next((b for b in self.meta["bucket_table"] if b["subscription"] == str(M.bucket([sub["total"]]).iloc[0])), None)
        a["base_rate"] = bt
        if a.get("lot_value"):
            a["if_allotted"] = {k: round(a["lot_value"] * est[k]) for k in ("q10", "q50", "q90")}
            if a.get("allotment_odds"):
                a["expected_per_application"] = round(a["allotment_odds"] * a["lot_value"] * est["q50"])
        a["book_locked"] = book_locked(a["status"], a["close_date"], a["data_time"])
        a["verdict"] = verdict(est["p_up"], a["book_locked"])
        a["tier_record"] = next((t for t in self.meta["oos"].get("tiers", []) if t["tier"] == a["verdict"]), None)
        if a["book_locked"] and bt and bt.get("n", 0) >= 8:
            if (bt["listed_above_issue_pct"] >= APPLY_P * 100) != (a["verdict"] in ("strong", "apply")):
                a["notes"].append(f"The rule of thumb disagrees ({bt['listed_above_issue_pct']:.0f}% of past IPOs subscribed "
                                  f"{bt['subscription']} listed above issue): treat this one as a closer call.")
        return a

    def current(self, closing_today: bool = False) -> List[dict]:
        """All open, upcoming and just-closed issues; closing_today=True keeps only those closing today."""
        today = date.today()
        bidding_over = datetime.now().hour >= 17  # bids close at 5 pm on the last day
        issues = []
        for r in self.nse.current_issues() + self.nse.upcoming_issues():
            seg = _segment(r)
            o, c = parse_date(r.get("issueStartDate")), parse_date(r.get("issueEndDate"))
            status = ("upcoming" if o and o > today else
                      "open" if c and (c > today or (c == today and not bidding_over)) else "closed")
            issues.append({"symbol": r.get("symbol"), "company": r.get("companyName"), "segment": seg,
                           "open_date": o, "close_date": c, "band": r.get("issuePrice"),
                           "issue_type": r.get("issueType"), "status": status})
        if closing_today:
            issues = [i for i in issues if i["close_date"] == today]
        # Closed in the last 10 days and not listed yet (from the past-issues list)
        seen = {i["symbol"] for i in issues}
        past = past_issues(self.nse, max_age_hours=3)
        if closing_today:
            past = past.iloc[0:0]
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
        order = {"open": 0, "upcoming": 1, "closed": 2}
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
        t = a.get("tier_record") or {}
        past = f" ({t['hit_pct']:.0f}% of {t['calls']} past calls like this did)" if t.get("calls") and a["book_locked"] else ""
        head = {"strong": "✅ Strong apply", "apply": "✅ Apply", "toss-up": "➖ Toss-up", "skip": "⛔ Skip",
                "wait": "⏳ Too early to call"}[a["verdict"]]
        if a["verdict"] == "wait":
            L.append(f"{head}: institutions bid mostly on the last afternoon. On today's numbers {est['p_up'] * 100:.0f}% chance "
                     f"above issue price; this usually rises.")
        else:
            L.append(f"{head}: {est['p_up'] * 100:.0f}% chance of listing above issue price{past} · "
                     f"expected {_pct(est['q50'])} (likely {_pct(est['q10'])} to {_pct(est['q90'])})")
        if a.get("if_allotted") and a["verdict"] != "wait":
            ia = a["if_allotted"]
            L.append(f"If allotted 1 lot: {_inr(ia['q50'])} (range {_inr(ia['q10'])} to {_inr(ia['q90'])}) · "
                     f"allotment odds {_odds(a.get('allotment_odds'))}"
                     + (f" · ≈{_inr(a['expected_per_application'])} per application" if a.get("expected_per_application") is not None else ""))
        br = a.get("base_rate") or {}
        if br.get("n") and a["verdict"] != "wait":
            L.append(f"Rule of thumb: past IPOs subscribed {br['subscription']} listed a median {br['median_gain_pct']:+.0f}%, "
                     f"{br['listed_above_issue_pct']:.0f}% above issue ({br['n']} IPOs)")
        if a.get("comparables") and a["verdict"] != "wait":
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


def format_report(analyses: List[dict], meta: dict, html_mode: bool = True, scored: Optional[List[dict]] = None,
                  mood: Optional[dict] = None) -> str:
    scored = [s for s in scored or [] if s.get("stage") == "final"]
    if not analyses and not scored:
        return ""
    b = (lambda s: f"<b>{s}</b>") if html_mode else str
    e = _e if html_mode else str
    ev, mood = meta.get("oos", {}), mood or meta.get("mood")
    L = [b("🆕 IPO watch")]
    if mood and mood.get("ipos"):
        L.append(f"Last {mood['days']} days: {mood['ipos']} mainboard listings, {mood['up_pct']}% opened above issue, median {mood['median_pct']:+.1f}%")
    if scored:
        L += ["", b("Listed")]
        for s in scored:
            L.append(f"{'✅' if s['actual_gain'] > 0 else '🔻'} {e(s['company'] or s['symbol'])} opened "
                     f"{_pct(s['actual_gain'], 1)} vs issue (estimate {_pct(s['q50'])}, likely {_pct(s['q10'])} to {_pct(s['q90'])})")
    for a in analyses:
        L += ["", format_ipo(a, html_mode)]
    if ev:
        t = next((x for x in ev.get("tiers", []) if x["tier"] == "strong"), {})
        line = (f"Tested on {ev.get('ipos')} past mainboard IPOs: 'strong apply' calls listed higher {t.get('hit_pct')}% of the time, "
                f"average {t.get('avg_gain_pct')}%. Typical error ±{ev.get('model', {}).get('mae_pct')} pts. Not investment advice.")
        L += ["", f"<i>{e(line)}</i>" if html_mode else line]
    return "\n".join(L)


def format_closing(analyses: List[dict], final: bool) -> str:
    """Telegram message for IPOs closing today: what to do, then the numbers."""
    main = [a for a in analyses if a.get("estimate")]
    other = [a for a in analyses if not a.get("estimate")]
    good = [a for a in main if a["verdict"] in ("strong", "apply")]
    names = lambda xs: ", ".join(f"<b>{_e(a['symbol'])}</b>" for a in xs)
    if final:
        L = ["🔔 <b>Final IPO call</b> (institutional bids are locked)", ""]
        rest = [a for a in main if a not in good]
        stale = [a for a in main if not a["book_locked"]]
        if good:
            L.append(f"✅ <b>Approve the UPI mandate before 5 pm</b>: {names(good)}")
        for v, txt in (("toss-up", "➖ Toss-up, approve only if you accept a coin-flip"), ("skip", "⛔ Cancel, or let the mandate expire"),
                       ("wait", "⏳ No reliable call, better to skip")):
            xs = [a for a in rest if a["verdict"] == v]
            if xs:
                L.append(f"{txt}: {names(xs)}")
        if stale:
            L.append(f"<i>NSE's numbers for {names(stale)} are from {_e((stale[0].get('data_time') or 'an unknown time')[11:16] or '?')}, "
                     f"before the 4 pm lock.</i>")
    else:
        L = ["⏰ <b>IPOs closing today</b>", ""]
        if good:
            L.append(f"✅ <b>Apply now and approve the mandate</b>: {names(good)}")
        rest = [a for a in main if a not in good]
        if rest:
            L.append(f"⏳ <b>Apply before 3:45 pm but don't approve the UPI mandate yet</b>: {names(rest)}")
            L.append("The final call comes soon after 4 pm, when institutional bids lock. Approve or cancel then, before 5 pm.")
    if other:
        L.append(f"No model for: {names(other)} (see below)")
    for a in good + [a for a in main if a not in good] + other:
        L += ["", format_ipo(a)]
    return "\n".join(L)


LATEST = M.CACHE_DIR / "ipo" / "latest.json"


def load_latest() -> Optional[dict]:
    return json.loads(LATEST.read_text(encoding="utf-8")) if LATEST.exists() else None


def closing_today() -> List[dict]:
    """Fresh analysis of the issues closing today (used by the 2:30 pm and 4 pm alerts)."""
    return Analyzer().current(closing_today=True)


def record_all(analyses: List[dict], stage: str) -> None:
    for a in analyses:
        if a.get("estimate"):
            record_prediction(a, stage)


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
    save_text(LATEST, json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"),
                                  "analyses": analyses, "mood": an.mood()}, default=str), optional=True)
    scored = []
    if record:
        for a in analyses:
            if a.get("estimate") and a["status"] == "closed":
                record_prediction(a, "final")
        scored = score_listed(nse, past_issues(nse, max_age_hours=3))
    return analyses, dict(an.meta, mood=an.mood()), scored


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
