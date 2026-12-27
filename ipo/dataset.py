"""
Historical IPO dataset from NSE: issue terms, final subscription by category,
and actual listing-day prices (unadjusted, as traded).

    python -m ipo.dataset                # build/refresh data/cache/ipo/dataset.parquet (last 4 years)
    python -m ipo.dataset --since 2020   # a different start year

Details and listing prices of listed issues never change, so they are cached
per symbol and fetched once; a rerun only fetches newly listed IPOs.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date, timedelta

import pandas as pd

from ipo.nse import (IPO_CACHE, NSE, NSEError, cache_json, issue_kind, parse_band, parse_date,
                     parse_lot, parse_subscription, to_float)

logger = logging.getLogger("ipo.dataset")
DATASET = IPO_CACHE / "dataset.parquet"
SEGMENTS = {"Equity": ("MAIN", "EQ", ["EQ", "BE", "BZ"]), "SME": ("SME", "SME", ["SM", "ST"])}
# Learn only from recent IPO markets: subscription levels, retail participation and
# listing rules (e.g. SME pre-open caps) changed a lot, so older issues mislead.
HISTORY_YEARS = 4


def default_since() -> int:
    """First calendar year of the history window (this year and the 3 before it)."""
    return date.today().year - (HISTORY_YEARS - 1)


def past_issues(nse: NSE, max_age_hours: float = 12) -> pd.DataFrame:
    path = IPO_CACHE / "past_issues.json"
    if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        rows = nse.past_issues()
        IPO_CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows), encoding="utf-8")
    df = pd.DataFrame(rows)
    df = df[df["securityType"].isin(list(SEGMENTS))].copy()
    df["listing_date"] = df["listingDate"].map(parse_date)
    df["open_date"] = df["ipoStartDate"].map(parse_date)
    df["close_date"] = df["ipoEndDate"].map(parse_date)
    df["issue_price"] = df["issuePrice"].map(to_float)
    df["symbol"] = df["symbol"].str.strip()
    return df


def symbol_changes(nse: NSE) -> dict:
    """old symbol -> current symbol (follows chains of renames)."""
    path = IPO_CACHE / "symbolchange.json"
    if path.exists() and time.time() - path.stat().st_mtime < 7 * 86400:
        return json.loads(path.read_text(encoding="utf-8"))
    raw = nse.get("https://nsearchives.nseindia.com/content/equities/symbolchange.csv", as_json=False)
    lines = raw.decode("latin-1").splitlines()
    pairs = {}
    for ln in lines:
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) >= 3 and parts[1] and parts[2] and parts[1].upper() != parts[2].upper():
            pairs[parts[1].upper()] = parts[2].upper()  # company, old, new, date
    out = {}
    for old in pairs:
        new, seen = pairs[old], {old}
        while new in pairs and new not in seen:
            seen.add(new)
            new = pairs[new]
        out[old] = new
    IPO_CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out), encoding="utf-8")
    return out


def listing_bar(nse: NSE, symbol: str, series: list, listing: date, renames: dict) -> dict:
    """First trading day's prices on NSE (cached once found)."""
    path = IPO_CACHE / "listing" / f"{symbol}_{listing:%Y%m%d}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for sym in dict.fromkeys([symbol, renames.get(symbol.upper(), symbol)]):
        rows = nse.history(sym, series, listing, listing + timedelta(days=10))
        if rows:
            break
    bar = {}
    if rows:
        first = min(rows, key=lambda r: r["CH_TIMESTAMP"])
        bar = {"list_date": first["CH_TIMESTAMP"], "list_series": first["CH_SERIES"],
               "list_open": first["CH_OPENING_PRICE"], "list_high": first["CH_TRADE_HIGH_PRICE"],
               "list_low": first["CH_TRADE_LOW_PRICE"], "list_close": first["CH_CLOSING_PRICE"],
               "list_prev_close": first["CH_PREVIOUS_CLS_PRICE"], "list_volume": first["CH_TOT_TRADED_QTY"]}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(bar), encoding="utf-8")
    elif listing < date.today() - timedelta(days=30):
        # NSE has no prices under this symbol a month after listing (renamed/merged): don't retry daily
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
    return bar


def issue_record(row, detail: dict) -> dict:
    seg = SEGMENTS[row["securityType"]][0]
    sub = parse_subscription(detail)
    lo, hi = parse_band(row.get("priceRange"))
    price = row["issue_price"] or hi
    offered = sub.get("total_offered")
    rec = {"symbol": row["symbol"], "company": row.get("company"), "segment": seg,
           "open_date": row["open_date"], "close_date": row["close_date"], "listing_date": row["listing_date"],
           "issue_price": price, "band_low": lo, "band_high": hi, "issue_kind": issue_kind(row.get("issueType")),
           "lot": parse_lot(detail), "industry": ((detail or {}).get("metaInfo") or {}).get("industry"),
           "issue_size_cr": offered * price / 1e7 if offered and price else None,
           "sub_from_graph": bool(sub.get("total_from_demand_graph"))}
    for k in ("qib", "nii", "nii_big", "nii_small", "retail", "employee", "total"):
        rec[k] = sub.get(k)
    rec["retail_offered"] = sub.get("retail_offered")
    return rec


def build(since: int | None = None, limit: int | None = None) -> pd.DataFrame:
    since = since or default_since()
    nse, renames = NSE(), {}
    past = past_issues(nse)
    try:
        renames = symbol_changes(nse)
    except NSEError as e:
        logger.warning(f"symbol change list unavailable: {e}")
    todo = past[past["listing_date"].notna() & (past["listing_date"] <= date.today())
                & (past["listing_date"] >= date(since, 1, 1))].sort_values("listing_date", ascending=False)
    if limit:
        todo = todo.head(limit)
    logger.info(f"{len(todo)} listed IPOs since {since} ({(todo['securityType'] == 'Equity').sum()} mainboard)")
    recs, failures = [], []
    for i, (_, row) in enumerate(todo.iterrows(), 1):
        seg, detail_series, price_series = SEGMENTS[row["securityType"]]
        sym = row["symbol"]
        try:
            detail = cache_json(IPO_CACHE / "detail" / f"{sym}_{row['listing_date']:%Y%m%d}.json",
                                lambda: nse.ipo_detail(sym, detail_series))
            rec = issue_record(row, detail)
            rec.update(listing_bar(nse, sym, price_series, row["listing_date"], renames))
            recs.append(rec)
        except NSEError as e:
            failures.append(sym)
            logger.warning(f"{sym}: {e}")
        if i % 50 == 0:
            logger.info(f"{i}/{len(todo)} done, {len(failures)} failed")
            _save(recs)
    df = _save(recs)
    logger.info(f"dataset: {len(df)} IPOs, listing price for {df['list_open'].notna().sum()}, "
                f"failed {len(failures)}: {failures[:20]}")
    return df


def _save(recs: list) -> pd.DataFrame:
    df = pd.DataFrame(recs)
    if df.empty:
        return df
    for c in ("list_open", "list_close", "list_high", "list_low", "list_prev_close"):
        if c not in df:
            df[c] = None
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["gain_open"] = df["list_open"] / df["issue_price"] - 1
    df["gain_close"] = df["list_close"] / df["issue_price"] - 1
    for c in ("open_date", "close_date", "listing_date"):
        df[c] = pd.to_datetime(df[c])
    DATASET.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(DATASET, index=False)
    return df


def load() -> pd.DataFrame:
    return pd.read_parquet(DATASET)


def main():
    ap = argparse.ArgumentParser(description="Build the historical IPO dataset from NSE")
    ap.add_argument("--since", type=int, help=f"first year (default: last {HISTORY_YEARS} years)")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    build(args.since, args.limit)


if __name__ == "__main__":
    main()
