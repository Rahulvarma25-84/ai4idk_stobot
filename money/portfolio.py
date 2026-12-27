"""
Portfolio store and valuation: mutual fund transactions (from CAS imports,
manual entries and SIP schedules), stock holdings (Groww import or manual),
daily snapshots, and the checks a money manager would raise.

Cash-flow convention for XIRR: money you pay in is negative, money you get
back (redemptions, dividends, today's value) is positive.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import sqlite3
from collections import deque
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

from swing.ledger import db_path

logger = logging.getLogger("money.portfolio")
STAMP_DUTY = 0.00005      # 0.005% on MF purchases (since July 2020)
XIRR_MIN_DAYS = 365       # annualised returns over shorter spans mislead; show absolute only
BUY_KINDS = {"BUY", "SIP", "SWITCH_IN", "OPENING"}
FREE_IN_KINDS = {"REINVEST", "BONUS", "GIFT_IN"}           # units in, no new money
SELL_KINDS = {"SELL", "SWITCH_OUT"}
FREE_OUT_KINDS = {"GIFT_OUT"}


# ── Storage ────────────────────────────────────────────────────────────────

def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE IF NOT EXISTS mf_txns (
            id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE,
            folio TEXT, code INTEGER NOT NULL, isin TEXT, scheme TEXT,
            date TEXT NOT NULL, kind TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0,
            units REAL NOT NULL DEFAULT 0, nav REAL, source TEXT NOT NULL, sip_id INTEGER,
            created_at TEXT);
        CREATE INDEX IF NOT EXISTS mf_txns_code ON mf_txns(code, date);
        CREATE TABLE IF NOT EXISTS mf_sips (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code INTEGER NOT NULL, scheme TEXT,
            folio TEXT, amount REAL NOT NULL, day INTEGER NOT NULL, start_date TEXT NOT NULL,
            end_date TEXT, active INTEGER NOT NULL DEFAULT 1, created_at TEXT);
        CREATE TABLE IF NOT EXISTS eq_holdings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, isin TEXT, name TEXT,
            qty REAL NOT NULL, avg_price REAL NOT NULL, source TEXT NOT NULL, updated_at TEXT,
            UNIQUE(symbol, source));
        CREATE TABLE IF NOT EXISTS pf_snapshots (
            date TEXT PRIMARY KEY, mf_invested REAL, mf_value REAL, eq_invested REAL, eq_value REAL);
        CREATE TABLE IF NOT EXISTS pf_settings (key TEXT PRIMARY KEY, value TEXT);
    """)
    return c


@contextmanager
def _db():
    c = _conn()
    try:
        with c:
            yield c
    finally:
        c.close()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def get_setting(key: str, default=None):
    with _db() as c:
        row = c.execute("SELECT value FROM pf_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value) -> None:
    with _db() as c:
        if value is None:
            c.execute("DELETE FROM pf_settings WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO pf_settings VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, str(value)))


# ── Mutual fund transactions ───────────────────────────────────────────────

def txn_uid(folio, code, d, kind, units, amount, extra: str = "") -> str:
    key = f"{folio}|{code}|{d}|{kind}|{round(float(units or 0), 3)}|{round(float(amount or 0), 2)}|{extra}"
    return hashlib.sha1(key.encode()).hexdigest()


def add_mf_txns(txns: Iterable[dict]) -> int:
    """Insert transactions, skipping exact duplicates. Returns rows added."""
    added = 0
    with _db() as c:
        for t in txns:
            uid = t.get("uid") or txn_uid(t.get("folio"), t["code"], t["date"], t["kind"],
                                          t.get("units"), t.get("amount"), t.get("source", ""))
            cur = c.execute(
                "INSERT OR IGNORE INTO mf_txns(uid, folio, code, isin, scheme, date, kind, amount, units, nav, "
                "source, sip_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, t.get("folio"), int(t["code"]), t.get("isin"), t.get("scheme"), str(t["date"]), t["kind"],
                 float(t.get("amount") or 0), float(t.get("units") or 0), t.get("nav"), t["source"],
                 t.get("sip_id"), _now()))
            added += cur.rowcount
    return added


def mf_txns(code: Optional[int] = None) -> List[dict]:
    with _db() as c:
        q = "SELECT * FROM mf_txns" + (" WHERE code=?" if code else "") + " ORDER BY date, id"
        return [dict(r) for r in c.execute(q, (code,) if code else ())]


def delete_mf_txn(txn_id: int) -> bool:
    with _db() as c:
        return c.execute("DELETE FROM mf_txns WHERE id=?", (txn_id,)).rowcount > 0


def add_lumpsum(code: int, scheme: str, d: date, amount: float, nav_value: Optional[float] = None,
                folio: Optional[str] = None, sell: bool = False) -> dict:
    """Record a one-off purchase or redemption. NAV is looked up if not given."""
    nav_date = d
    if nav_value is None:
        from money.nav import nav_on_or_after
        found = nav_on_or_after(d, [code]).get(int(code))
        if not found:
            raise ValueError(f"no NAV published for scheme {code} on or after {d}")
        nav_value, nav_date = found
    units = amount * (1 if sell else (1 - STAMP_DUTY)) / nav_value
    t = {"folio": folio, "code": code, "scheme": scheme, "date": nav_date.isoformat(),
         "kind": "SELL" if sell else "BUY", "amount": amount, "units": -units if sell else units,
         "nav": nav_value, "source": "manual"}
    t["uid"] = txn_uid(folio, code, t["date"], t["kind"], t["units"], amount, f"manual-{_now()}")
    add_mf_txns([t])
    return t


# ── SIPs ───────────────────────────────────────────────────────────────────

def sip_due_dates(start: date, day: int, until: date, end: Optional[date] = None) -> List[date]:
    """Monthly due dates on `day` (clamped to month end) from start to until/end."""
    last = min(until, end) if end else until
    out, y, m = [], start.year, start.month
    while True:
        due = date(y, m, min(day, calendar.monthrange(y, m)[1]))
        if due > last:
            break
        if due >= start:
            out.append(due)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def next_sip_date(sip: dict, today: Optional[date] = None) -> Optional[date]:
    today = today or date.today()
    end = date.fromisoformat(sip["end_date"]) if sip.get("end_date") else None
    start = max(date.fromisoformat(sip["start_date"]), today)
    dues = sip_due_dates(start, int(sip["day"]), start + timedelta(days=62), end)
    return dues[0] if dues else None


def add_sip(code: int, scheme: str, amount: float, day: int, start: date,
            end: Optional[date] = None, folio: Optional[str] = None) -> int:
    if not (1 <= day <= 31) or amount <= 0:
        raise ValueError("day must be 1-31 and amount positive")
    with _db() as c:
        cur = c.execute("INSERT INTO mf_sips(code, scheme, folio, amount, day, start_date, end_date, active, created_at) "
                        "VALUES(?,?,?,?,?,?,?,1,?)", (int(code), scheme, folio, float(amount), int(day),
                                                      start.isoformat(), end.isoformat() if end else None, _now()))
        return cur.lastrowid


def sips(active_only: bool = False) -> List[dict]:
    with _db() as c:
        q = "SELECT * FROM mf_sips" + (" WHERE active=1" if active_only else "") + " ORDER BY day, id"
        return [dict(r) for r in c.execute(q)]


def stop_sip(sip_id: int, end: Optional[date] = None) -> bool:
    end = end or date.today()
    with _db() as c:
        return c.execute("UPDATE mf_sips SET active=0, end_date=? WHERE id=?",
                         (end.isoformat(), sip_id)).rowcount > 0


def delete_sip(sip_id: int, remove_installments: bool = True) -> bool:
    with _db() as c:
        if remove_installments:
            c.execute("DELETE FROM mf_txns WHERE sip_id=? AND source='sip-auto'", (sip_id,))
        return c.execute("DELETE FROM mf_sips WHERE id=?", (sip_id,)).rowcount > 0


def _cas_end(txns: List[dict]) -> Optional[date]:
    """Statement end date of the latest CAS import that covered this scheme."""
    if not any(t["source"] == "cas" for t in txns):
        return None
    v = get_setting("cas_statement_to")
    return date.fromisoformat(v) if v else None


def missed_sips(today: Optional[date] = None) -> List[dict]:
    """SIP due dates inside the imported CAS period with no matching purchase
    (bounced mandate, paused SIP, or wrong day entered)."""
    today = today or date.today()
    out = []
    for sip in sips():
        txns = mf_txns(sip["code"])
        cas_end = _cas_end(txns)
        if not cas_end:
            continue
        end = date.fromisoformat(sip["end_date"]) if sip.get("end_date") else None
        for due in sip_due_dates(date.fromisoformat(sip["start_date"]), sip["day"], min(today, cas_end), end):
            if due >= cas_end - timedelta(days=7):
                break  # allotment may land after the statement date
            if not _covered(due, sip, txns):
                out.append({"sip_id": sip["id"], "scheme": sip["scheme"], "due": due.isoformat(), "amount": sip["amount"]})
    return out


def _covered(due: date, sip: dict, txns: List[dict]) -> bool:
    """A due date is covered by this SIP's own installment, or by an imported
    (CAS/manual) purchase of about the same amount within a week."""
    for t in txns:
        td = date.fromisoformat(t["date"])
        if t.get("sip_id") == sip["id"] and abs((td - due).days) <= 7:
            return True
        if (t["source"] != "sip-auto" and t["kind"] in ("SIP", "BUY") and abs((td - due).days) <= 7
                and abs(t["amount"] - sip["amount"]) <= 0.03 * sip["amount"]):
            return True
    return False


def generate_sip_installments(today: Optional[date] = None, max_dates: int = 60, nav_lookup=None) -> List[dict]:
    """Record each due SIP installment once its NAV is published.

    Installments are estimates (amount less stamp duty, at the due date's NAV
    or the next business day's) until a CAS import replaces them with the
    registrar's actual allotments."""
    from money.nav import nav_on_or_after
    nav_lookup = nav_lookup or nav_on_or_after
    today = today or date.today()
    todo: Dict[date, List[dict]] = {}
    for sip in sips():
        end = date.fromisoformat(sip["end_date"]) if sip.get("end_date") else None
        existing = mf_txns(sip["code"])
        cas_end = _cas_end(existing)
        for due in sip_due_dates(date.fromisoformat(sip["start_date"]), sip["day"], today, end):
            if cas_end and due <= cas_end:
                continue  # the registrar's statement covers this date: no estimate (see missed_sips)
            if not _covered(due, sip, existing):
                todo.setdefault(due, []).append(sip)
    created = []
    for due in sorted(todo)[:max_dates]:
        navs = nav_lookup(due, [s["code"] for s in todo[due]])
        new = []
        for sip in todo[due]:
            hit = navs.get(int(sip["code"]))
            if not hit:
                continue  # NAV not published yet: next run picks it up
            nav_value, nav_date = hit
            units = sip["amount"] * (1 - STAMP_DUTY) / nav_value
            new.append({"folio": sip.get("folio"), "code": sip["code"], "scheme": sip["scheme"],
                        "date": nav_date.isoformat(), "kind": "SIP", "amount": sip["amount"], "units": units,
                        "nav": nav_value, "source": "sip-auto", "sip_id": sip["id"],
                        "uid": f"sip-{sip['id']}-{due.isoformat()}"})
        add_mf_txns(new)
        created += new
    return created


# ── Stocks ─────────────────────────────────────────────────────────────────

def set_stock_holdings(rows: List[dict], source: str) -> int:
    """Replace every holding from `source` (an export is a full snapshot)."""
    with _db() as c:
        c.execute("DELETE FROM eq_holdings WHERE source=?", (source,))
        for r in rows:
            c.execute("INSERT INTO eq_holdings(symbol, isin, name, qty, avg_price, source, updated_at) "
                      "VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol, source) DO UPDATE SET "
                      "qty=qty+excluded.qty, avg_price=(avg_price*qty+excluded.avg_price*excluded.qty)/(qty+excluded.qty)",
                      (r["symbol"].upper(), r.get("isin"), r.get("name"), float(r["qty"]), float(r["avg_price"]),
                       source, _now()))
    return len(rows)


def upsert_stock(symbol: str, qty: float, avg_price: float, name: Optional[str] = None,
                 isin: Optional[str] = None) -> None:
    with _db() as c:
        c.execute("INSERT INTO eq_holdings(symbol, isin, name, qty, avg_price, source, updated_at) "
                  "VALUES(?,?,?,?,?,'manual',?) ON CONFLICT(symbol, source) DO UPDATE SET "
                  "qty=excluded.qty, avg_price=excluded.avg_price, updated_at=excluded.updated_at",
                  (symbol.upper(), isin, name, float(qty), float(avg_price), _now()))


def delete_stock(holding_id: int) -> bool:
    with _db() as c:
        return c.execute("DELETE FROM eq_holdings WHERE id=?", (holding_id,)).rowcount > 0


def stock_holdings() -> List[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM eq_holdings ORDER BY symbol")]


def stock_quotes(symbols: Iterable[str]) -> Dict[str, dict]:
    """Last two daily closes per NSE symbol: the swing price cache first,
    Yahoo for anything outside the scanner's universe."""
    from swing.data import CACHE_DIR
    symbols = sorted({s.upper() for s in symbols})
    out: Dict[str, dict] = {}
    if not symbols:
        return out
    path = CACHE_DIR / "prices.parquet"
    if path.exists():
        df = pd.read_parquet(path, columns=["ticker", "date", "close"],
                             filters=[("ticker", "in", [f"{s}.NS" for s in symbols])])
        for t, g in df.sort_values("date").groupby("ticker"):
            g = g.tail(2)
            out[t[:-3]] = {"close": float(g["close"].iloc[-1]), "date": g["date"].iloc[-1].strftime("%Y-%m-%d"),
                           "prev": float(g["close"].iloc[0]) if len(g) > 1 else None}
    stale = date.today() - timedelta(days=5)
    missing = [s for s in symbols if s not in out or out[s]["date"] < stale.isoformat()]
    if missing:
        import yfinance as yf
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        try:
            raw = yf.download([f"{s}.NS" for s in missing], period="10d", auto_adjust=True,
                              progress=False, group_by="ticker", threads=True)
            for s in missing:
                try:
                    closes = (raw[f"{s}.NS"]["Close"] if len(missing) > 1 else raw["Close"]).dropna()
                    if hasattr(closes, "columns"):
                        closes = closes.iloc[:, 0]
                    if len(closes):
                        out[s] = {"close": float(closes.iloc[-1]), "date": closes.index[-1].strftime("%Y-%m-%d"),
                                  "prev": float(closes.iloc[-2]) if len(closes) > 1 else None}
                except KeyError:
                    pass
        except Exception as e:
            logger.warning(f"Yahoo quotes failed: {e}")
    return out


# ── Returns ────────────────────────────────────────────────────────────────

def xirr(flows: List[Tuple[date, float]]) -> Optional[float]:
    """Annualised money-weighted return, or None when it would mislead
    (no outflow/inflow pair, or under a year between first and last flow)."""
    flows = [(d, a) for d, a in flows if abs(a) > 1e-9]
    if not flows or not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    d0 = min(d for d, _ in flows)
    if (max(d for d, _ in flows) - d0).days < XIRR_MIN_DAYS:
        return None
    yrs = [((d - d0).days / 365.0, a) for d, a in flows]
    npv = lambda r: sum(a / (1 + r) ** t for t, a in yrs)
    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return (lo + hi) / 2


def position(txns: List[dict]) -> dict:
    """FIFO units and cost basis plus cash flows for one scheme."""
    lots, realised, flows, approx = deque(), 0.0, [], False
    for t in sorted(txns, key=lambda x: (x["date"], x["id"] if "id" in x else 0)):
        d, kind, amt, units = date.fromisoformat(t["date"]), t["kind"], abs(t["amount"]), abs(t["units"])
        if kind == "OPENING":
            approx = True  # summary statement: cost known, purchase dates not
        if kind in BUY_KINDS and units:
            lots.append([units, amt / units])
            flows.append((d, -amt))
        elif kind in FREE_IN_KINDS and units:
            lots.append([units, 0.0])
        elif kind in SELL_KINDS | FREE_OUT_KINDS and units:
            cost, left = 0.0, units
            while left > 1e-9 and lots:
                take = min(left, lots[0][0])
                cost += take * lots[0][1]
                lots[0][0] -= take
                left -= take
                if lots[0][0] <= 1e-9:
                    lots.popleft()
            if kind in SELL_KINDS:
                realised += amt - cost
                flows.append((d, amt))
        elif kind == "DIVIDEND":
            flows.append((d, amt))
            realised += amt
        elif kind == "TAX":
            flows.append((d, -amt))
    units = sum(u for u, _ in lots)
    return {"units": units, "invested": sum(u * c for u, c in lots), "realised": realised,
            "flows": flows, "approx_dates": approx}


# ── Summary ────────────────────────────────────────────────────────────────

def summary(navs: Optional[pd.DataFrame] = None, quotes: Optional[Dict[str, dict]] = None,
            today: Optional[date] = None) -> dict:
    today = today or date.today()
    txns = mf_txns()
    if navs is None and txns:
        from money.nav import latest_navs
        navs = latest_navs()
    nav_map = {} if navs is None else {int(r.code): r for r in navs.itertuples()}
    sip_list = sips()
    sip_by_code: Dict[int, float] = {}
    for s in sip_list:
        if s["active"]:
            sip_by_code[s["code"]] = sip_by_code.get(s["code"], 0) + s["amount"]

    # Mutual funds
    by_code: Dict[int, List[dict]] = {}
    for t in txns:
        by_code.setdefault(int(t["code"]), []).append(t)
    mf_rows, all_flows, mf_approx = [], [], False
    for code, ts in by_code.items():
        pos = position(ts)
        n = nav_map.get(code)
        if pos["units"] < 1e-6 and not pos["realised"]:
            continue
        nav_value = float(n.nav) if n is not None else (ts[-1].get("nav") or 0)
        value = pos["units"] * nav_value
        flows = pos["flows"] + ([(today, value)] if value > 0 else [])
        all_flows += flows
        mf_approx |= pos["approx_dates"]
        estimated = any(t["source"] == "sip-auto" for t in ts)
        mf_rows.append({
            "code": code, "scheme": (n.name if n is not None else ts[-1]["scheme"]),
            "category": n.category if n is not None else "", "asset_class": n.asset_class if n is not None else "Other",
            "units": round(pos["units"], 4), "nav": nav_value,
            "nav_date": n.nav_date.strftime("%Y-%m-%d") if n is not None else None,
            "invested": round(pos["invested"], 2), "value": round(value, 2),
            "gain": round(value - pos["invested"], 2),
            "gain_pct": round((value / pos["invested"] - 1) * 100, 2) if pos["invested"] else None,
            "realised": round(pos["realised"], 2),
            "xirr": None if pos["approx_dates"] else _pct(xirr(flows)),
            "sip_amount": sip_by_code.get(code, 0), "estimated": estimated,
            "folios": sorted({t["folio"] for t in ts if t.get("folio")})})
    mf_rows = [r for r in mf_rows if r["units"] > 1e-6]
    mf_rows.sort(key=lambda r: -r["value"])

    # Stocks
    holds = stock_holdings()
    if quotes is None:
        quotes = stock_quotes(h["symbol"] for h in holds)
    sectors = _sectors()
    eq_rows = []
    for h in holds:
        q = quotes.get(h["symbol"].upper(), {})
        ltp = q.get("close")
        invested = h["qty"] * h["avg_price"]
        value = h["qty"] * ltp if ltp else None
        eq_rows.append({
            "id": h["id"], "symbol": h["symbol"], "name": h.get("name") or h["symbol"], "source": h["source"],
            "sector": sectors.get(h["symbol"].upper(), "Unknown"), "qty": h["qty"], "avg_price": h["avg_price"],
            "ltp": ltp, "price_date": q.get("date"), "invested": round(invested, 2),
            "value": round(value, 2) if value is not None else None,
            "gain": round(value - invested, 2) if value is not None else None,
            "gain_pct": round((value / invested - 1) * 100, 2) if value and invested else None,
            "day_change": round(h["qty"] * (ltp - q["prev"]), 2) if ltp and q.get("prev") else None})
    eq_rows.sort(key=lambda r: -(r["value"] or 0))

    mf_inv, mf_val = sum(r["invested"] for r in mf_rows), sum(r["value"] for r in mf_rows)
    eq_inv = sum(r["invested"] for r in eq_rows)
    eq_val = sum(r["value"] if r["value"] is not None else r["invested"] for r in eq_rows)
    total_inv, total_val = mf_inv + eq_inv, mf_val + eq_val

    alloc: Dict[str, float] = {}
    for r in mf_rows:
        alloc[r["asset_class"]] = alloc.get(r["asset_class"], 0) + r["value"]
    if eq_val:
        alloc["Equity"] = alloc.get("Equity", 0) + eq_val
    alloc_pct = {k: round(v / total_val * 100, 1) for k, v in sorted(alloc.items(), key=lambda x: -x[1])} if total_val else {}

    upcoming = []
    for s in sip_list:
        if s["active"]:
            nd = next_sip_date(s, today)
            if nd:
                upcoming.append({"id": s["id"], "scheme": s["scheme"], "amount": s["amount"], "date": nd.isoformat()})
    upcoming.sort(key=lambda x: x["date"])

    prev = previous_snapshot(today)
    day_change = None
    if prev:
        prev_val = (prev["mf_value"] or 0) + (prev["eq_value"] or 0)
        prev_inv = (prev["mf_invested"] or 0) + (prev["eq_invested"] or 0)
        day_change = round((total_val - prev_val) - (total_inv - prev_inv), 2)  # ignore new money

    out = {
        "asof": today.isoformat(),
        "totals": {"invested": round(total_inv, 2), "value": round(total_val, 2),
                   "gain": round(total_val - total_inv, 2),
                   "gain_pct": round((total_val / total_inv - 1) * 100, 2) if total_inv else None,
                   "day_change": day_change, "since": prev["date"] if prev else None},
        "mf": {"holdings": mf_rows, "invested": round(mf_inv, 2), "value": round(mf_val, 2),
               "xirr": None if mf_approx else _pct(xirr(all_flows)),
               "has_estimates": any(r["estimated"] for r in mf_rows)},
        "stocks": {"holdings": eq_rows, "invested": round(eq_inv, 2), "value": round(eq_val, 2)},
        "allocation": alloc_pct,
        "sips": [dict(s, next_date=next((u["date"] for u in upcoming if u["id"] == s["id"]), None))
                 for s in sip_list],
        "monthly_sip_total": round(sum(s["amount"] for s in sip_list if s["active"]), 2),
        "upcoming_sips": upcoming,
        "target_equity_pct": _float(get_setting("target_equity_pct")),
        "missed_sips": missed_sips(today),
    }
    out["checks"] = checks(out)
    return out


def _pct(x: Optional[float]) -> Optional[float]:
    return round(x * 100, 2) if x is not None else None


def _float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _sectors() -> Dict[str, str]:
    from swing.data import ROOT
    try:
        u = pd.read_csv(ROOT / "data" / "universe.csv", usecols=["symbol", "industry"])
        return dict(zip(u["symbol"].str.upper(), u["industry"]))
    except Exception:
        return {}


def checks(s: dict) -> List[dict]:
    """Plain-language flags. Each states a fact and why it matters; none is a buy/sell call."""
    out = []
    total = s["totals"]["value"]
    if not total:
        return out
    for r in s["stocks"]["holdings"]:
        w = (r["value"] or r["invested"]) / total * 100
        if w > 15:
            out.append({"level": "warn", "text": f"{r['symbol']} is {w:.0f}% of your portfolio. "
                        f"A single stock above ~15% means one bad result can dent your whole plan."})
        if r["gain_pct"] is not None and r["gain_pct"] <= -25:
            out.append({"level": "info", "text": f"{r['symbol']} is {abs(r['gain_pct']):.0f}% below your average price. "
                        f"Worth re-checking why you hold it (not a sell signal by itself)."})
    eq_val = s["stocks"]["value"]
    if eq_val:
        by_sector: Dict[str, float] = {}
        for r in s["stocks"]["holdings"]:
            by_sector[r["sector"]] = by_sector.get(r["sector"], 0) + (r["value"] or r["invested"])
        for sec, v in by_sector.items():
            if sec != "Unknown" and v / eq_val > 0.4 and len(s["stocks"]["holdings"]) >= 3:
                out.append({"level": "warn", "text": f"{v / eq_val * 100:.0f}% of your stocks are in {sec}."})
    cats: Dict[str, List[str]] = {}
    for r in s["mf"]["holdings"]:
        if "regular" in r["scheme"].lower():
            out.append({"level": "info", "text": f"{_short(r['scheme'])} is a Regular plan. Regular plans pay a "
                        f"distributor commission through a higher expense ratio; the Direct plan of the same fund doesn't."})
        if r["category"]:
            cats.setdefault(r["category"], []).append(_short(r["scheme"]))
    for cat, names in cats.items():
        if len(names) >= 2 and "index" not in cat.lower():
            out.append({"level": "info", "text": f"{len(names)} funds in the same category ({cat.split(' - ')[-1]}): "
                        f"{', '.join(names)}. They likely hold many of the same stocks."})
    target = s.get("target_equity_pct")
    if target is not None:
        eq_pct = s["allocation"].get("Equity", 0)
        if abs(eq_pct - target) >= 5:
            out.append({"level": "warn", "text": f"Equity is {eq_pct:.0f}% of your portfolio vs your {target:.0f}% target. "
                        f"Rebalance with new SIP money first: it avoids selling and capital-gains tax."})
    missed = s.get("missed_sips") or []
    if missed:
        recent = missed[-3:]
        out.append({"level": "warn", "text": f"{len(missed)} SIP installment(s) not found in your CAS statement, latest: "
                    + ", ".join(f"{_short(m['scheme'])} due {m['due']}" for m in recent)
                    + ". Check the bank mandate (or the SIP day you entered)."})
    if s["mf"].get("has_estimates"):
        out.append({"level": "muted", "text": "Some SIP installments are estimates (NAV of the due date). "
                    "Import a fresh CAS statement to replace them with the actual allotments."})
    return out


def _short(name: str) -> str:
    return name.split(" - ")[0].strip()


# ── Telegram brief ─────────────────────────────────────────────────────────

def _inr(x) -> str:
    return "—" if x is None else ("−" if x < 0 else "") + f"₹{abs(x):,.0f}"


def _signed_inr(x) -> str:
    return "—" if x is None else ("+" if x > 0 else "") + _inr(x)


def format_brief(s: dict, new_installments: Optional[List[dict]] = None, days_ahead: int = 7) -> str:
    """HTML for Telegram; empty when there is no portfolio yet."""
    import html
    t = s["totals"]
    if not t["value"] and not s["sips"]:
        return ""
    L = [f"💼 <b>Portfolio</b> {_inr(t['value'])} · gain {_signed_inr(t['gain'])}"
         + (f" ({t['gain_pct']:+.1f}%)" if t["gain_pct"] is not None else "")]
    if t.get("day_change") is not None:
        L.append(f"Since {t['since']}: {_signed_inr(t['day_change'])}")
    parts = []
    if s["mf"]["holdings"]:
        navd = max((r["nav_date"] or "" for r in s["mf"]["holdings"]), default="")
        parts.append(f"Funds {_inr(s['mf']['value'])}" + (f" (XIRR {s['mf']['xirr']:.1f}%)" if s["mf"]["xirr"] is not None else "")
                     + (f", NAV {navd}" if navd else ""))
    if s["stocks"]["holdings"]:
        parts.append(f"Stocks {_inr(s['stocks']['value'])}")
    if parts:
        L.append(" · ".join(parts))
    if s["allocation"]:
        L.append("Allocation: " + " · ".join(f"{k} {v:.0f}%" for k, v in s["allocation"].items()))
    for m in new_installments or []:
        L.append(f"🧾 SIP recorded: {html.escape(_short(m['scheme']))} {_inr(m['amount'])} at NAV {m['nav']:.2f} ({m['date']})")
    horizon = (date.fromisoformat(s["asof"]) + timedelta(days=days_ahead)).isoformat()
    soon = [u for u in s["upcoming_sips"] if u["date"] <= horizon]
    if soon:
        L.append(f"📅 SIPs in the next {days_ahead} days ({_inr(sum(u['amount'] for u in soon))}, keep it in your bank): "
                 + ", ".join(f"{u['date'][5:]} {html.escape(_short(u['scheme']))} {_inr(u['amount'])}" for u in soon))
    for c in s["checks"]:
        if c["level"] == "warn":
            L.append(f"⚠️ {html.escape(c['text'])}")
    return "\n".join(L)


# ── Snapshots ──────────────────────────────────────────────────────────────

def save_snapshot(s: dict) -> None:
    with _db() as c:
        c.execute("INSERT INTO pf_snapshots VALUES(?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET "
                  "mf_invested=excluded.mf_invested, mf_value=excluded.mf_value, "
                  "eq_invested=excluded.eq_invested, eq_value=excluded.eq_value",
                  (s["asof"], s["mf"]["invested"], s["mf"]["value"], s["stocks"]["invested"], s["stocks"]["value"]))


def previous_snapshot(today: date) -> Optional[dict]:
    with _db() as c:
        r = c.execute("SELECT * FROM pf_snapshots WHERE date < ? ORDER BY date DESC LIMIT 1",
                      (today.isoformat(),)).fetchone()
    return dict(r) if r else None


def snapshots(limit: int = 400) -> List[dict]:
    with _db() as c:
        rows = c.execute("SELECT * FROM pf_snapshots ORDER BY date DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]
