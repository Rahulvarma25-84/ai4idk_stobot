# BuzzFlow v3: personal money manager — roadmap

Goal: one app that knows everything you own, tells you what to do with it each day,
and earns your trust by showing its measured track record next to every suggestion.

Principles

1. **Evidence before advice.** No recommendation reaches you unless the rule behind it
   was tested out-of-sample (walk-forward, net of costs). Every pick shows its
   calibrated probability and the system's live track record.
2. **Your data stays yours.** Holdings, SIPs and trades live in a local SQLite file
   that is never committed and never uploaded to CI caches. The GitHub repo is public.
3. **Risk first.** Position size comes from how much you can lose, not how much you
   hope to make. Swing trading is capped to a slice of net worth you choose.
4. **Sitting out is a valid output.** If nothing has positive expected value, say so.

---

## Phase 1 — Swing engine you can verify  *(in progress)*

Done
- `swing/data.py` 10-year adjusted price store for the 748-stock universe (incremental refresh).
- `swing/features.py` one feature module for backtest *and* live scanning, including an
  exact replica of the v2 entry score (verified to 2 decimals against `ScoringEngine`).
- `swing/labels.py` realistic trade simulation: next-day-open entry, gap handling,
  stop-first on ambiguous days, 15-day max hold, Indian delivery costs.
- `swing/backtest.py` walk-forward evaluation (2020→today, yearly folds, purged), baseline
  comparison, ranking/decile tables, probability calibration, per-year stability.
- `swing/scanner.py` live picks with calibrated chance of target, expected R,
  risk-based position size and plain-language reasons.
- Report: `reports/swing_backtest.md`.

- `swing/ledger.py` + `swing/agent.py` forward-test ledger and scheduled agent: every
  published pick is paper-traded with the backtest's rules; kill switch; monthly retrain.

Next
- Portfolio-level simulation (capital limits, concurrent positions, drawdown).
- Model work, one hypothesis at a time and recorded in the report:
  separate stock selection (cross-sectional) from market timing (regime gate);
  add earnings-date and corporate-event data; add fundamentals.
- Replace `scanner_v2.py` in GitHub Actions / Telegram / dashboard once the
  forward test agrees with the backtest.

## Phase 2 — Portfolio, SIPs and goals  *(first version done)*

Done (`money/`, dashboard Portfolio tab, `/portfolio` in Telegram)
- Mutual funds: CAMS/KFintech CAS PDF import (full transaction history), official AMFI
  NAVs, FIFO cost, XIRR per fund and overall (withheld under one year).
- SIPs entered by hand: past installments filled in at each due date's AMFI NAV
  (estimates until a CAS import replaces them); upcoming-SIP cash reminder.
- Stocks: Groww holdings import (other broker CSVs work), manual entry, last-close value.
- Checks: single-stock and sector concentration, deep losers, Regular-plan funds,
  same-category duplicates, drift from an optional equity target.
- Daily snapshot and evening Telegram summary.

Still to do

- Holdings across mutual funds, stocks, ETFs, FDs, PPF/EPF, gold, cash.
- Mutual fund NAVs from AMFI's official daily file (free, all schemes, ISIN-keyed).
- Import paths: CAMS/KFintech consolidated account statement (CAS), broker holdings
  export, or manual entry.
- SIP calendar and reminders, missed-SIP detection, step-up suggestions.
- Returns that mean something: XIRR per holding, per goal and overall; benchmark compare.
- Allocation (equity/debt/gold, large/mid/small, sector), MF portfolio overlap,
  expense-ratio drag, regular → direct plan savings.
- Tax view: holding periods, STCG/LTCG estimate, LTCG-exemption harvesting window.

## Phase 3 — IPO analyser  *(first version done)*

Done (`ipo/`, dashboard IPOs tab, `/ipo` in Telegram, 14:30 last-day alert)
- NSE issue pages: terms, lot size, final consolidated subscription by category; NSE
  listing-day prices (unadjusted). Cached once per listed issue.
- Mainboard model (quantile LightGBM, small trees, last 4 years of IPOs) validated
  year by year against the subscription rule of thumb; report in `reports/ipo_backtest.md`.
  Result (2024–2026, 312 IPOs): roughly level with the rule of thumb (error ±15.2 vs
  ±15.5 pts, rank correlation 0.70 vs 0.69), so both are shown side by side and
  disagreements are flagged. Ranges are stretched by a factor learned on each training
  window's last year: 79% of listings fell inside the 80% range.
- Per IPO: listing-gain range, chance of listing above issue, similar past IPOs,
  retail allotment odds, expected profit per application. SME: base rates only.
- Every post-close estimate is stored and scored on listing day (live record).

Original plan

- Data: issue details (size, price band, fresh vs OFS, lot size, financials) and
  day-by-day subscription by category (QIB / NII / retail).
- Historical dataset of mainboard IPOs with listing-day outcomes to train and
  backtest a listing-gain model; QIB demand is the main signal, grey-market premium
  only as an optional, clearly-labelled unofficial input.
- Output per IPO: probability of listing above issue price, expected listing-gain range,
  **allotment probability** for your category, and the resulting expected rupee profit
  per application, so a "great" IPO you have a 2% chance of getting is shown as such.
- Final apply/skip verdict on the last bidding day, when subscription is known.

## Phase 4 — Money-manager layer

- Investment policy: goals and deadlines, risk profile, target allocation, the share of
  net worth allowed for swing trading, max risk per trade, drawdown stop for trading.
- Daily brief (Telegram + dashboard): market regime, portfolio value and drift,
  SIPs due, swing picks sized to your trading capital, exits on open positions,
  IPO verdicts, tax actions.
- Rebalancing suggestions when allocation drifts past bands.

---

Not investment advice. Advising other people for a fee in India requires SEBI
registration as an Investment Adviser; this app is built for personal use.
