# BuzzFlow swing engine: walk-forward backtest

Generated 2026-12-27 01:40. Out-of-sample period: **2020-01-01 to 2026-12-24**. Universe: 743 NSE stocks, liquid filter = median daily turnover ≥ ₹2 cr and price ≥ ₹20.

Entry at next day's open; stop assumed first when both levels touch in one day; max hold 15 trading days; returns net of round-trip costs (0.30–0.60% by tier). R = return as a multiple of the initial risk (entry − stop).

## Headline comparison

| metric | Baseline (legacy SL/TP, every liquid stock-day) | Current BuzzFlow engine (all signals) | Current engine, top 5/day | Baseline (ATR SL/TP, every liquid stock-day) | New model, top 5/day, EV>0 |
|---|---|---|---|---|---|
| trades | 956910.0 | 436.0 | 427.0 | 969239.0 | 8006.0 |
| trades_per_month | nan | 5.3 | 5.1 | nan | 96.4 |
| target_hit_rate | 31.4 | 31.2 | 31.4 | 23.6 | 31.6 |
| stop_rate | 48.5 | 41.7 | 41.7 | 37.3 | 38.1 |
| win_rate | 41.5 | 47.2 | 47.5 | 44.5 | 49.0 |
| avg_net_return_pct | -0.13 | 0.64 | 0.68 | 0.1 | 0.92 |
| avg_R | -0.07 | 0.069 | 0.073 | -0.001 | 0.115 |
| profit_factor | 0.95 | 1.18 | 1.19 | 1.03 | 1.31 |
| avg_days_held | 7.7 | 8.9 | 8.9 | 10.4 | 9.4 |
| max_drawdown_R | nan | 35.2 | 34.1 | nan | 239.3 |

## Does the current entry score rank stocks at all?

All liquid stock-days in the test period bucketed by legacy score (10 = highest), outcome under the ATR stop/target rule:

| decile | rows | target_hit_% | avg_R | share_of_all_winners_% |
|---|---|---|---|---|
| 1 | 96919 | 23.4 | 0.041999999433755875 | 9.9 |
| 2 | 96919 | 23.9 | 0.019999999552965164 | 10.1 |
| 3 | 96918 | 23.6 | -0.003000000026077032 | 10.0 |
| 4 | 96919 | 23.8 | -0.0010000000474974513 | 10.1 |
| 5 | 96919 | 23.9 | -0.0 | 10.1 |
| 6 | 96918 | 23.8 | -0.0020000000949949026 | 10.1 |
| 7 | 96919 | 23.8 | -0.006000000052154064 | 10.1 |
| 8 | 96918 | 23.7 | -0.009999999776482582 | 10.0 |
| 9 | 96919 | 23.5 | -0.019999999552965164 | 10.0 |
| 10 | 96919 | 22.8 | -0.03099999949336052 | 9.6 |

## New model: ranking power (deciles of expected R)

| decile | rows | target_hit_% | avg_R | share_of_all_winners_% |
|---|---|---|---|---|
| 1 | 96924 | 21.1 | -0.03200000151991844 | 8.9 |
| 2 | 96924 | 20.9 | -0.03099999949336052 | 8.9 |
| 3 | 96924 | 21.7 | -0.0020000000949949026 | 9.2 |
| 4 | 96924 | 22.2 | 0.0020000000949949026 | 9.4 |
| 5 | 96924 | 22.8 | -0.0020000000949949026 | 9.7 |
| 6 | 96923 | 23.3 | -0.003000000026077032 | 9.8 |
| 7 | 96924 | 24.5 | 0.014000000432133675 | 10.4 |
| 8 | 96924 | 25.7 | 0.020999999716877937 | 10.9 |
| 9 | 96924 | 26.6 | 0.024000000208616257 | 11.3 |
| 10 | 96924 | 27.3 | -0.003000000026077032 | 11.6 |

## New model: calibration (does 50% mean 50%?)

raw_model_% is the model's own probability; predicted_% is after calibrating on earlier years only; actual_% is what happened.

| bucket | rows | raw_model_% | predicted_% | actual_% |
|---|---|---|---|---|
| (0.0, 0.2] | 246792 | 9.8 | 16.4 | 15.7 |
| (0.2, 0.3] | 468560 | 19.8 | 25.1 | 24.2 |
| (0.3, 0.4] | 253852 | 35.5 | 34.0 | 30.2 |

## Year by year
### Current engine (all signals)

| year | trades | target_hit_% | win_% | avg_net_% | avg_R | profit_factor | baseline_hit_% | baseline_avg_net_% |
|---|---|---|---|---|---|---|---|---|
| 2020 | 64 | 42.2 | 54.7 | 3.19 | 0.348 | 1.91 | 39.9 | 0.75 |
| 2021 | 64 | 40.6 | 53.1 | 1.47 | 0.204 | 1.42 | 37.7 | 0.31 |
| 2022 | 41 | 29.3 | 46.3 | 0.22 | 0.107 | 1.06 | 29.0 | -0.52 |
| 2023 | 36 | 30.6 | 58.3 | 1.35 | 0.228 | 1.59 | 37.0 | 0.87 |
| 2024 | 110 | 30.9 | 42.7 | 0.21 | -0.012 | 1.05 | 31.4 | -0.35 |
| 2025 | 59 | 18.6 | 37.3 | -1.69 | -0.26 | 0.63 | 25.1 | -0.82 |
| 2026 | 62 | 24.2 | 45.2 | 0.01 | -0.018 | 1.0 | 25.7 | -0.58 |

### New model (top 5/day)

| year | trades | target_hit_% | win_% | avg_net_% | avg_R | profit_factor | baseline_hit_% | baseline_avg_net_% |
|---|---|---|---|---|---|---|---|---|
| 2020 | 1137 | 33.0 | 53.2 | 2.08 | 0.219 | 1.62 | 28.5 | 1.25 |
| 2021 | 1119 | 34.9 | 53.5 | 1.44 | 0.227 | 1.51 | 27.0 | 0.81 |
| 2022 | 1230 | 28.7 | 46.2 | 0.29 | 0.036 | 1.09 | 21.1 | -0.53 |
| 2023 | 1139 | 41.1 | 59.4 | 1.76 | 0.318 | 1.88 | 30.0 | 1.32 |
| 2024 | 1210 | 33.3 | 47.9 | 0.95 | 0.115 | 1.3 | 22.8 | -0.12 |
| 2025 | 1207 | 24.4 | 41.6 | -0.15 | -0.046 | 0.95 | 19.1 | -0.92 |
| 2026 | 964 | 25.6 | 40.6 | 0.1 | -0.072 | 1.03 | 20.4 | -0.31 |

## Sensitivity (not used to pick the rule; the rule was fixed in advance)

| top_k/day | min_ev_R | trades | target_hit_% | avg_net_% | avg_R | profit_factor |
|---|---|---|---|---|---|---|
| 3 | 0.0 | 4855 | 32.9 | 1.04 | 0.131 | 1.35 |
| 3 | 0.1 | 4235 | 33.5 | 1.1 | 0.138 | 1.37 |
| 3 | 0.2 | 2992 | 34.0 | 1.32 | 0.165 | 1.46 |
| 5 | 0.0 | 8006 | 31.6 | 0.92 | 0.115 | 1.31 |
| 5 | 0.1 | 6844 | 32.2 | 0.99 | 0.125 | 1.34 |
| 5 | 0.2 | 4631 | 32.1 | 1.01 | 0.123 | 1.34 |
| 10 | 0.0 | 15653 | 30.9 | 0.82 | 0.098 | 1.28 |
| 10 | 0.1 | 12880 | 31.3 | 0.84 | 0.099 | 1.29 |
| 10 | 0.2 | 8246 | 31.3 | 0.91 | 0.103 | 1.31 |

## Pick mix by cap tier (new model)

| tier | trades |
|---|---|
| mid | 3285 |
| small | 2607 |
| large | 1565 |
| micro | 549 |

## Most important features (final model, % of total gain)

| feature | gain_% |
|---|---|
| atr_pct | 11.1 |
| tier_code | 10.8 |
| nifty_atr_pct | 10.7 |
| breadth_ma50 | 9.9 |
| nifty_dist_ma50 | 9.8 |
| nifty_ret_20 | 9.0 |
| breadth_chg_5 | 8.7 |
| nifty_rsi14 | 7.9 |
| dist_lo252 | 2.4 |
| log_turnover | 2.1 |
| bb_width_rank | 1.8 |
| sector_ret_20 | 1.8 |
| dist_hi252 | 1.7 |
| ret_120 | 1.0 |
| dist_ma200 | 0.9 |

## Known limitations

- **Survivorship bias:** the universe is today's index members, so stocks that were delisted or fell out of indices are missing. This flatters absolute returns for every system equally; compare systems against each other and against the baseline.
- News sentiment and the earnings blackout of the live engine are not reproducible historically and are held neutral / ignored.
- Trade-level statistics; portfolio-level capital constraints are not simulated yet.