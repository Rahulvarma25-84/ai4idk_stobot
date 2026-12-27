"""
Price data store: bulk-downloads daily OHLCV for the universe from Yahoo
Finance and caches it as a long-format parquet file under data/cache/.

Prices are split/dividend adjusted (auto_adjust=True) so returns across
corporate actions are correct.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Iterable, List, Optional

import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "cache"
PRICES_PATH = CACHE_DIR / "prices.parquet"
UNIVERSE_CSV = ROOT / "data" / "universe.csv"
NIFTY = "^NSEI"
DEFAULT_START = "2015-01-01"


def load_universe() -> pd.DataFrame:
    df = pd.read_csv(UNIVERSE_CSV)
    df["ticker"] = df["ticker"].str.strip().str.upper()
    df["cap_tier"] = df["cap_tier"].str.strip().str.lower()
    df["category"] = df["category"].str.strip().str.lower()
    return df.drop_duplicates("ticker").reset_index(drop=True)


def _download_batch(tickers: List[str], start: str) -> pd.DataFrame:
    raw = yf.download(
        tickers, start=start, auto_adjust=True, progress=False,
        threads=True, group_by="ticker",
    )
    frames = []
    for t in tickers:
        try:
            sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
        except KeyError:
            continue
        sub = sub.dropna(subset=["Open", "High", "Low", "Close"])
        if sub.empty:
            continue
        sub = sub.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].copy()
        sub["ticker"] = t
        sub.index.name = "date"
        frames.append(sub.reset_index())
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def download_prices(tickers: Iterable[str], start: str = DEFAULT_START,
                    batch_size: int = 80) -> pd.DataFrame:
    tickers = list(dict.fromkeys(tickers))
    out = []
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i:i + batch_size]
        for attempt in range(3):
            try:
                df = _download_batch(batch, start)
                out.append(df)
                break
            except Exception as e:  # network hiccup: back off and retry
                logger.warning(f"batch {i} attempt {attempt + 1} failed: {e}")
                time.sleep(5 * (attempt + 1))
        logger.info(f"downloaded {min(i + batch_size, len(tickers))}/{len(tickers)}")
    out = [d for d in out if not d.empty]
    if not out:  # e.g. only delisted tickers requested
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "ticker"])
    df = pd.concat(out, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
    return df.sort_values(["ticker", "date"]).reset_index(drop=True)


def save_file(path: Path, write, optional: bool = False) -> None:
    """write(tmp) next to the old file, then swap: a full disk or a crash never leaves a broken file.
    optional: a cache we can do without, so a failed save is logged and the run carries on."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write(tmp)
        tmp.replace(path)
    except OSError as e:
        if not optional:
            raise
        logger.warning(f"could not save {path.name}: {e}")
    finally:
        tmp.unlink(missing_ok=True)


def save_text(path: Path, text: str, optional: bool = False) -> None:
    save_file(path, lambda t: t.write_text(text, encoding="utf-8"), optional)


def _save_prices(df: pd.DataFrame) -> None:
    save_file(PRICES_PATH, lambda t: df.to_parquet(t, index=False))


def get_prices(refresh: bool = False, start: str = DEFAULT_START,
               max_age_hours: float = 12) -> pd.DataFrame:
    """Return long-format OHLCV for universe + Nifty, using the cache when fresh."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tickers = load_universe()["ticker"].tolist() + [NIFTY]
    if PRICES_PATH.exists() and not refresh:
        cached = pd.read_parquet(PRICES_PATH)
        age_h = (time.time() - PRICES_PATH.stat().st_mtime) / 3600
        if age_h < max_age_hours:
            return cached
        # Incremental: re-download only the last few weeks and splice them in.
        # Adjusted prices shift after splits/dividends, so a ticker whose
        # overlapping closes disagree is re-downloaded in full.
        since = (cached["date"].max() - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
        logger.info(f"price cache is {age_h:.0f}h old, refreshing from {since}")
        fresh = download_prices(tickers, start=since)
        overlap = cached.merge(fresh, on=["ticker", "date"], suffixes=("", "_new"))
        drift = (overlap["close"] / overlap["close_new"] - 1).abs().groupby(overlap["ticker"]).max()
        stale = set(drift[drift > 0.005].index) | (set(tickers) - set(cached["ticker"]))
        if stale:
            logger.info(f"full re-download for {len(stale)} tickers with corporate actions/new listings")
            full = download_prices(sorted(stale), start=start)
            cached = cached[~cached["ticker"].isin(stale)]
            if not full.empty:
                cached = pd.concat([cached, full])
        df = (pd.concat([cached, fresh])
              .drop_duplicates(["ticker", "date"], keep="last")
              .sort_values(["ticker", "date"]).reset_index(drop=True))
        _save_prices(df)
        return df
    df = download_prices(tickers, start=start)
    _save_prices(df)
    logger.info(f"cached {df['ticker'].nunique()} tickers, {len(df):,} rows -> {PRICES_PATH}")
    return df
