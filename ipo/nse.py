"""
Low-volume reader for NSE's public IPO pages.

These are the JSON endpoints behind nseindia.com's IPO pages, not an official
data feed: NSE can change or block them at any time. Requests are spaced out
(1.5 s minimum), retried with backoff, and everything that cannot change
(details of listed issues, listing-day prices) is cached on disk so it is
fetched once.
"""

from __future__ import annotations

import io
import json
import logging
import random
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import pandas as pd
import requests

from swing.data import CACHE_DIR, save_text

logger = logging.getLogger("ipo.nse")
BASE = "https://www.nseindia.com"
ARCHIVES = "https://nsearchives.nseindia.com"
IPO_CACHE = CACHE_DIR / "ipo"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class NSEError(RuntimeError):
    pass


class NSE:
    def __init__(self, min_interval: float = 1.5, timeout: int = 30):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                               "Accept-Language": "en-US,en;q=0.9",
                               "Referer": f"{BASE}/market-data/all-upcoming-issues-ipo"})
        self.min_interval, self.timeout, self._last = min_interval, timeout, 0.0

    def _wait(self):
        gap = self.min_interval + random.uniform(0, 0.5) - (time.time() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.time()

    def get(self, url: str, as_json: bool = True, tries: int = 4):
        url = url if url.startswith("http") else BASE + url
        err = None
        for attempt in range(tries):
            self._wait()
            try:
                r = self.s.get(url, timeout=self.timeout)
                if r.status_code == 200:
                    if not as_json:
                        return r.content
                    try:
                        return r.json()
                    except ValueError:
                        err = f"non-JSON response ({r.headers.get('content-type')})"
                else:
                    err = f"HTTP {r.status_code}"
                if r.status_code == 404:
                    break
            except requests.RequestException as e:
                err = str(e)
            time.sleep(min(60, 4 * 2 ** attempt))  # 4, 8, 16 s: NSE throttles with 503s
        raise NSEError(f"{url}: {err}")

    # ── Issues ──────────────────────────────────────────────────────────────
    def current_issues(self) -> list:
        return self.get("/api/ipo-current-issue") or []

    def upcoming_issues(self) -> list:
        return self.get("/api/all-upcoming-issues?category=ipo") or []

    def past_issues(self) -> list:
        return self.get("/api/public-past-issues") or []

    def ipo_detail(self, symbol: str, series: str = "EQ") -> dict:
        return self.get(f"/api/ipo-detail?symbol={quote(symbol)}&series={series}") or {}

    def history(self, symbol: str, series: list, start: date, end: date) -> list:
        s = quote(json.dumps(series, separators=(",", ":")))
        url = (f"/api/historicalOR/cm/equity?symbol={quote(symbol)}&series={s}"
               f"&from={start:%d-%m-%Y}&to={end:%d-%m-%Y}")
        return (self.get(url) or {}).get("data") or []

    def csv(self, path: str) -> pd.DataFrame:
        raw = self.get(ARCHIVES + path, as_json=False)
        df = pd.read_csv(io.BytesIO(raw))
        df.columns = [c.strip() for c in df.columns]
        return df


# ── Parsing helpers (pure functions; tested) ───────────────────────────────

def to_float(x) -> Optional[float]:
    try:
        v = float(str(x).replace(",", "").strip())
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def parse_band(text) -> tuple:
    """'Rs.100 to Rs.106' -> (100.0, 106.0); 'Rs. 99 per equity share' -> (99.0, 99.0)."""
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*\.?\d*", str(text or ""))]
    if not nums:
        return (None, None)
    return (nums[0], nums[1]) if len(nums) > 1 else (nums[0], nums[0])


def parse_date(text) -> Optional[date]:
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%b-%y"):
        try:
            return datetime.strptime(str(text).strip().title(), fmt).date()
        except ValueError:
            continue
    return None


def _info(detail: dict) -> dict:
    rows = ((detail or {}).get("issueInfo") or {}).get("dataList") or []
    return {str(r.get("title") or "").strip(): str(r.get("value") or "").strip('" ') for r in rows}


def parse_lot(detail: dict) -> Optional[int]:
    info = _info(detail)
    for key in ("Bid Lot", "Lot Size", "Minimum Order Quantity", "Minimum Bid Quantity"):
        m = re.search(r"\d[\d,]*", info.get(key, ""))
        if m:
            return int(m.group().replace(",", ""))
    return None


_CATS = [("qib", r"^Qualified Institutional"), ("nii_big", r"^Non Institutional.*Ten Lakh"),
         ("nii_small", r"^Non Institutional.*Two Lakh"), ("nii", r"^Non Institutional Investors$"),
         ("retail", r"^Retail Individual"), ("employee", r"^Employee"), ("total", r"^Total$")]


def parse_subscription(detail: dict) -> dict:
    """Category-wise times-subscribed from the consolidated (NSE+BSE) table,
    falling back to the NSE-only bid table. Also returns shares offered."""
    out = {}
    rows = ((detail or {}).get("activeCat") or {}).get("dataList") or []
    key_times, key_off = "noOfTotalMeant", "noOfShareOffered"
    if not any(to_float(r.get(key_times)) for r in rows):
        rows, key_times, key_off = (detail or {}).get("bidDetails") or [], "noOfTime", "noOfSharesOffered"
    for r in rows:
        cat = str(r.get("category") or "").strip()
        for name, pat in _CATS:
            if name not in out and re.search(pat, cat, re.I):
                t = to_float(r.get(key_times))
                if t is not None:
                    out[name] = t
                    off = to_float(r.get(key_off))
                    if off:
                        out[f"{name}_offered"] = off
                break
    # SME pages carry no category multiples; the demand graph has total bids vs issue size
    if not out.get("total"):
        g = (detail or {}).get("demandGraphALL") or {}
        bids, size = to_float(g.get("TOTAL_BIDS")), to_float(g.get("totalIssueSize"))
        if bids and size:
            out["total"] = bids / size
            out["total_offered"] = size
            out["total_from_demand_graph"] = 1.0
    return out


def parse_update_time(detail: dict) -> Optional[str]:
    """When NSE last refreshed the consolidated bid table: 'Updated as on 10-Sep-2026 19:00:00' -> ISO text."""
    m = re.search(r"\d{1,2}-\w{3}-\d{4} \d{1,2}:\d{2}(:\d{2})?", str(((detail or {}).get("activeCat") or {}).get("updateTime") or ""))
    if not m:
        return None
    fmt = "%d-%b-%Y %H:%M:%S" if m.group(1) else "%d-%b-%Y %H:%M"
    try:
        return datetime.strptime(m.group(), fmt).isoformat(timespec="seconds")
    except ValueError:
        return None


def issue_kind(text) -> str:
    t = str(text or "").lower()
    fresh, ofs = "fresh" in t, "offer for sale" in t or "ofs" in t
    return "both" if fresh and ofs else "ofs" if ofs else "fresh" if fresh else "unknown"


def cache_json(path: Path, fetch):
    """Return cached JSON at path, or fetch(), save and return it."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    data = fetch()
    save_text(path, json.dumps(data), optional=True)
    return data
