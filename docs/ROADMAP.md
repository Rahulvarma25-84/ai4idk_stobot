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

## Phase 1 — Swing engine you can verify  *(second engine, now in forward test)*

Done
- **Prices without survivorship bias** (`swing/bhav.py`): NSE's own daily files since 2020,
  including companies later delisted, adjusted for splits, bonuses and demergers.
- **Weekly momentum rule** (`swing/momentum.py`): up to 15 liquid shares in an uptrend near
  their 1-year high, ranked by 6- and 12-month gain per unit of volatility; fewer when the
  market weakens. Settings were chosen on 2017–2022; 2023 onwards is the test period.
- **One trading engine** for the backtest and the live paper portfolio (`swing/live.py`):
  next-open fills, whole shares, Groww's fees, no fills on locked-circuit days. A rebalance
  counts only if it was published before that open.
- **Pass marks in code**: four of them. Result (`reports/momentum_backtest.md`, 2023–2026,
  after costs, delisted shares included): 22.6% a year vs 17.5% for all liquid shares and
  8.6% for Nifty, worst fall 28%. It passed three and **failed one**: it beat 10 of 12 random
  rankings, not 11. So its orders are shown as "tracking only", and a later re-test can't
  clear that by luck.

Retired
- The first engine (LightGBM on daily features, `swing/backtest.py`, `scanner.py`): its
  picks looked good one by one, but run as a real Rs 1 lakh account it lost 21% in 2025
  and 8% in 2026.
  Its report stays in `reports/swing_backtest.md`.

Next
- Judge the rule on its live paper record after at least 6 months of rebalances. Do not
  retune the rule on 2023+ data: only live results are fully unseen from here.
- Replace `scanner_v2.py` in GitHub Actions, whose score showed no predictive power.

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

## Phase 3 — IPO analyser  *(second version done)*

Done (`ipo/`, dashboard IPOs tab, `/ipo` in Telegram, two closing-day alerts)
- NSE issue pages: terms, lot size, subscription by category; NSE listing-day prices
  (unadjusted). Cached once per listed issue.
- Mainboard model: average of small boosted trees and a linear model on log subscription,
  trained on the last 4 years. Every month is predicted from earlier listings only.
  Result (2024–2026, 312 IPOs): typical error ±13.6 pts vs ±14.9 for the subscription
  rule of thumb, rank correlation 0.76 vs 0.70. Report: `reports/ipo_backtest.md`.
- Calls by confidence. "Strong apply" (90%+): 135 calls, 94% listed above issue, average
  +35%. "Skip" (under 50%): 43% listed above issue, average −1.6%.
- Closing-day timing. Institutions bid in the last hours and lock at 4 pm; UPI mandates
  stay open until 5 pm. So: 14:30 alert says what to apply for, 16:08 final call says
  whether to approve or cancel the mandate. The tested accuracy is for final numbers.
- An early weak reading is shown as "too early", never "skip": in the stress test about
  half of the IPOs that looked weak early still listed higher.
- Before bidding opens there is no call. Issue size, price band, issue type, market trend
  and recent listings were tested on the same 312 IPOs: rank correlation about 0, slightly
  worse than quoting the average.
- Per IPO: gain range, similar past IPOs, the rule of thumb and any disagreement with it,
  retail allotment odds, expected rupees per application. SME: base rates only.
- Live record: every final call is stored and scored on listing day. Subscription is
  saved every 30 minutes, because NSE keeps no intraday history.

Next
- After a few months of saved snapshots: measure early calls on real partial bids instead
  of the simulated ones in the report.
- The limit on income is allotment, not accuracy: about Rs 10,000 per PAN per year at one
  retail lot per IPO.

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
