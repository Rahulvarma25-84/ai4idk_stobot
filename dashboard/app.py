"""
BuzzFlow Dashboard — Flask REST API
Serves the React dashboard and all data endpoints.
"""

import os
import sys
import logging
from datetime import datetime

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
STATIC_DIR   = os.path.join(BASE_DIR, "static")

# Also support running from project root: python dashboard/app.py
if not os.path.isdir(STATIC_DIR):
    STATIC_DIR = os.path.join(os.getcwd(), "dashboard", "static")

load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

from database import (
    init_db, get_watchlist, get_trade_history, get_latest_scan_results,
    update_watchlist_status, remove_from_watchlist, add_to_watchlist, log_trade,
    cleanup_db
)
from watchlist_engine import WatchlistEngine
from monitoring_engine import MonitoringEngine, _fetch_tech_data
from replacement_engine import ReplacementEngine
from performance_engine import compute_performance
from scoring_engine import MarketRegime
from universe_engine import get_universe_stats, get_universe_df
from alert_engine import AlertEngine
from market_regime_engine import get_market_sentiment, format_sentiment_alert

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

init_db()

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")
CORS(app)

wl  = WatchlistEngine()
mon = MonitoringEngine(
    telegram_token=os.getenv("TELEGRAM_TOKEN"),
    telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID")
)
rep = ReplacementEngine(
    telegram_token=os.getenv("TELEGRAM_TOKEN"),
    telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID")
)

# ── UI ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


# ── Market ─────────────────────────────────────────────────────────────────

@app.route("/api/market")
def market():
    return jsonify(MarketRegime.get())


@app.route("/api/market/sentiment")
def market_sentiment():
    """
    Full multi-signal market sentiment analysis.
    Includes composite score, regime, bearish warning, and all 6 signal scores.
    Pass ?force=1 to bypass 2-hour cache.
    """
    force = request.args.get("force", "0") == "1"
    return jsonify(get_market_sentiment(force=force))


@app.route("/api/health")
def health():
    from database import get_connection
    conn = get_connection()
    try:
        scan_count    = conn.execute("SELECT COUNT(*) FROM scan_results").fetchone()[0]
        closed_count  = conn.execute("SELECT COUNT(*) FROM watchlist WHERE status IN ('CLOSED','EXIT')").fetchone()[0]
        rep_count     = conn.execute("SELECT COUNT(*) FROM replacement_log").fetchone()[0]
        oldest_scan   = conn.execute("SELECT MIN(scanned_at) FROM scan_results").fetchone()[0]
    finally:
        conn.close()

    import os
    db_size_kb = round(os.path.getsize(os.getenv("BUZZFLOW_DB", "buzzflow.db")) / 1024, 1)

    watchlist = get_watchlist()
    active = [w for w in watchlist if w.get("status") not in ("CLOSED", "EXIT")]
    return jsonify({
        "status":                "ok",
        "server_time":           datetime.now().isoformat(),
        "telegram_configured":   bool(os.getenv("TELEGRAM_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")),
        "watchlist_total":       len(watchlist),
        "watchlist_active":      len(active),
        "watchlist_closed":      closed_count,
        "scan_rows_total":       scan_count,
        "scan_rows_latest":      len(get_latest_scan_results(limit=50)),
        "replacement_log_rows":  rep_count,
        "oldest_scan":           oldest_scan,
        "db_size_kb":            db_size_kb,
    })


@app.route("/api/db/cleanup", methods=["POST"])
def db_cleanup():
    """Manual DB cleanup trigger from dashboard."""
    payload = request.json or {}
    deleted = cleanup_db(
        scan_keep_days=int(payload.get("scan_keep_days", 7)),
        closed_watchlist_keep_days=int(payload.get("closed_watchlist_keep_days", 30)),
        replacement_keep_days=int(payload.get("replacement_keep_days", 30)),
    )
    return jsonify({"status": "ok", "deleted": deleted})


@app.route("/api/telegram/test", methods=["POST"])
def telegram_test():
    alert = AlertEngine(
        token=os.getenv("TELEGRAM_TOKEN"),
        chat_id=os.getenv("TELEGRAM_CHAT_ID")
    )
    ok = alert.send("✅ BuzzFlow telegram pipeline test: dashboard-triggered message.")
    if not ok:
        return jsonify({"status": "error", "message": "Telegram send failed. Check token/chat id."}), 500
    return jsonify({"status": "ok", "message": "Telegram test sent."})


# ── Watchlist ──────────────────────────────────────────────────────────────

@app.route("/api/watchlist")
def get_watchlist_api():
    items = get_watchlist()
    enriched = []
    for w in items:
        tech = _fetch_tech_data(w["symbol"]) if w["status"] not in ("CLOSED",) else None
        live = tech["current_price"] if tech else None
        pnl  = round((live - w["entry_price"]) / w["entry_price"] * 100, 2) if live and w["entry_price"] else None
        enriched.append({**w, "live_price": live, "pnl_percent": pnl})
    return jsonify(enriched)


@app.route("/api/watchlist", methods=["POST"])
def add_watchlist():
    d = request.json
    req = ["symbol","entry_price","stop_loss","target"]
    if not all(k in d for k in req):
        return jsonify({"error": f"Required: {req}"}), 400
    ep, sl, tg = float(d["entry_price"]), float(d["stop_loss"]), float(d["target"])
    if sl >= ep:
        return jsonify({"error": "stop_loss must be below entry_price"}), 400
    if tg <= ep:
        return jsonify({"error": "target must be above entry_price"}), 400
    row_id = add_to_watchlist(
        symbol=d["symbol"].upper(), entry_price=ep, stop_loss=sl, target=tg,
        entry_score=d.get("entry_score", 0), confidence=d.get("confidence","medium"),
        company_name=d.get("company_name",""),
        entry_zone_low=d.get("entry_zone_low"), entry_zone_high=d.get("entry_zone_high"),
        breakout_level=d.get("breakout_level"), pullback_level=d.get("pullback_level"),
        risk_capital_pct=d.get("risk_capital_pct", 1.0), qty=d.get("qty", 0),
        notes=d.get("notes","")
    )
    return jsonify({"id": row_id, "message": f"Added {d['symbol']}"}), 201


@app.route("/api/watchlist/<symbol>/status", methods=["PATCH"])
def update_status(symbol):
    d = request.json
    status = d.get("status")
    if status not in ("WATCH","BUY","CAUTION","EXIT","CLOSED","HOLD"):
        return jsonify({"error": "Invalid status"}), 400
    update_watchlist_status(symbol.upper(), status, d.get("notes",""))
    return jsonify({"message": f"{symbol} → {status}"})


@app.route("/api/watchlist/<symbol>/close", methods=["POST"])
def close_position(symbol):
    d = request.json
    exit_price = d.get("exit_price")
    if not exit_price:
        return jsonify({"error": "exit_price required"}), 400
    items = get_watchlist()
    pos = next((w for w in items if w["symbol"] == symbol.upper()), None)
    entry_price = pos["entry_price"] if pos else None
    qty = pos.get("qty", 0) if pos else 0
    pnl = round((float(exit_price) - entry_price) / entry_price * 100, 2) if entry_price else None
    log_trade(symbol=symbol.upper(), action="EXIT", price=float(exit_price),
              qty=qty, exit_reason=d.get("reason","MANUAL"), pnl_percent=pnl,
              notes=d.get("notes",""))
    remove_from_watchlist(symbol.upper())
    return jsonify({"message": f"Closed {symbol}", "pnl_percent": pnl})


@app.route("/api/watchlist/<symbol>", methods=["DELETE"])
def delete_watchlist(symbol):
    """
    For active positions: soft-close (status=CLOSED).
    For already-closed positions: hard delete the row by id.
    Accepts optional ?id=<row_id> to target a specific row.
    """
    from database import hard_delete_watchlist_row
    row_id = request.args.get("id", type=int)

    items = get_watchlist()
    pos = next((w for w in items if w["symbol"] == symbol.upper()), None)

    if pos and pos.get("status") in ("CLOSED", "EXIT"):
        # Already closed — hard delete this specific row
        target_id = row_id or pos["id"]
        hard_delete_watchlist_row(target_id)
    else:
        # Active — soft close
        remove_from_watchlist(symbol.upper())

    return jsonify({"message": f"Removed {symbol}"})


# ── Monitor ────────────────────────────────────────────────────────────────

@app.route("/api/monitor", methods=["POST"])
def run_monitor():
    results = mon.run()
    return jsonify(results)


@app.route("/api/replacement", methods=["POST"])
def run_replacement():
    suggestions = rep.run()
    return jsonify(suggestions)


@app.route("/api/replacement")
def get_replacements():
    """Get latest replacement suggestions from DB."""
    from database import get_connection
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM replacement_log ORDER BY triggered_at DESC LIMIT 20"
        ).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


# ── Scans ──────────────────────────────────────────────────────────────────

@app.route("/api/scans")
def scan_results():
    limit = int(request.args.get("limit", 100))
    return jsonify(get_latest_scan_results(limit))


@app.route("/api/scans/categories")
def scan_categories():
    """
    Available scanner universes for manual runs from dashboard.
    Kept in sync with scanner_v2 SECTOR_MAP keys.
    """
    from scanner_v2 import SECTOR_MAP

    labels = {
        "all": "All Universe",
        "nifty_50": "Nifty 50",
        "banking": "Banking",
        "nifty_it": "Nifty IT",
        "pharma": "Pharma",
        "auto": "Auto",
        "capex": "Capex & Infra",
        "consumption": "Consumption",
        "metals": "Metals",
        "chemicals": "Chemicals",
    }

    options = [{"value": "all", "label": labels["all"]}]
    for key in SECTOR_MAP.keys():
        options.append({"value": key, "label": labels.get(key, key.replace("_", " ").title())})
    return jsonify(options)


@app.route("/api/scans/run", methods=["POST"])
def run_manual_scan():
    """
    Manual scan trigger from dashboard.
    This complements (does not replace) scheduled GitHub automation.
    """
    payload = request.json or {}
    index = str(payload.get("index", "all"))
    min_score = float(payload.get("min_score", 65))
    max_results = int(payload.get("max_results", 20))
    auto_watchlist = bool(payload.get("auto_watchlist", False))
    send_alert = bool(payload.get("alert", False))

    from scanner_v2 import ScannerV2, SECTOR_MAP

    allowed_indices = {"all", *SECTOR_MAP.keys()}
    if index not in allowed_indices:
        return jsonify({"error": f"Invalid index: {index}"}), 400

    scanner = ScannerV2()
    results = scanner.scan(
        index=index,
        min_score=min_score,
        max_results=max_results,
        auto_watchlist=auto_watchlist,
    )

    if send_alert:
        scanner.send_morning_alert(results)

    return jsonify({
        "status": "ok",
        "index": index,
        "min_score": min_score,
        "max_results": max_results,
        "auto_watchlist": auto_watchlist,
        "alert": send_alert,
        "signals_found": len(results),
        "top_symbols": [r.symbol for r in results[:5]],
    })


# ── AI Picks (swing engine v3) ─────────────────────────────────────────────

import json
import threading

_v3_lock = threading.Lock()
_v3_state = {"running": False, "started_at": None, "finished_at": None, "error": None}


def _v3_model_summary():
    from swing.backtest import MODEL_DIR
    meta_path = MODEL_DIR / "swing_meta.json"
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text())
    summ = meta.get("oos_summary", {})
    model = next((v for k, v in summ.items() if k.startswith("New model")), {})
    base = next((v for k, v in summ.items() if k.startswith("Baseline (ATR")), {})
    return {
        "trained_at": meta.get("trained_at"), "oos_period": meta.get("oos_period"),
        "model": model, "baseline": base, "by_year": meta.get("oos_by_year", []),
        "calibration": meta.get("calibration", []), "horizon_days": meta.get("horizon_days"),
    }


@app.route("/api/v3/picks")
def v3_picks():
    from swing.scanner import LATEST_PATH
    latest = json.loads(LATEST_PATH.read_text(encoding="utf-8")) if LATEST_PATH.exists() else None
    return jsonify({"latest": latest, "model": _v3_model_summary(), "scan": dict(_v3_state)})


def _v3_run(capital, risk_pct, top, refresh):
    try:
        from swing.scanner import scan, save_latest
        asof, picks = scan(capital, risk_pct, top, refresh=refresh)
        save_latest(asof, picks, capital, risk_pct)
    except Exception as e:  # surfaced to the UI via /api/v3/scan/status
        logger.exception("v3 scan failed")
        _v3_state["error"] = str(e)
    finally:
        _v3_state["running"] = False
        _v3_state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@app.route("/api/v3/scan", methods=["POST"])
def v3_scan():
    d = request.json or {}
    try:
        capital = float(d.get("capital", 100000))
        risk_pct = float(d.get("risk_pct", 1.0))
        top = int(d.get("top", 5))
    except (TypeError, ValueError):
        return jsonify({"error": "capital, risk_pct and top must be numbers"}), 400
    if not (1000 <= capital <= 1e10 and 0.1 <= risk_pct <= 5 and 1 <= top <= 20):
        return jsonify({"error": "capital ≥ ₹1,000, risk 0.1–5%, top 1–20"}), 400
    with _v3_lock:
        if _v3_state["running"]:
            return jsonify({"error": "A scan is already running"}), 409
        _v3_state.update(running=True, error=None, finished_at=None,
                         started_at=datetime.now().isoformat(timespec="seconds"))
    threading.Thread(target=_v3_run, daemon=True,
                     args=(capital, risk_pct, top, bool(d.get("refresh", True)))).start()
    return jsonify({"status": "started"}), 202


@app.route("/api/v3/ledger")
def v3_ledger():
    from swing import ledger
    return jsonify({
        "record": ledger.record(),
        "active": ledger.trades(["OPEN", "PENDING"]),
        "history": ledger.trades(["CLOSED", "SKIPPED"], limit=30),
        "paused": ledger.get_state("paused"),
        "last_processed": ledger.get_state("last_processed_asof"),
        "last_run_at": ledger.get_state("last_run_at"),
    })


@app.route("/api/v3/pause", methods=["POST"])
def v3_pause():
    from swing import ledger
    on = bool((request.json or {}).get("paused", True))
    ledger.set_state("paused", "paused from dashboard" if on else None)
    return jsonify({"paused": on})


@app.route("/api/v3/scan/status")
def v3_scan_status():
    return jsonify(dict(_v3_state))


# ── Portfolio (mutual funds, SIPs, stocks) ─────────────────────────────────

app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024  # uploads: CAS PDFs / holdings files
_pf_state = {"running": False, "job": None, "finished_at": None, "error": None, "result": None}
_pf_lock = threading.Lock()


def _pf_job(name, fn):
    """Run slow portfolio work (SIP backfill, CAS parsing) off the request thread."""
    with _pf_lock:
        if _pf_state["running"]:
            return False
        _pf_state.update(running=True, job=name, error=None, result=None, finished_at=None)

    def run():
        try:
            _pf_state["result"] = fn()
        except Exception as e:
            logger.exception(f"portfolio job {name} failed")
            _pf_state["error"] = str(e)
        finally:
            _pf_state["running"] = False
            _pf_state["finished_at"] = datetime.now().isoformat(timespec="seconds")

    threading.Thread(target=run, daemon=True).start()
    return True


def _pf_sync():
    from money import portfolio as pf
    made = pf.generate_sip_installments()
    s = pf.summary()
    pf.save_snapshot(s)
    return {"installments": len(made)}


@app.route("/api/money/summary")
def money_summary():
    from money import portfolio as pf
    s = pf.summary()
    s["history"] = pf.snapshots(400)
    s["job"] = dict(_pf_state)
    return jsonify(s)


@app.route("/api/money/job")
def money_job():
    return jsonify(dict(_pf_state))


@app.route("/api/money/sync", methods=["POST"])
def money_sync():
    if not _pf_job("sync", _pf_sync):
        return jsonify({"error": "Another portfolio task is running"}), 409
    return jsonify({"status": "started"}), 202


@app.route("/api/money/schemes")
def money_schemes():
    from money.nav import search_schemes
    q = (request.args.get("q") or "").strip()
    return jsonify(search_schemes(q) if len(q) >= 3 else [])


def _date_arg(v, field):
    from datetime import date as _date
    try:
        return _date.fromisoformat(str(v))
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a date (YYYY-MM-DD)")


@app.route("/api/money/sips", methods=["POST"])
def money_add_sip():
    from money import portfolio as pf
    from money.nav import latest_navs
    d = request.json or {}
    try:
        code, amount, day = int(d.get("code")), float(d.get("amount")), int(d.get("day"))
        start = _date_arg(d.get("start"), "start")
        end = _date_arg(d["end"], "end") if d.get("end") else None
        navs = latest_navs()
        row = navs[navs["code"] == code]
        if row.empty:
            raise ValueError(f"unknown scheme code {code}")
        if not (100 <= amount <= 1e8 and 1 <= day <= 31):
            raise ValueError("amount ₹100–₹10 crore, day 1–31")
        sid = pf.add_sip(code, row["name"].iloc[0], amount, day, start, end)
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    _pf_job("sync", _pf_sync)  # backfill past installments in the background
    return jsonify({"id": sid}), 201


@app.route("/api/money/sips/<int:sid>/stop", methods=["POST"])
def money_stop_sip(sid):
    from money import portfolio as pf
    return jsonify({"ok": pf.stop_sip(sid)})


@app.route("/api/money/sips/<int:sid>", methods=["DELETE"])
def money_delete_sip(sid):
    from money import portfolio as pf
    return jsonify({"ok": pf.delete_sip(sid)})


@app.route("/api/money/lumpsum", methods=["POST"])
def money_lumpsum():
    from money import portfolio as pf
    from money.nav import latest_navs
    d = request.json or {}
    try:
        code, amount = int(d.get("code")), float(d.get("amount"))
        when = _date_arg(d.get("date"), "date")
        navs = latest_navs()
        row = navs[navs["code"] == code]
        if row.empty or amount <= 0:
            raise ValueError("unknown scheme or non-positive amount")
        t = pf.add_lumpsum(code, row["name"].iloc[0], when, amount, sell=bool(d.get("sell")))
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(t), 201


@app.route("/api/money/stocks", methods=["POST"])
def money_add_stock():
    from money import importers, portfolio as pf
    d = request.json or {}
    try:
        qty, avg = float(d.get("qty")), float(d.get("avg_price"))
        if qty <= 0 or avg <= 0:
            raise ValueError("quantity and average price must be positive")
        hit = importers.resolve_symbol(None, d.get("symbol"), None, importers.equity_list())
        if not hit:
            raise ValueError(f"'{d.get('symbol')}' isn't an NSE symbol")
        pf.upsert_stock(hit[0], qty, avg, isin=hit[1])
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"symbol": hit[0]}), 201


@app.route("/api/money/stocks/<int:hid>", methods=["DELETE"])
def money_delete_stock(hid):
    from money import portfolio as pf
    return jsonify({"ok": pf.delete_stock(hid)})


@app.route("/api/money/import/stocks", methods=["POST"])
def money_import_stocks():
    from money import importers
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".csv", ".xlsx", ".xls")):
        return jsonify({"error": "Upload the holdings file (.xlsx or .csv)"}), 400
    try:
        res = importers.import_holdings(f.read(), f.filename, source="groww")
    except Exception as e:
        logger.exception("holdings import failed")
        return jsonify({"error": f"Couldn't read that file: {e}"}), 400
    return jsonify(res)


@app.route("/api/money/import/cas", methods=["POST"])
def money_import_cas():
    from money import importers
    f, password = request.files.get("file"), request.form.get("password", "")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Upload the CAS PDF"}), 400
    data = f.read()

    def job():
        res = importers.import_cas(data, password)
        res.update(_pf_sync())
        return res

    if not _pf_job("cas", job):
        return jsonify({"error": "Another portfolio task is running"}), 409
    return jsonify({"status": "started"}), 202


@app.route("/api/money/settings", methods=["POST"])
def money_settings():
    from money import portfolio as pf
    v = (request.json or {}).get("target_equity_pct")
    try:
        v = None if v in (None, "") else float(v)
        if v is not None and not 0 <= v <= 100:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "target must be 0–100"}), 400
    pf.set_setting("target_equity_pct", v)
    return jsonify({"target_equity_pct": v})


# ── IPOs ───────────────────────────────────────────────────────────────────

_ipo_state = {"running": False, "finished_at": None, "error": None}
_ipo_lock = threading.Lock()


@app.route("/api/ipo")
def ipo_overview():
    from ipo import analyze
    from ipo.model import META
    meta = json.loads(META.read_text(encoding="utf-8")) if META.exists() else None
    try:
        record = analyze.track_record("final")
    except Exception:
        record = None
    return jsonify({"latest": analyze.load_latest(), "model": meta, "record": record, "job": dict(_ipo_state)})


def _ipo_refresh():
    try:
        from ipo import analyze
        analyze.run(record=False)
    except Exception as e:
        logger.exception("IPO refresh failed")
        _ipo_state["error"] = str(e)
    finally:
        _ipo_state["running"] = False
        _ipo_state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@app.route("/api/ipo/refresh", methods=["POST"])
def ipo_refresh():
    from ipo.model import META
    if not META.exists():
        return jsonify({"error": "The IPO model isn't trained yet (python -m ipo.dataset, then python -m ipo.model)"}), 409
    with _ipo_lock:
        if _ipo_state["running"]:
            return jsonify({"error": "Already refreshing"}), 409
        _ipo_state.update(running=True, error=None, finished_at=None)
    threading.Thread(target=_ipo_refresh, daemon=True).start()
    return jsonify({"status": "started"}), 202


@app.route("/api/ipo/job")
def ipo_job():
    return jsonify(dict(_ipo_state))


# ── Performance ────────────────────────────────────────────────────────────

@app.route("/api/performance")
def performance():
    return jsonify(compute_performance())


@app.route("/api/trades")
def trades():
    symbol = request.args.get("symbol")
    return jsonify(get_trade_history(symbol))


@app.route("/api/universe")
def universe():
    """Universe stats + optional filtered list."""
    category = request.args.get("category")
    cap_tier = request.args.get("cap_tier")
    if category or cap_tier:
        df = get_universe_df(cap_tier=cap_tier, category=category)
        return jsonify(df.to_dict(orient="records"))
    return jsonify(get_universe_stats())


if __name__ == "__main__":
    port = int(os.getenv("DASHBOARD_PORT", 5000))
    # Local-only by default: the dashboard has no login. Set DASHBOARD_HOST=0.0.0.0
    # only on a trusted network.
    app.run(debug=False, host=os.getenv("DASHBOARD_HOST", "127.0.0.1"), port=port)
