"""
BuzzFlow agent: the autonomous daily loop.

    python -m swing.agent daily            # evening run (scheduled 18:30 and 21:30 IST, Mon-Fri)
    python -m swing.agent daily --force    # run even on a weekend / already-processed day
    python -m swing.agent ipo-midday       # 14:30 IST: IPOs closing today - apply now, or apply and wait
    python -m swing.agent ipo-final        # 16:08 IST: final call once institutional bids lock at 4 pm
    python -m swing.agent ipo-snapshot     # every 30 min while bidding is open: store live subscription
    python -m swing.agent retrain --if-due # monthly: refit the IPO model, re-measure the swing rule
    python -m swing.agent status           # print the paper record
    python -m swing.agent pause | resume

The evening run has three independent sections, each done once per day so the
scheduler can retry freely: the swing portfolio (paper-traded with the backtest's
own engine), the portfolio (SIP installments, snapshot, checks) and IPOs. It never
places orders.
"""

from __future__ import annotations

import argparse
import html
import logging
import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv

from swing.data import CACHE_DIR, NIFTY, ROOT, get_prices
from swing import ledger

load_dotenv(ROOT / ".env")
IST = ZoneInfo("Asia/Kolkata")
LOG_DIR = ROOT / "logs"
LOCK = CACHE_DIR / "agent.lock"
logger = logging.getLogger("swing.agent")

RETRAIN_EVERY_DAYS = 28
FINAL_CALL_DEADLINE = "16:30"  # send the final IPO call by now even if NSE's page lags


def _setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    handlers = [logging.FileHandler(LOG_DIR / "agent.log", encoding="utf-8")]
    if sys.stdout is not None:  # None under pythonw (scheduled runs)
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)


# ── Telegram ───────────────────────────────────────────────────────────────

def notify(text: str, dry_run: bool = False) -> None:
    """Send HTML text to Telegram, split under the 4096-char limit."""
    if dry_run:
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            print(text)
        return
    from alert_engine import AlertEngine
    alert, chunk = AlertEngine(), ""
    for line in text.split("\n"):
        if len(chunk) + len(line) > 3800:
            alert.send(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        alert.send(chunk)


# ── Single-run lock (scheduler + /run command can't overlap) ───────────────

class RunLock:
    def __enter__(self):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 3 * 3600:
            raise RuntimeError("another agent run is in progress")
        LOCK.write_text(str(os.getpid()))
        return self

    def __exit__(self, *exc):
        LOCK.unlink(missing_ok=True)


def _e(s) -> str:
    return html.escape(str(s))


# ── Daily run ──────────────────────────────────────────────────────────────

def daily(force: bool = False, dry_run: bool = False) -> str:
    now = datetime.now(IST)
    if now.weekday() >= 5 and not force:
        logger.info("weekend: nothing to do")
        return "weekend"
    with RunLock():
        status = "error"
        try:
            status = _swing_section(now, force, dry_run)
        except Exception as e:
            logger.exception("swing section failed")
            notify(f"⚠️ BuzzFlow swing picks failed: <code>{_e(e)}</code>\nDetails in logs/agent.log", dry_run)
        today = now.date().isoformat()
        for name, fn in (("portfolio", _portfolio_section), ("ipo", _ipo_section)):
            if ledger.get_state(f"last_{name}_date") == today and not force:
                continue
            try:
                text = fn(dry_run)
                if text:
                    notify(text, dry_run)
                if not dry_run:
                    ledger.set_state(f"last_{name}_date", today)
            except Exception as e:
                logger.exception(f"{name} section failed")
                notify(f"⚠️ BuzzFlow {name} update failed: <code>{_e(e)}</code>\nDetails in logs/agent.log", dry_run)
        return status


def _portfolio_section(dry_run: bool) -> str:
    from money import portfolio as pf
    made = pf.generate_sip_installments()
    s = pf.summary()
    if not dry_run:
        pf.save_snapshot(s)
    logger.info(f"portfolio: {len(made)} SIP installments, value {s['totals']['value']:,.0f}")
    return pf.format_brief(s, made)


def _ipo_section(dry_run: bool) -> str:
    from ipo import analyze
    from ipo.model import META
    if not META.exists():
        logger.warning("ipo: no IPO model; run python -m ipo.dataset and python -m ipo.model")
        return ""
    analyses, meta, scored = analyze.run(record=not dry_run)
    logger.info(f"ipo: {len(analyses)} open/upcoming/closed issues, {len(scored)} listings scored")
    return analyze.format_report(analyses, meta, scored=scored)


def _ipo_alert(stage: str, state_key: str, latest: str, force: bool, dry_run: bool) -> str:
    """Shared guards for the two closing-day alerts, then analyse and send."""
    now = datetime.now(IST)
    today = now.date().isoformat()
    if now.weekday() >= 5 and not force:
        return "weekend"
    if ledger.get_state(state_key) == today and not force:
        return "already-sent"
    if now.strftime("%H:%M") > latest and not force:
        logger.info(f"ipo {stage}: too late for today's 5 pm UPI mandate cut-off, skipping")
        return "too-late"
    from ipo.model import META
    if not META.exists():
        logger.warning(f"ipo {stage}: no IPO model; run python -m ipo.dataset and python -m ipo.model")
        return "no-model"
    from ipo import analyze
    final = stage == "final_call"
    closing = analyze.closing_today()
    # NSE's page can lag: wait for numbers stamped 4 pm or later, but leave time to approve the mandate.
    while final and not force and any(a.get("estimate") and not a["book_locked"] for a in closing) \
            and datetime.now(IST).strftime("%H:%M") < FINAL_CALL_DEADLINE:
        time.sleep(240)
        closing = analyze.closing_today()
    if closing:
        notify(analyze.format_closing(closing, final), dry_run)
    if not dry_run:  # only after sending: a full disk may cost the record, never the alert
        analyze.record_all(closing, stage)
        ledger.set_state(state_key, today)
    logger.info(f"ipo {stage}: {len(closing)} closing today")
    return "ok"


def ipo_midday(force: bool = False, dry_run: bool = False) -> str:
    """2:30 pm: which IPOs closing today to apply for, and which to apply for but not approve yet."""
    return _ipo_alert("last_day", "last_ipo_midday_date", "15:45", force, dry_run)


def ipo_final(force: bool = False, dry_run: bool = False) -> str:
    """Just after 4 pm, when institutional bids lock: approve or cancel the UPI mandate."""
    return _ipo_alert("final_call", "last_ipo_final_date", "16:50", force, dry_run)


def ipo_snapshot(force: bool = False) -> str:
    """Quietly store live subscription of open IPOs (history NSE doesn't keep)."""
    now = datetime.now(IST)
    if not force and (now.weekday() >= 5 or not "10:00" <= now.strftime("%H:%M") <= "17:30"):
        return "closed"
    from ipo import analyze
    n = analyze.snapshot()
    logger.info(f"ipo snapshot: {n} open issues")
    return "ok"


def _swing_section(now: datetime, force: bool, dry_run: bool) -> str:
    """Weekly momentum portfolio (swing/momentum.py), paper-traded from NSE's daily files."""
    prices = get_prices(max_age_hours=0)
    # During market hours Yahoo's latest daily bar is incomplete: ignore it.
    if now.weekday() < 5 and now.time() < datetime.strptime("16:00", "%H:%M").time():
        prices = prices[prices["date"] < pd.Timestamp(now.date())]
    nifty = prices[prices["ticker"] == NIFTY].set_index("date")["close"].sort_index()
    del prices
    session = nifty.index[-1]
    if (now.date() - session.date()).days > 5:
        logger.warning(f"stale prices (latest {session:%Y-%m-%d})")
        notify(f"⚠️ BuzzFlow: price data is stale (latest {session:%Y-%m-%d}). No orders published today.", dry_run)
        return "stale"
    if ledger.get_state("last_processed_asof") == f"{session:%Y-%m-%d}" and not force:
        return "already-processed"

    from swing import bhav, live
    have = bhav.refresh()
    if have < session:
        late = now.strftime("%H:%M") >= "21:00"
        logger.warning(f"NSE file for {session:%Y-%m-%d} not out yet (latest {have:%Y-%m-%d})")
        if late:
            notify(f"⚠️ BuzzFlow: NSE hasn't published prices for {session:%d %b} yet. "
                   f"The swing portfolio will catch up tomorrow evening.", dry_run)
        return "waiting-for-nse"
    state = live.evening(publish=not dry_run, now=now, nifty=nifty)
    limit = ((live.tested() or {}).get("stats", {}).get("full", {}).get("strategy", {}) or {}).get("max_drawdown_pct")
    if limit and state.get("drawdown_pct", 0) > limit and not state["paused"]:
        reason = f"the paper portfolio is down {state['drawdown_pct']}% from its peak, worse than anything in the backtest ({limit}%)"
        if not dry_run:
            ledger.set_state("paused", reason)
        notify(f"⏸ BuzzFlow paused swing rebalancing: {_e(reason)}. Holdings are still tracked. Send /resume to restart.", dry_run)
    if state["rebalanced"] or state.get("fills_today") or force or dry_run:
        notify(live.format_brief(state), dry_run)
    if not dry_run:
        ledger.set_state("last_processed_asof", state["asof"])
        ledger.set_state("last_run_at", now.isoformat(timespec="seconds"))
    logger.info(f"swing {state['asof']}: value {state['value']}, {len(state['orders'])} orders, rebalanced={state['rebalanced']}")
    return "ok"


# ── Monthly refresh ────────────────────────────────────────────────────────

def retrain(if_due: bool = False, dry_run: bool = False) -> str:
    """Monthly: refit the IPO model on new listings and re-measure the swing rule (its settings never change)."""
    last = ledger.get_state("last_retrain_at")
    if if_due and last and datetime.fromisoformat(last) > datetime.now() - timedelta(days=RETRAIN_EVERY_DAYS):
        logger.info(f"retrain not due (last {last})")
        return "not-due"
    if shutil.disk_usage(ROOT).free < 0.3e9:
        raise OSError("the disk is nearly full: free some space. The current IPO model stays in use")
    with RunLock():
        _retrain_ipo(dry_run)
        try:
            from swing import momentum
            res = momentum.backtest()
            momentum.save(res)
            t = res["stats"]["test"]
            notify(f"📐 Swing rule re-measured, {res['test_from'][:4]} to now: {t['strategy']['cagr_pct']:+}% a year vs "
                   f"{t['basket']['cagr_pct']:+}% for all liquid shares and {t['nifty']['cagr_pct']:+}% for Nifty. "
                   + (f"Orders stay tracking only ({_e('; '.join(res['failed_checks']))})."
                      if res["failed_checks"] else "It still passes its test."), dry_run)
        except Exception as e:
            logger.exception("swing re-measure failed")
            notify(f"⚠️ Swing re-measure failed: <code>{_e(e)}</code>", dry_run)
        if not dry_run:
            ledger.set_state("last_retrain_at", datetime.now().isoformat(timespec="seconds"))
        return "ok"


def _retrain_ipo(dry_run: bool) -> None:
    """Refit the IPO model on the grown history (seconds; walk-forward re-validated)."""
    try:
        from ipo.dataset import DATASET, build
        if not DATASET.exists():
            return
        build()
        from ipo.model import train_all
        m = train_all()
        ev = m["oos"]
        msg = (f"🆕 IPO model refit on {m['train_ipos']} IPOs. Out-of-sample: typical error "
               f"±{ev['model']['mae_pct']} pts (rule of thumb ±{ev['subscription_rule']['mae_pct']}), "
               f"{ev['interval_80_coverage_pct']}% of listings inside the likely range.")
        logger.info(msg)
        notify(msg, dry_run)
    except Exception as e:
        logger.exception("IPO retrain failed")
        notify(f"⚠️ IPO model refit failed: <code>{_e(e)}</code>", dry_run)


def status() -> str:
    from swing import live
    s = live.load_latest() or {}
    return "\n".join([
        f"Swing portfolio: {s.get('value', 'not started')} (started {s.get('started', 'never')}, {len(s.get('holdings', []))} holdings, "
        f"{len(s.get('trades', []))} closed trades)",
        f"Paused: {ledger.get_state('paused') or 'no'}",
        f"Last processed session: {ledger.get_state('last_processed_asof') or 'never'}",
        f"Last monthly refresh: {ledger.get_state('last_retrain_at') or 'never'}"])


def main():
    ap = argparse.ArgumentParser(description="BuzzFlow autonomous agent")
    ap.add_argument("command", choices=["daily", "ipo-midday", "ipo-final", "ipo-snapshot", "retrain", "status", "pause", "resume"])
    ap.add_argument("--force", action="store_true", help="daily: run on weekends / re-run a processed day")
    ap.add_argument("--if-due", action="store_true", help="retrain: only if the last retrain is 28+ days old")
    ap.add_argument("--dry-run", action="store_true", help="print the brief instead of sending; don't save picks")
    args = ap.parse_args()
    _setup_logging()
    try:
        if args.command == "daily":
            daily(args.force, args.dry_run)
        elif args.command == "ipo-midday":
            ipo_midday(args.force, args.dry_run)
        elif args.command == "ipo-final":
            ipo_final(args.force, args.dry_run)
        elif args.command == "ipo-snapshot":
            ipo_snapshot(args.force)
        elif args.command == "retrain":
            retrain(args.if_due, args.dry_run)
        elif args.command == "pause":
            ledger.set_state("paused", "paused manually")
            print("paused")
        elif args.command == "resume":
            ledger.set_state("paused", None)
            print("resumed")
        else:
            print(status())
    except Exception as e:
        logger.exception(f"agent {args.command} failed")
        if args.command in ("daily", "retrain", "ipo-midday", "ipo-final"):
            try:
                notify(f"⚠️ BuzzFlow agent <b>{args.command}</b> failed: <code>{_e(e)}</code>\n"
                       f"Details in logs/agent.log", args.dry_run)
            except Exception:
                logger.exception("could not send failure alert")
        sys.exit(1)


if __name__ == "__main__":
    main()
