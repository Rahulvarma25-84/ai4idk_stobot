"""
Importers:
  * stock holdings exported from Groww (Stocks > Holdings > Download), or any
    broker CSV/XLSX with name/ISIN/symbol, quantity and average-price columns
  * mutual funds from a CAMS/KFintech Consolidated Account Statement (CAS) PDF
    (detailed, "since inception" gives full history and accurate returns)

Files are parsed locally; nothing is uploaded anywhere.
"""

from __future__ import annotations

import io
import logging
import re
import time
from datetime import date
from pathlib import Path
from typing import List, Optional, Tuple, Union

import pandas as pd

from money import portfolio as pf
from swing.data import CACHE_DIR, ROOT

logger = logging.getLogger("money.importers")
EQ_LIST = CACHE_DIR / "money" / "nse_equity_list.parquet"

NAME_COLS = ["stock name", "company name", "security name", "scrip name", "name", "company", "stock"]
SYMBOL_COLS = ["symbol", "trading symbol", "tradingsymbol", "instrument", "scrip", "nse symbol", "ticker"]
ISIN_COLS = ["isin", "isin code", "isin number"]
QTY_COLS = ["quantity", "qty", "qty.", "quantity available", "available quantity", "net qty",
            "total quantity", "shares", "holding quantity", "free quantity"]
AVG_COLS = ["average buy price", "avg. buy price", "average price", "avg price", "avg. price", "avg. cost",
            "avg cost", "average cost", "average cost price", "buy average", "buy avg", "avg buy price",
            "buy price", "average buy price (rs)", "avg. buy price (₹)", "average buy price (₹)"]


# ── NSE symbol lookup ──────────────────────────────────────────────────────

def _norm_name(s) -> str:
    s = str(s or "").lower().replace("&", " and ")
    s = re.sub(r"\b(limited|ltd|the|india|co|company|corporation|corp|inc)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def equity_list() -> pd.DataFrame:
    """symbol, name, isin for every NSE (incl. SME) listing; refreshed weekly."""
    if EQ_LIST.exists() and time.time() - EQ_LIST.stat().st_mtime < 7 * 86400:
        return pd.read_parquet(EQ_LIST)
    frames = []
    u = pd.read_csv(ROOT / "data" / "universe.csv", usecols=["symbol", "company", "isin"])
    frames.append(u.rename(columns={"company": "name"}))
    try:
        from ipo.nse import NSE
        nse = NSE()
        for path in ("/content/equities/EQUITY_L.csv", "/emerge/corporates/content/SME_EQUITY_L.csv"):
            df = nse.csv(path)
            cols = {c.upper().replace(" ", "_"): c for c in df.columns}
            frames.append(pd.DataFrame({"symbol": df[cols["SYMBOL"]],
                                        "name": df[cols.get("NAME_OF_COMPANY")],
                                        "isin": df[cols.get("ISIN_NUMBER")]}))
    except Exception as e:
        logger.warning(f"NSE equity list unavailable ({e}); matching against the scanner universe only")
    out = pd.concat(frames, ignore_index=True)
    for c in out.columns:
        out[c] = out[c].astype(str).str.strip()
    out = out.drop_duplicates("isin", keep="last")
    if len(frames) > 1:
        EQ_LIST.parent.mkdir(parents=True, exist_ok=True)
        out.to_parquet(EQ_LIST, index=False)
    return out


def resolve_symbol(isin: Optional[str], symbol: Optional[str], name: Optional[str],
                   eq: pd.DataFrame) -> Optional[Tuple[str, str]]:
    """(symbol, isin) for a holding, matching by ISIN, then symbol, then name."""
    isin = str(isin or "").strip().upper()
    if isin and isin != "NAN":
        hit = eq[eq["isin"].str.upper() == isin]
        if len(hit):
            return hit["symbol"].iloc[0], isin
    sym = re.sub(r"[-.](EQ|BE|NS|BSE|NSE)$", "", str(symbol or "").strip().upper())
    if sym and sym != "NAN":
        hit = eq[eq["symbol"].str.upper() == sym]
        if len(hit):
            return hit["symbol"].iloc[0], hit["isin"].iloc[0]
    key = _norm_name(name)
    if key:
        names = eq["name"].map(_norm_name)
        hit = eq[names == key]
        if len(hit) == 1:
            return hit["symbol"].iloc[0], hit["isin"].iloc[0]
    return None


# ── Broker holdings (Groww and others) ─────────────────────────────────────

def _find(cols: List[str], options: List[str]) -> Optional[int]:
    for opt in options:
        for i, c in enumerate(cols):
            if c == opt:
                return i
    for opt in options:  # looser: header starts with the option ("Quantity (Nos)")
        for i, c in enumerate(cols):
            if c.startswith(opt):
                return i
    return None


def _num(x) -> Optional[float]:
    try:
        v = float(str(x).replace(",", "").replace("₹", "").strip())
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def read_table(data: bytes, filename: str) -> pd.DataFrame:
    """Raw cells (no header) from CSV or Excel."""
    if filename.lower().endswith((".xlsx", ".xls")):
        sheets = pd.read_excel(io.BytesIO(data), header=None, sheet_name=None)
        # the holdings sheet is the one with an ISIN or quantity header
        for df in sheets.values():
            text = df.astype(str).apply(lambda col: col.str.lower()).values.ravel()
            if any("isin" in t or "quantity" in t or "qty" in t for t in text):
                return df
        return next(iter(sheets.values()))
    text = data.decode("utf-8-sig", errors="replace")
    return pd.read_csv(io.StringIO(text), header=None, sep=None, engine="python", dtype=str)


def parse_holdings(data: bytes, filename: str) -> Tuple[List[dict], List[str]]:
    """Return (holdings, problems). Finds the header row wherever it is
    (Groww puts account details above the table)."""
    raw = read_table(data, filename)
    header_row, idx = None, {}
    for i in range(min(len(raw), 40)):
        cols = [str(c).strip().lower() for c in raw.iloc[i].tolist()]
        q, a = _find(cols, QTY_COLS), _find(cols, AVG_COLS)
        ident = [_find(cols, ISIN_COLS), _find(cols, SYMBOL_COLS), _find(cols, NAME_COLS)]
        if q is not None and a is not None and any(x is not None for x in ident):
            header_row, idx = i, {"qty": q, "avg": a, "isin": ident[0], "symbol": ident[1], "name": ident[2]}
            break
    if header_row is None:
        return [], ["Couldn't find a header row with quantity and average price columns."]
    eq = equity_list()
    out, problems = [], []
    for _, row in raw.iloc[header_row + 1:].iterrows():
        cells = row.tolist()
        get = lambda k: cells[idx[k]] if idx.get(k) is not None and idx[k] < len(cells) else None
        qty, avg = _num(get("qty")), _num(get("avg"))
        label = get("name") or get("symbol") or get("isin")
        if qty is None or avg is None:
            if all(pd.isna(c) or str(c).strip() == "" for c in cells):
                if out:
                    break  # blank line after the table: summary rows follow
            continue
        if qty <= 0:
            continue
        hit = resolve_symbol(get("isin"), get("symbol"), get("name"), eq)
        if not hit:
            problems.append(f"Couldn't match '{label}' to an NSE symbol; add it by hand.")
            continue
        sym, isin = hit
        out.append({"symbol": sym, "isin": isin, "name": str(get("name") or sym), "qty": qty, "avg_price": avg})
    return out, problems


def import_holdings(data: bytes, filename: str, source: str = "groww") -> dict:
    rows, problems = parse_holdings(data, filename)
    if rows:
        pf.set_stock_holdings(rows, source)
    return {"imported": len(rows), "problems": problems, "symbols": [r["symbol"] for r in rows]}


# ── CAS PDF (CAMS / KFintech) ──────────────────────────────────────────────

CAS_KIND = {
    "PURCHASE": "BUY", "PURCHASE_SIP": "SIP", "REDEMPTION": "SELL",
    "SWITCH_IN": "SWITCH_IN", "SWITCH_IN_MERGER": "SWITCH_IN",
    "SWITCH_OUT": "SWITCH_OUT", "SWITCH_OUT_MERGER": "SWITCH_OUT",
    "DIVIDEND_REINVEST": "REINVEST", "DIVIDEND_PAYOUT": "DIVIDEND", "BONUS": "BONUS",
    "GIFT_IN": "GIFT_IN", "TRANSMISSION_IN": "GIFT_IN", "GIFT_OUT": "GIFT_OUT", "TRANSMISSION_OUT": "GIFT_OUT",
    "STAMP_DUTY_TAX": "TAX", "STT_TAX": "TAX", "TDS_TAX": "TAX",
}


def _d(x) -> str:
    return x.isoformat() if isinstance(x, date) else str(x)[:10]


def cas_to_txns(cas: dict, isin_to_code: dict) -> Tuple[List[dict], List[str], Optional[str]]:
    """Map casparser's output (as a dict) to mf_txns rows.
    Returns (txns, problems, statement_end)."""
    txns, problems = [], []
    period = cas.get("statement_period") or {}
    end = period.get("to")
    end_iso = None
    if end:
        try:
            end_iso = pd.to_datetime(end, dayfirst=True).date().isoformat()
        except (ValueError, TypeError):
            pass
    for folio in cas.get("folios") or []:
        for sch in folio.get("schemes") or []:
            code = sch.get("amfi")
            code = int(code) if code and str(code).isdigit() else isin_to_code.get(str(sch.get("isin") or "").upper())
            if not code:
                problems.append(f"No AMFI code for {sch.get('scheme')}; skipped.")
                continue
            base = {"folio": folio.get("folio"), "code": code, "isin": sch.get("isin"), "scheme": sch.get("scheme"),
                    "source": "cas"}
            rows = sch.get("transactions") or []
            if not rows and float(sch.get("close") or 0) > 0:
                # summary statement: holdings and cost only
                val = sch.get("valuation") or {}
                cost = val.get("cost") or val.get("value")
                txns.append(dict(base, date=_d(val.get("date") or end_iso), kind="OPENING",
                                 amount=float(cost or 0), units=float(sch["close"]), nav=None))
                continue
            for t in rows:
                ttype = str(t.get("type") or "").upper().split(".")[-1]
                kind = CAS_KIND.get(ttype)
                units, amount = float(t.get("units") or 0), float(t.get("amount") or 0)
                if kind is None:  # REVERSAL / MISC / UNKNOWN / SEGREGATION: go by the sign of units
                    if not units:
                        continue
                    kind = "BUY" if units > 0 else "SELL"
                txns.append(dict(base, date=_d(t.get("date")), kind=kind, amount=abs(amount), units=units,
                                 nav=float(t["nav"]) if t.get("nav") else None,
                                 uid=pf.txn_uid(folio.get("folio"), code, _d(t.get("date")), kind, units, amount,
                                                str(t.get("description") or "")[:40])))
    return txns, problems, end_iso


def import_cas(pdf: Union[bytes, str, Path], password: str) -> dict:
    try:
        import casparser
    except ImportError:
        raise RuntimeError("CAS import needs the casparser package: pip install casparser")
    from money.nav import latest_navs
    src = io.BytesIO(pdf) if isinstance(pdf, bytes) else str(pdf)
    data = casparser.read_cas_pdf(src, password)
    cas = data.model_dump(mode="json", by_alias=True) if hasattr(data, "model_dump") else dict(data)
    if "folios" not in cas:
        raise ValueError("This looks like an NSDL/CDSL demat statement. Use the CAMS/KFintech mutual fund CAS "
                         "(camsonline.com or kfintech.com > Consolidated Account Statement > Detailed).")
    navs = latest_navs()
    isin_to_code = {}
    for col in ("isin", "isin_reinv"):
        isin_to_code.update({str(i).upper(): int(c) for i, c in zip(navs[col], navs["code"]) if str(i).startswith("INF")})
    txns, problems, end_iso = cas_to_txns(cas, isin_to_code)
    codes = sorted({t["code"] for t in txns})
    removed = 0
    if end_iso and codes:
        # estimated SIP installments up to the statement date are now covered by actual allotments
        with pf._db() as c:
            removed = c.execute(f"DELETE FROM mf_txns WHERE source='sip-auto' AND date<=? AND code IN "
                                f"({','.join('?' * len(codes))})", (end_iso, *codes)).rowcount
    added = pf.add_mf_txns(txns)
    if end_iso and end_iso > (pf.get_setting("cas_statement_to") or ""):
        pf.set_setting("cas_statement_to", end_iso)
    return {"transactions": len(txns), "added": added, "replaced_estimates": removed, "schemes": len(codes),
            "statement_to": end_iso, "problems": problems + list(cas.get("parse_warnings") or [])[:10]}
