# IPO listing-gain model: walk-forward validation

Generated 2026-12-27T16:53:19. The live model learns from mainboard IPOs listed on NSE in the last 4 years: 2023-01-04 to 2026-12-24 (367 issues).
Target: listing-day **opening** price vs issue price. Each test year is predicted by models trained only on
the (up to) 4 years before it. Data: NSE issue pages (final consolidated subscription)
and NSE listing-day prices.

## Out-of-sample (2024-01-16 to 2026-12-24, 312 IPOs)

71.5% listed above issue price; median gain 9.0%.

| Predictor | Mean abs. error | Rank correlation | Brier (listing above issue) |
|---|---|---|---|
| Model (subscription + size + market + recent IPOs) | 15.15 pts | 0.696 | 0.1655 |
| Rule of thumb: median of past IPOs with similar total subscription | 15.47 pts | 0.688 | 0.1616 |
| Naive: median of all past IPOs | 19.04 pts | — | 0.2072 |

80% prediction interval (10th–90th percentile) contained the actual gain 79.2% of the time. Ranges are stretched by a factor learned on each training window's last year (quantile trees alone run too narrow); the live model uses 1.15x.

### Decision rule: apply only when the median estimate is a gain of at least 10%

| Using | Flags | Of those, listed above issue | Their average gain | Skipped IPOs' average gain |
|---|---|---|---|---|
| Model | 53.8% of IPOs | 88.1% | 29.6% | 1.6% |
| Rule of thumb | 59.6% of IPOs | 87.1% | 28.1% | -0.3% |

### Calibration: chance of listing above issue price

| Predicted | IPOs | Predicted avg | Actual |
|---|---|---|---|
| (0.0, 0.5] | 40 | 40.6% | 35.0% |
| (0.5, 0.7] | 86 | 61.1% | 53.5% |
| (0.7, 0.85] | 67 | 77.1% | 80.6% |
| (0.85, 0.95] | 52 | 89.7% | 92.3% |
| (0.95, 1.0] | 67 | 97.7% | 91.0% |

## By year

| Year | IPOs | Median gain | Model error | Rule error | Model rank corr. |
|---|---|---|---|---|---|
| 2024 | 83 | 18.4% | 20.6 | 22.5 | 0.7 |
| 2025 | 98 | 6.2% | 16.7 | 15.9 | 0.71 |
| 2026 | 131 | 6.7% | 10.6 | 10.7 | 0.68 |

## Listing gains by total subscription (mainboard, last 4 years)

| Total subscription | IPOs | Median gain | Listed above issue | 10th–90th pct |
|---|---|---|---|---|
| under 3x | 80 | 0.0% | 36.2% | -11.0% to 5.3% |
| 3–10x | 49 | 4.3% | 65.3% | -9.9% to 10.5% |
| 10–30x | 53 | 7.9% | 66.0% | -5.2% to 29.1% |
| 30–100x | 120 | 19.6% | 89.2% | 0.0% to 64.9% |
| over 100x | 65 | 36.3% | 98.5% | 13.7% to 97.2% |

## What drives the model

l_qib 30%, l_total 22%, heat_n 10%, heat_gain 7%, l_size 7%, nifty_ret_20 6%, l_nii 6%, l_price 5%, nifty_vs_50 4%, l_retail 3%, ofs_only 0%, fresh_only 0%

## SME IPOs (no model: NSE has no category-wise subscription for them)

2024-12-26 to 2026-12-24: 197 SME IPOs, 57.9% listed above issue, median gain 2.6%.

| Total subscription | IPOs | Median gain | Listed above issue |
|---|---|---|---|
| under 3x | 67 | 0.0% | 41.8% |
| 3–10x | 38 | 0.0% | 47.4% |
| 10–30x | 25 | 6.0% | 64.0% |
| 30–100x | 14 | 2.2% | 57.1% |
| over 100x | 40 | 51.1% | 95.0% |

## Limits

- Final subscription is known only after bidding closes. Before that, the live figure is a lower bound,
  and QIB demand usually arrives on the last day, so estimates made mid-issue lean low.
- Grey-market premium is not used (unofficial and unverifiable).
- Allotment is a lottery for retail when oversubscribed; expected value per application accounts for that.
- A few hundred IPOs is a small sample, and IPO cycles shift; treat ranges as wide, not precise.
