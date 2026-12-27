"""
Portfolio from the command line.

    python -m money summary
    python -m money search "parag flexi"
    python -m money add-sip 122639 5000 --day 5 --start 2023-01-05
    python -m money sips | stop-sip ID | delete-sip ID
    python -m money sync                       # record due SIP installments, save today's snapshot
    python -m money import-stocks holdings.xlsx  # Groww (or other broker) holdings export
    python -m money import-cas cas.pdf --password ABCDE1234F
    python -m money add-stock RELIANCE 10 2450
    python -m money target-equity 70           # optional allocation target (percent)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from swing.data import ROOT

load_dotenv(ROOT / ".env")


def _inr(x) -> str:
    return "-" if x is None else f"₹{x:,.0f}"


def print_summary(s: dict) -> None:
    t = s["totals"]
    print(f"As of {s['asof']}: value {_inr(t['value'])} · invested {_inr(t['invested'])} · "
          f"gain {_inr(t['gain'])} ({t['gain_pct'] if t['gain_pct'] is not None else '-'}%)")
    if s["mf"]["holdings"]:
        print(f"\nMutual funds {_inr(s['mf']['value'])} (XIRR {s['mf']['xirr'] if s['mf']['xirr'] is not None else 'n/a'}%)")
        for r in s["mf"]["holdings"]:
            print(f"  {r['scheme'][:60]:<60} {_inr(r['value']):>12} {r['gain_pct'] or 0:>7.1f}%  "
                  f"XIRR {r['xirr'] if r['xirr'] is not None else 'n/a'}")
    if s["stocks"]["holdings"]:
        print(f"\nStocks {_inr(s['stocks']['value'])}")
        for r in s["stocks"]["holdings"]:
            print(f"  {r['symbol']:<14} {r['qty']:>8g} @ {r['avg_price']:>9.2f}  ltp {r['ltp'] or 0:>9.2f}  "
                  f"{_inr(r['value']):>12} {r['gain_pct'] or 0:>7.1f}%")
    if s["allocation"]:
        print("\nAllocation: " + " · ".join(f"{k} {v}%" for k, v in s["allocation"].items()))
    if s["upcoming_sips"]:
        print("Next SIPs: " + " · ".join(f"{u['date']} {u['scheme'][:30]} {_inr(u['amount'])}" for u in s["upcoming_sips"][:5]))
    for c in s["checks"]:
        print(f"[{c['level']}] {c['text']}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="BuzzFlow portfolio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary").add_argument("--json", action="store_true")
    sub.add_parser("search").add_argument("query")
    a = sub.add_parser("add-sip")
    a.add_argument("code", type=int)
    a.add_argument("amount", type=float)
    a.add_argument("--day", type=int, required=True)
    a.add_argument("--start", required=True, help="YYYY-MM-DD of the first installment")
    a.add_argument("--end")
    sub.add_parser("sips")
    sub.add_parser("stop-sip").add_argument("id", type=int)
    sub.add_parser("delete-sip").add_argument("id", type=int)
    sub.add_parser("sync")
    sub.add_parser("import-stocks").add_argument("file")
    c = sub.add_parser("import-cas")
    c.add_argument("file")
    c.add_argument("--password", required=True)
    s = sub.add_parser("add-stock")
    s.add_argument("symbol")
    s.add_argument("qty", type=float)
    s.add_argument("avg_price", type=float)
    sub.add_parser("target-equity").add_argument("pct", type=float, nargs="?")
    args = ap.parse_args()

    from money import importers, nav, portfolio as pf
    if args.cmd == "summary":
        s = pf.summary()
        print(json.dumps(s, indent=1, default=str) if args.json else "", end="")
        if not args.json:
            print_summary(s)
    elif args.cmd == "search":
        for r in nav.search_schemes(args.query):
            print(f"{r['code']:>7}  {r['name']}  (NAV {r['nav']} on {r['nav_date']})")
    elif args.cmd == "add-sip":
        match = nav.latest_navs()
        row = match[match["code"] == args.code]
        if row.empty:
            sys.exit(f"Unknown scheme code {args.code}. Find it with: python -m money search \"fund name\"")
        sid = pf.add_sip(args.code, row["name"].iloc[0], args.amount, args.day, date.fromisoformat(args.start),
                         date.fromisoformat(args.end) if args.end else None)
        made = pf.generate_sip_installments()
        print(f"SIP {sid} added: {row['name'].iloc[0]} ₹{args.amount:,.0f} on day {args.day}. "
              f"Recorded {len(made)} past installments.")
    elif args.cmd == "sips":
        for r in pf.sips():
            print(f"{r['id']:>3} {'active ' if r['active'] else 'stopped'} {r['scheme'][:55]:<55} "
                  f"₹{r['amount']:,.0f} day {r['day']} from {r['start_date']}" + (f" to {r['end_date']}" if r['end_date'] else ""))
    elif args.cmd == "stop-sip":
        print("stopped" if pf.stop_sip(args.id) else "no such SIP")
    elif args.cmd == "delete-sip":
        print("deleted" if pf.delete_sip(args.id) else "no such SIP")
    elif args.cmd == "sync":
        made = pf.generate_sip_installments()
        s = pf.summary()
        pf.save_snapshot(s)
        print(f"{len(made)} SIP installments recorded; snapshot saved ({_inr(s['totals']['value'])})")
    elif args.cmd == "import-stocks":
        p = Path(args.file)
        print(json.dumps(importers.import_holdings(p.read_bytes(), p.name), indent=1))
    elif args.cmd == "import-cas":
        print(json.dumps(importers.import_cas(Path(args.file).read_bytes(), args.password), indent=1))
    elif args.cmd == "add-stock":
        pf.upsert_stock(args.symbol, args.qty, args.avg_price)
        print("saved")
    elif args.cmd == "target-equity":
        pf.set_setting("target_equity_pct", args.pct)
        print(f"target equity: {args.pct if args.pct is not None else 'cleared'}")


if __name__ == "__main__":
    main()
