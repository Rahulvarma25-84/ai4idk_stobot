"""
Survivorship-free daily prices from NSE's own end-of-day files.

    python -m swing.bhav                 # download missing days since 2020 (resumable)
    python -m swing.bhav --since 2024

Yahoo only has today's surviving companies under today's symbols, which flatters any
backtest. NSE's daily "security-wise bhavcopy" lists every stock that traded that day,
including ones later delisted, with delivery volume. Prices there are unadjusted;
`load_panel` applies splits, bonuses and rights-size gaps from NSE's corporate actions.
One request per trading day, spaced out, stored as one small parquet per month.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
import shutil
import sys
from datetime import date

import pandas as pd

from swing.data import CACHE_DIR, NIFTY, PRICES_PATH

logger = logging.getLogger("swing.bhav")
BHAV_DIR = CACHE_DIR / "bhav"
ACTIONS = BHAV_DIR / "corporate_actions.parquet"
MIN_FREE_GB = 1.0           # for the years-long first download
MIN_FREE_NIGHTLY_GB = 0.15  # a day's file is under 0.1 MB
COLS = {"SYMBOL": "symbol", "SERIES": "series", "PREV_CLOSE": "prev_close", "OPEN_PRICE": "open", "HIGH_PRICE": "high",
        "LOW_PRICE": "low", "CLOSE_PRICE": "close", "TTL_TRD_QNTY": "volume", "TURNOVER_LACS": "turnover_lacs",
        "DELIV_PER": "deliv_pct"}


def parse_bhav(raw: bytes, day) -> pd.DataFrame:
    # A few days (e.g. 8 Aug 2022) are Excel workbooks under a .csv name.
    df = pd.read_excel(io.BytesIO(raw)) if raw[:2] == b"PK" else pd.read_csv(io.BytesIO(raw), skipinitialspace=True)
    df.columns = [str(c).strip() for c in df.columns]
    df = df[df["SERIES"].astype(str).str.strip().isin(["EQ", "BE"])][list(COLS)].rename(columns=COLS)
    for c in df.columns[2:]:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("float32")
    df["symbol"], df["series"] = df["symbol"].str.strip(), df["series"].str.strip()
    df.insert(0, "date", pd.Timestamp(day))
    return df.dropna(subset=["open", "high", "low", "close"])


def action_factor(subject: str) -> float:
    """Price multiplier for a bonus/split subject line: 'Bonus 1:1' -> 0.5,
    'Face Value Split ... From Rs 10/- ... To Rs 2/-' -> 0.2, anything else -> 1.0."""
    s, f = str(subject), 1.0
    m = re.search(r"bonus\D*?(\d+)\s*:\s*(\d+)", s, re.I)
    if m and int(m[1]) and int(m[2]):
        f *= int(m[2]) / (int(m[1]) + int(m[2]))
    m = re.search(r"(?:split|sub-?division).*?from\D*?([\d.]+).*?to\D*?([\d.]+)", s, re.I)
    if m:
        a, b = float(m[1].rstrip(".")), float(m[2].rstrip("."))
        if a > b > 0:
            f *= b / a
    return f


def _free_gb() -> float:
    return shutil.disk_usage(CACHE_DIR).free / 1e9


def download(since: int = 2020, newest_first: bool = True, min_free_gb: float = MIN_FREE_GB) -> None:
    from ipo.nse import ARCHIVES, NSE, NSEError
    nse = NSE()
    BHAV_DIR.mkdir(parents=True, exist_ok=True)
    days = pd.read_parquet(PRICES_PATH, columns=["date"], filters=[("ticker", "==", NIFTY)])["date"]
    days = pd.DatetimeIndex(sorted(days[days >= pd.Timestamp(since, 1, 1)].unique()))
    months = sorted(set(days.to_period("M")), reverse=newest_first)
    for i, per in enumerate(months, 1):
        path = BHAV_DIR / f"{per}.parquet"
        have = pd.read_parquet(path) if path.exists() else None
        want = [d for d in days[days.to_period("M") == per] if have is None or d not in set(have["date"])]
        if not want:
            continue
        if _free_gb() < min_free_gb:
            raise OSError(f"only {_free_gb():.2f} GB free on the disk: free some space, then rerun to resume")
        parts = [have] if have is not None else []
        for d in want:
            try:
                raw = nse.get(f"{ARCHIVES}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv", as_json=False, tries=3)
                parts.append(parse_bhav(raw, d))
            except (NSEError, ValueError, KeyError) as e:  # missing or unreadable day: skip it, retried on the next run
                logger.warning(f"{d:%Y-%m-%d}: {e}")
        if parts:
            tmp = path.with_suffix(".tmp")
            pd.concat(parts, ignore_index=True).to_parquet(tmp, index=False, compression="zstd")  # then swap in
            tmp.replace(path)
        logger.info(f"{per} done ({i}/{len(months)})")


def download_actions(since: int = 2020, save: bool = True) -> pd.DataFrame:
    from ipo.nse import NSE
    nse, rows = NSE(), []
    for y in range(since, date.today().year + 1):
        for a, b in (("01-01", "31-03"), ("01-04", "30-06"), ("01-07", "30-09"), ("01-10", "31-12")):
            got = nse.get(f"/api/corporates-corporateActions?index=equities&from_date={a}-{y}&to_date={b}-{y}")
            rows += got if isinstance(got, list) else (got or {}).get("data", [])
    df = pd.DataFrame(rows)
    df = pd.DataFrame({"symbol": df["symbol"].str.strip(), "subject": df["subject"],
                       "ex_date": pd.to_datetime(df["exDate"], format="%d-%b-%Y", errors="coerce")}).dropna()
    df["factor"] = df["subject"].map(action_factor)
    df = df[df["factor"] < 1].drop_duplicates(["symbol", "ex_date", "factor"])
    BHAV_DIR.mkdir(parents=True, exist_ok=True)
    if save:
        df.to_parquet(ACTIONS, index=False)
    logger.info(f"{len(df)} splits/bonuses since {since}")
    return df


# ── Adjusted price panel ───────────────────────────────────────────────────

# Exchange-traded funds and rights entitlements trade in the same series as shares but aren't companies.
# NSE's ETF list covers current funds; the pattern catches closed or renamed ones.
FUND = re.compile(r"(BEES$|ETF|LIQUID|LIQID|SENSEX|NIFTY|NIFIT|GILT|GSEC|BHARATBOND|GOLD$|^GOLDSH|SILVER|SLVR$|-RE\d?$|^MOM\d|^NEXT50|"
                  r"^(HDFC|ICICI|SBI|KOTAK|AXIS|UTI|GROWW|MO)(NIF|BSE|MID|SML|SMALL|MOM|NEXT|PSU|PVT|SEN|GOLD|SIL|VAL|QUAL|LOWVOL|ALPHA|B22|IT$|PHARMA|CONS))")
FUNDS_CSV = "/content/equities/eq_etfseclist.csv"


def _names(file: str) -> set:
    path = CACHE_DIR / file
    return set(pd.read_parquet(path)["symbol"].astype(str).str.strip()) if path.exists() else set()


def is_fund(symbol: str, companies: set = frozenset(), funds: set = frozenset()) -> bool:
    return symbol in funds or (symbol not in companies and bool(FUND.search(symbol)))


def download_funds() -> None:
    from ipo.nse import NSE
    df = NSE().csv(FUNDS_CSV)
    BHAV_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"symbol": df[next(c for c in df.columns if c.lower() == "symbol")].astype(str).str.strip()}).to_parquet(
        BHAV_DIR / "funds.parquet", index=False)


def load_panel(since: str | None = None, min_turnover_lacs: float = 100) -> dict:
    """{open, high, low, close, turnover, deliv_pct}: date x symbol frames, adjusted for splits and bonuses.
    Includes stocks that were later delisted; renamed stocks are joined under their latest symbol."""
    files = sorted(f for f in BHAV_DIR.glob("20*.parquet") if since is None or f.stem >= since[:7])
    if not files:
        raise FileNotFoundError("no NSE daily files yet: run python -m swing.bhav")
    cols = ["date", "symbol", "open", "high", "low", "close", "turnover_lacs", "deliv_pct"]
    d = pd.concat([pd.read_parquet(f, columns=cols) for f in files], ignore_index=True)
    names = CACHE_DIR / "ipo" / "symbolchange.json"
    renames = json.loads(names.read_text(encoding="utf-8")) if names.exists() else {}
    d["symbol"] = d["symbol"].map(lambda x: renames.get(x, x))
    d = d.sort_values("turnover_lacs").drop_duplicates(["date", "symbol"], keep="last")
    busy = d.groupby("symbol")["turnover_lacs"].quantile(0.9)
    companies, funds = _names("money/nse_equity_list.parquet"), _names("bhav/funds.parquet")
    d = d[d["symbol"].isin([x for x in busy[busy > min_turnover_lacs].index if not is_fund(x, companies, funds)])]
    W = {k: d.pivot(index="date", columns="symbol", values=k).astype("float32") for k in cols[2:]}
    W["turnover"] = W.pop("turnover_lacs") * 1e5
    F = _adjustments(W, renames)
    for k in ("open", "high", "low", "close"):
        W[k] = (W[k] * F).astype("float32")
    return W


def _adjustments(W: dict, renames: dict) -> pd.DataFrame:
    """Multipliers that put old prices on today's share count."""
    C, O = W["close"], W["open"]
    F = pd.DataFrame(1.0, index=C.index, columns=C.columns)
    if ACTIONS.exists():
        for r in pd.read_parquet(ACTIONS).itertuples():
            sym, i = renames.get(r.symbol, r.symbol), C.index.searchsorted(r.ex_date)
            if sym not in C.columns or not 0 < i < len(C.index):
                continue
            before, after = C[sym].iloc[:i].dropna(), O[sym].iloc[i:].dropna()
            # apply only if the price really moved by about that factor on the ex-date
            if len(before) and len(after) and abs(after.iloc[0] / before.iloc[-1] / r.factor - 1) < 0.25:
                F.loc[after.index[0], sym] *= r.factor
    # Demergers and schemes aren't in that list: no share opens 35% down (or 80% up) in normal trading.
    gap = O / C.ffill(limit=10).shift(1) / F
    F = F.where(~((gap < 0.65) | (gap > 1.8)), F * gap)
    return F.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)


def refresh() -> pd.Timestamp:
    """Nightly update: any missing days this quarter plus new splits and bonuses. Returns the latest day on file."""
    today = date.today()
    download(since=today.year - (today.month <= 2), min_free_gb=MIN_FREE_NIGHTLY_GB)
    try:
        new = download_actions(today.year - (today.month <= 2), save=False)
        old = pd.read_parquet(ACTIONS) if ACTIONS.exists() else new
        pd.concat([old, new]).drop_duplicates(["symbol", "ex_date", "factor"]).to_parquet(ACTIONS, index=False)
    except Exception:
        logger.exception("corporate actions refresh failed; using the saved list")
    latest = max(BHAV_DIR.glob("20*.parquet"))
    return pd.read_parquet(latest, columns=["date"])["date"].max()


def main():
    ap = argparse.ArgumentParser(description="Download NSE end-of-day files (survivorship-free prices)")
    ap.add_argument("--since", type=int, default=2020)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    download_actions(a.since)
    download_funds()
    download(a.since)


if __name__ == "__main__":
    main()
