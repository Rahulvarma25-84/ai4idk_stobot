"""
BuzzFlow agent: the autonomous daily loop.

    python -m swing.agent daily            # evening run (scheduled 18:30 and 21:30 IST, Mon-Fri)
    python -m swing.agent daily --force    # run even on a weekend / already-processed day
    python -m swing.agent ipo-midday       # 14:30 IST: IPOs whose bidding closes today
    python -m swing.agent retrain --if-due # monthly retrain with a promotion gate
    python -m swing.agent status           # print the paper record
    python -m swing.agent pause | resume

The evening run has three independent sections, each done once per day so the
scheduler can retry freely: swing picks (paper-traded with the backtest's exact
rules), the portfolio (SIP installments, snapshot, checks) and IPOs. It never
places orders.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv

from swing.data import CACHE_DIR, NIFTY, ROOT, get_prices
from swing import ledger

load_dotenv(ROOT / ".env")
IST = ZoneInfo("Asia/Kolkata")
LOG_DIR = ROOT / "logs"
LOCK = CACHE_DIR / "agent.lock"
MODEL_DIR = ROOT / "models"
logger = logging.getLogger("swing.agent")

# Kill switch: pause new picks if the last 20 closed paper trades average worse
# than this many R. Backtest mean is about +0.11R; a 20-trade mean this low
# happens by chance only around 5% of the time.
KILL_SWITCH_R = -0.25
RETRAIN_EVERY_DAYS = 28


def settings() -> dict:
    return {"capital": float(os.getenv("SWING_CAPITAL", 100000)),
            "risk_pct": float(os.getenv("SWING_RISK_PCT", 1.0)),
            "top": int(os.getenv("SWING_TOP", 5))}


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


# ── Brief formatting ───────────────────────────────────────────────────────

def _e(s) -> str:
    return html.escape(str(s))


def _sym(s: str) -> str:
    return _e(s.replace(".NS", ""))


def _market_line(prices: pd.DataFrame) -> str:
    n = prices[prices["ticker"] == NIFTY].sort_values("date")["close"]
    if len(n) < 50:
        return ""
    last = n.iloc[-1]
    vs50 = (last / n.tail(50).mean() - 1) * 100
    ch20 = (last / n.iloc[-21] - 1) * 100
    mood = "above" if vs50 >= 0 else "below"
    return f"Nifty {last:,.0f} · {abs(vs50):.1f}% {mood} its 50-day average · {ch20:+.1f}% in 1 month"


def build_brief(asof: str, events: list, open_trades: list, picks: list, rec: dict,
                backtest: dict, paused: str | None, held: dict | None = None) -> str:
    held = held or {}
    L = [f"📊 <b>BuzzFlow evening brief</b> — prices as of {_e(asof)}"]
    closed = [e for e in events if e["status"] == "CLOSED"]
    entered = [e for e in events if e["previous_status"] == "PENDING" and e["status"] in ("OPEN", "CLOSED")]
    skipped = [e for e in events if e["status"] == "SKIPPED"]
    if entered:
        L += ["", "<b>Entered (paper) at today's open</b>"]
        L += [f"▶️ {_sym(e['symbol'])} @ ₹{e['entry_price']:,.2f}" for e in entered]
    if skipped:
        L += ["", "<b>Skipped</b> (opened beyond stop/target)"]
        L += [f"⏭ {_sym(e['symbol'])} opened ₹{e['entry_price']:,.2f}" for e in skipped]
    if closed:
        L += ["", "<b>Closed</b>"]
        icon = {"TARGET": "✅", "STOP": "🛑", "TIME": "⏱"}
        for e in closed:
            L.append(f"{icon.get(e['outcome'], '•')} {_sym(e['symbol'])} {e['outcome'].lower()} "
                     f"{e['net_return'] * 100:+.1f}% ({e['r_multiple']:+.2f}R) in {e['days_held']} days")
    if open_trades:
        L += ["", f"<b>Open paper trades ({len(open_trades)})</b>"]
        for t in open_trades:
            L.append(f"• {_sym(t['symbol'])} {t['net_return'] * 100:+.1f}% · day {t['days_held']}/15 · "
                     f"stop ₹{t['stop_loss']:,.0f} · target ₹{t['target']:,.0f}")
    L.append("")
    if paused:
        L += [f"⏸ <b>New picks paused</b>: {_e(paused)}", "Send /resume in Telegram to restart."]
    elif not picks:
        L.append("No pick has positive expected value for tomorrow. Sitting out is a position.")
    else:
        L.append(f"<b>Picks for the next session ({len(picks)})</b>")
        for i, p in enumerate(picks, 1):
            L.append(f"{i}. <b>{_sym(p.symbol)}</b> ({_e(p.sector)}) buy near ₹{p.close:,.2f} · "
                     f"stop ₹{p.stop_loss:,.2f} ({p.stop_pct}%) · target ₹{p.target:,.2f} (+{p.target_pct}%) · "
                     f"{p.p_target}% chance · {p.qty} sh"
                     + (f" · <i>you already hold {held[p.symbol.replace('.NS', '')]:g}</i>"
                        if p.symbol.replace(".NS", "") in held else ""))
        L.append("<i>Skip any pick that opens beyond its stop or target.</i>")
    L.append("")
    if rec.get("closed"):
        L.append(f"<b>Paper record</b>: {rec['closed']} closed · win {rec['win_rate']}% · "
                 f"avg {rec['avg_net_return_pct']:+.2f}%/trade · {rec['total_R']:+.1f}R total")
        L.append(f"Backtest: win {backtest.get('win_rate')}% · avg {backtest.get('avg_net_return_pct'):+.2f}%/trade")
    else:
        L.append(f"Paper record starts with these picks. Backtest: win {backtest.get('win_rate')}% · "
                 f"avg {backtest.get('avg_net_return_pct'):+.2f}%/trade.")
    L.append("<i>Paper trading only. Not investment advice.</i>")
    return "\n".join(L)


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


def _held() -> dict:
    try:
        from money.portfolio import stock_holdings
        out = {}
        for h in stock_holdings():
            out[h["symbol"]] = out.get(h["symbol"], 0) + h["qty"]
        return out
    except Exception:
        logger.exception("couldn't read stock holdings")
        return {}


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


def ipo_midday(force: bool = False, dry_run: bool = False) -> str:
    """Last-day alert: IPOs whose bidding closes today, with live subscription."""
    now = datetime.now(IST)
    today = now.date().isoformat()
    if now.weekday() >= 5 and not force:
        return "weekend"
    if ledger.get_state("last_ipo_midday_date") == today and not force:
        return "already-sent"
    if now.time() > datetime.strptime("16:45", "%H:%M").time() and not force:
        logger.info("ipo midday: too late for today's UPI mandate cut-off, skipping")
        return "too-late"
    from ipo.model import META
    if not META.exists():
        logger.warning("ipo midday: no IPO model; run python -m ipo.dataset and python -m ipo.model")
        return "no-model"
    from ipo import analyze
    analyses, meta, _ = analyze.run(record=not dry_run)
    closing = [a for a in analyses if a["status"] == "open" and a.get("close_date") == today]
    if closing:
        text = analyze.format_report(closing, meta).replace("🆕 IPO watch", "⏰ IPOs closing today (UPI mandate by 5 pm)", 1)
        notify(text, dry_run)
    if not dry_run:
        ledger.set_state("last_ipo_midday_date", today)
    logger.info(f"ipo midday: {len(closing)} closing today")
    return "ok"


def _swing_section(now: datetime, force: bool, dry_run: bool) -> str:
    prices = get_prices(max_age_hours=0)
    # During market hours Yahoo's latest daily bar is incomplete: ignore it.
    if now.weekday() < 5 and now.time() < datetime.strptime("16:00", "%H:%M").time():
        prices = prices[prices["date"] < pd.Timestamp(now.date())]
    asof_ts = prices.loc[prices["ticker"] == NIFTY, "date"].max()
    asof = asof_ts.strftime("%Y-%m-%d")

    if (now.date() - asof_ts.date()).days > 5:
        msg = f"⚠️ BuzzFlow: price data is stale (latest {asof}). No picks published today."
        logger.warning(msg)
        notify(msg, dry_run)
        return "stale"
    if ledger.get_state("last_processed_asof") == asof and not force:
        logger.info(f"session {asof} already processed")
        return "already-processed"

    events = ledger.update(prices)
    rec = ledger.record()
    paused = ledger.get_state("paused")
    if not paused and rec.get("last20_avg_R") is not None and rec["last20_avg_R"] < KILL_SWITCH_R:
        paused = (f"last 20 paper trades averaged {rec['last20_avg_R']:+.2f}R, "
                  f"well below the backtest's +0.11R")
        ledger.set_state("paused", paused)
        logger.warning(f"kill switch: {paused}")

    from swing.scanner import load_model, save_latest, scan
    cfg = settings()
    picks = []
    if not paused:
        _, picks = scan(cfg["capital"], cfg["risk_pct"], cfg["top"], prices=prices)
    _, meta = load_model()
    if not dry_run:
        ledger.add_picks(asof, picks, meta.get("trained_at", ""))
        save_latest(asof, picks, cfg["capital"], cfg["risk_pct"])
    backtest = next((v for k, v in meta["oos_summary"].items() if k.startswith("New model")), {})
    brief = build_brief(asof, events, ledger.trades(["OPEN"]), picks, rec, backtest, paused, _held())
    market = _market_line(prices)
    if market:
        brief = brief.replace("\n", f"\n{_e(market)}\n", 1)
    notify(brief, dry_run)
    if not dry_run:
        ledger.set_state("last_processed_asof", asof)
        ledger.set_state("last_run_at", now.isoformat(timespec="seconds"))
    logger.info(f"processed {asof}: {len(events)} trade updates, {len(picks)} new picks")
    return "ok"


# ── Monthly retrain with promotion gate ────────────────────────────────────

def retrain(if_due: bool = False, dry_run: bool = False) -> str:
    last = ledger.get_state("last_retrain_at")
    if if_due and last and datetime.fromisoformat(last) > datetime.now() - timedelta(days=RETRAIN_EVERY_DAYS):
        logger.info(f"retrain not due (last {last})")
        return "not-due"
    with RunLock():
        backup = MODEL_DIR / "previous"
        backup.mkdir(parents=True, exist_ok=True)
        for f in ("swing_lgbm.txt", "swing_meta.json"):
            if (MODEL_DIR / f).exists():
                shutil.copy2(MODEL_DIR / f, backup / f)
        old = json.loads((backup / "swing_meta.json").read_text()) if (backup / "swing_meta.json").exists() else None

        logger.info("retraining (about 12 minutes)...")
        res = subprocess.run([sys.executable, "-m", "swing.backtest", "--rebuild"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if res.returncode != 0:
            for f in ("swing_lgbm.txt", "swing_meta.json"):
                if (backup / f).exists():
                    shutil.copy2(backup / f, MODEL_DIR / f)
            tail = (res.stderr or res.stdout)[-600:]
            notify(f"⚠️ BuzzFlow retrain failed; kept the current model.\n<code>{_e(tail)}</code>", dry_run)
            return "failed"

        new = json.loads((MODEL_DIR / "swing_meta.json").read_text())
        pick = lambda m: next((v for k, v in m["oos_summary"].items() if k.startswith("New model")), {})
        n, o = pick(new), pick(old) if old else None
        worse = o is not None and (n.get("avg_R", 0) < o.get("avg_R", 0) - 0.03
                                   or (n.get("profit_factor") or 0) < 1.0)
        if worse:
            for f in ("swing_lgbm.txt", "swing_meta.json"):
                shutil.copy2(backup / f, MODEL_DIR / f)
            verdict = (f"⚠️ New model tested worse (avg {n.get('avg_R')}R, PF {n.get('profit_factor')}) "
                       f"than the current one ({o.get('avg_R')}R, PF {o.get('profit_factor')}). Kept the current model.")
        else:
            verdict = (f"🧠 New model is live. Out-of-sample: target hit {n.get('target_hit_rate')}%, "
                       f"win {n.get('win_rate')}%, avg {n.get('avg_net_return_pct'):+.2f}%/trade, PF {n.get('profit_factor')}.")
        ledger.set_state("last_retrain_at", datetime.now().isoformat(timespec="seconds"))
        notify(verdict, dry_run)
        logger.info(verdict)
        _retrain_ipo(dry_run)
        return "kept-old" if worse else "promoted"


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
    rec = ledger.record()
    lines = [f"Paper record: {json.dumps(rec)}",
             f"Paused: {ledger.get_state('paused') or 'no'}",
             f"Last processed session: {ledger.get_state('last_processed_asof') or 'never'}",
             f"Last retrain: {ledger.get_state('last_retrain_at') or 'never'}"]
    for t in ledger.trades(["OPEN", "PENDING"]):
        lines.append(f"  {t['status']:<7} {t['symbol']:<14} since {t['signal_date']} "
                     f"stop {t['stop_loss']:.2f} target {t['target']:.2f}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="BuzzFlow autonomous agent")
    ap.add_argument("command", choices=["daily", "ipo-midday", "retrain", "status", "pause", "resume"])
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
        if args.command in ("daily", "retrain", "ipo-midday"):
            try:
                notify(f"⚠️ BuzzFlow agent <b>{args.command}</b> failed: <code>{_e(e)}</code>\n"
                       f"Details in logs/agent.log", args.dry_run)
            except Exception:
                logger.exception("could not send failure alert")
        sys.exit(1)


if __name__ == "__main__":
    main()
