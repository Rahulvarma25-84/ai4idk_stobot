"""
Mutual fund NAVs from AMFI's official files (no third-party APIs, and nothing
about your holdings is sent anywhere: every request is for all schemes).

    latest_navs()          today's NAV for every scheme (NAVAll.txt, cached)
    nav_on_or_after(d, codes)  historical NAV for SIP installments (cached per date)
"""

from __future__ import annotations

import io
import logging
import re
import time
from datetime import date, timedelta
from typing import Dict, Iterable, Optional, Tuple

import pandas as pd
import requests

from swing.data import CACHE_DIR

logger = logging.getLogger("money.nav")
NAVALL_URL = "https://portal.amfiindia.com/spages/NAVAll.txt"
HIST_URL = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?frmdt={d:%d-%b-%Y}&todt={d:%d-%b-%Y}"
MF_CACHE = CACHE_DIR / "mf"
UA = {"User-Agent": "BuzzFlow/3 (personal portfolio tracker)"}

_GOLD = re.compile(r"\bgold\b|\bsilver\b", re.I)
_DEBT = re.compile(r"gilt|g-sec|gsec|sdl|bond|debt|psu|liquid|overnight|money market|treasury|crisil|target maturity", re.I)


def asset_class(category: str, name: str = "") -> str:
    """Broad class for allocation: Equity, Debt, Hybrid, Gold/Silver, Other."""
    c = (category or "").lower()
    if _GOLD.search(name or "") or "gold" in c:
        return "Gold/Silver"
    if "equity scheme" in c or "elss" in c:
        return "Equity"
    if "debt scheme" in c or "income" in c or "money market" in c or "liquid" in c:
        return "Debt"
    if "hybrid scheme" in c or "balanced" in c:
        return "Hybrid"
    if "solution oriented" in c:
        return "Hybrid"
    if "index fund" in c or "etf" in c or "fund of funds" in c or "fof" in c or "other scheme" in c:
        return "Debt" if _DEBT.search(name or "") else "Equity"
    return "Other"


def parse_amfi(text: str) -> pd.DataFrame:
    """Parse NAVAll.txt or a NAV-history report (both ';'-separated with
    category and AMC heading lines between the scheme rows)."""
    header, category, amc, rows = None, "", "", []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if header is None and ";" in line and line.lower().startswith("scheme code"):
            header = [h.strip().lower() for h in line.split(";")]
            continue
        if ";" in line and header:
            parts = [p.strip() for p in line.split(";")]
            if not parts[0].isdigit() or len(parts) < len(header):
                continue
            rec = dict(zip(header, parts))
            rec["category"], rec["amc"] = category, amc
            rows.append(rec)
        elif re.search(r"schemes?\s*\(", line, re.I):
            category = re.sub(r"^.*?\(\s*|\s*\)\s*$", "", line)
        else:
            amc = line
    if not rows:
        return pd.DataFrame(columns=["code", "name", "nav", "nav_date", "isin", "isin_reinv", "category", "amc"])
    df = pd.DataFrame(rows)
    name_col = "scheme name"
    if "plan" in df and "option" in df:  # history format splits plan/option out of the name
        df[name_col] = df[name_col] + " - " + df["plan"] + " - " + df["option"]
    isin_col = next((c for c in df.columns if "growth" in c), None)
    reinv_col = next((c for c in df.columns if "reinvestment" in c), None)
    out = pd.DataFrame({
        "code": pd.to_numeric(df["scheme code"], errors="coerce").astype("Int64"),
        "name": df[name_col],
        "nav": pd.to_numeric(df["net asset value"], errors="coerce"),
        "nav_date": pd.to_datetime(df["date"], format="%d-%b-%Y", errors="coerce"),
        "isin": df[isin_col] if isin_col else "",
        "isin_reinv": df[reinv_col] if reinv_col else "",
        "category": df["category"], "amc": df["amc"]})
    return out.dropna(subset=["code", "nav", "nav_date"]).reset_index(drop=True)


def latest_navs(max_age_hours: float = 6) -> pd.DataFrame:
    path = MF_CACHE / "navall.parquet"
    if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
        return pd.read_parquet(path)
    try:
        r = requests.get(NAVALL_URL, headers=UA, timeout=60)
        r.raise_for_status()
        df = parse_amfi(r.text)
        if len(df) < 1000:
            raise ValueError(f"only {len(df)} schemes parsed")
        df["asset_class"] = [asset_class(c, n) for c, n in zip(df["category"], df["name"])]
        MF_CACHE.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
        return df
    except Exception as e:
        if path.exists():
            logger.warning(f"AMFI NAV refresh failed ({e}); using cached NAVs")
            return pd.read_parquet(path)
        raise


def _history_day(d: date) -> pd.DataFrame:
    path = MF_CACHE / "hist" / f"{d:%Y-%m-%d}.parquet"
    if path.exists():
        return pd.read_parquet(path)
    r = requests.get(HIST_URL.format(d=d), headers=UA, timeout=120)
    r.raise_for_status()
    df = parse_amfi(r.text)[["code", "nav", "nav_date"]]
    if d < date.today() - timedelta(days=1):  # past days are final: cache them
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
    return df


def nav_on_or_after(d: date, codes: Iterable[int], max_days: int = 7) -> Dict[int, Tuple[float, date]]:
    """NAV for each scheme on date d, or the next day it was published
    (weekends/holidays), looking at most max_days ahead."""
    want, out = {int(c) for c in codes}, {}
    latest = latest_navs()
    for i in range(max_days + 1):
        day = d + timedelta(days=i)
        if day > date.today() or not want:
            break
        if day.weekday() >= 5:
            continue  # SIPs due on a weekend are allotted at the next business day's NAV
        # Today's NAV usually isn't in the history report yet; NAVAll has it.
        lat = latest[latest["code"].isin(want) & (latest["nav_date"].dt.date == day)]
        for _, r in lat.iterrows():
            out[int(r["code"])] = (float(r["nav"]), day)
        want -= set(out)
        if not want:
            break
        try:
            hist = _history_day(day)
        except Exception as e:
            logger.warning(f"AMFI history for {day} unavailable: {e}")
            continue
        hit = hist[hist["code"].isin(want)]
        for _, r in hit.iterrows():
            out[int(r["code"])] = (float(r["nav"]), r["nav_date"].date())
        want -= set(out)
    return out


def search_schemes(q: str, limit: int = 20) -> list:
    """Find schemes by words in the name (all words must match)."""
    df = latest_navs()
    words = [w for w in re.split(r"\s+", q.lower().strip()) if w]
    if not words:
        return []
    mask = pd.Series(True, index=df.index)
    for w in words:
        mask &= df["name"].str.contains(r"\b" + re.escape(w), case=False, regex=True)
    hits = df[mask].copy()
    # Prefer growth options of direct plans; IDCW variants are rarely what SIP investors hold
    hits["rank"] = (hits["name"].str.contains("idcw|dividend|distribution|bonus", case=False).astype(int) * 2
                    + hits["name"].str.contains("regular", case=False).astype(int))
    hits = hits.sort_values(["rank", "name"]).head(limit)
    return [{"code": int(r.code), "name": r.name, "nav": float(r.nav), "nav_date": r.nav_date.strftime("%Y-%m-%d"),
             "category": r.category, "asset_class": r.asset_class} for r in hits.itertuples()]
