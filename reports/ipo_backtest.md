# IPO listing-gain model: walk-forward validation

Generated 2026-12-27T17:46:26. The live model learns from mainboard IPOs listed on NSE in the last 4 years: 2023-01-04 to 2026-12-24 (367 issues).
Target: listing-day **opening** price vs issue price. Every month is predicted by models trained only on IPOs
listed before that month began. Model: average of small boosted trees and a linear model on log subscription,
chosen on 2024-25 and confirmed on 2026. Data: NSE issue pages and NSE listing-day prices.

## Out-of-sample (2024-01-16 to 2026-12-24, 312 IPOs)

71.5% of all IPOs listed above issue price; median gain 9.0%.

| Predictor | Mean abs. error | Rank correlation | Brier (listing above issue) |
|---|---|---|---|
| Model | 13.59 pts | 0.757 | 0.157 |
| Rule of thumb: past IPOs with similar total subscription | 14.85 pts | 0.696 | 0.1604 |
| Naive: all past IPOs | 18.51 pts | — | 0.2066 |

## Calls by confidence

Money columns: one retail lot applied for in every IPO of that tier, weighted by the chance of allotment, after selling costs, before tax.

| Call | Chance shown | IPOs | Listed above issue | Average gain | Expected ₹ per application | Expected ₹ per year |
|---|---|---|---|---|---|---|
| Strong apply | 90%+ | 135 | 94.1% | 35.2% | 227 | 10333 |
| Apply | 80–90% | 20 | 75.0% | 12.4% | 503 | 3426 |
| Toss-up | 50–80% | 68 | 63.2% | 5.2% | 167 | 3817 |
| Skip | under 50% | 89 | 42.7% | -1.6% | -189 | -5653 |

## How early can it be trusted?

Institutions bid mostly on the last afternoon, and NSE keeps no history of partial bids. This stress test scales final demand down.

| Data available | 'Apply' calls | Right | Share of final 'apply' calls found | Looked bad early | ...but rose anyway |
|---|---|---|---|---|---|
| Final numbers | 155 | 91.6% | 100% | | |
| half of institutional bids in | 131 | 93.1% | 85% | 102 | 46.1% |
| a fifth of institutional bids in | 87 | 95.4% | 56% | 129 | 48.8% |
| almost no institutional bids in | 41 | 95.1% | 26% | 161 | 54.7% |

So an early 'apply' is reliable, and an early weak reading says nothing: the app shows it as 'too early'.

The 10th–90th percentile range contained the actual gain 88.2% of the time (aim: 80%).

## Calibration: chance of listing above issue price

| Predicted | IPOs | Predicted avg | Actual |
|---|---|---|---|
| (0.0, 0.5] | 89 | 35.5% | 42.7% |
| (0.5, 0.7] | 48 | 60.7% | 58.3% |
| (0.7, 0.85] | 28 | 78.1% | 71.4% |
| (0.85, 0.95] | 46 | 91.8% | 87.0% |
| (0.95, 1.0] | 101 | 96.6% | 96.0% |

## By year

| Year | IPOs | Median gain | Model error | Rule error | Rank corr. | 'Apply' calls | Right | Average gain |
|---|---|---|---|---|---|---|---|---|
| 2024 | 83 | 18.4% | 19.2 | 22.5 | 0.76 | 53 | 94.3% | 46.0% |
| 2025 | 98 | 6.2% | 13.2 | 14.0 | 0.71 | 49 | 91.8% | 19.1% |
| 2026 | 131 | 6.7% | 10.4 | 10.7 | 0.75 | 53 | 88.7% | 30.5% |

## Listing gains by total subscription (mainboard, last 4 years)

| Total subscription | IPOs | Median gain | Listed above issue | 10th–90th pct |
|---|---|---|---|---|
| under 3x | 80 | 0.0% | 36.2% | -11.0% to 5.3% |
| 3–10x | 49 | 4.3% | 65.3% | -9.9% to 10.5% |
| 10–30x | 53 | 7.9% | 66.0% | -5.2% to 29.1% |
| 30–100x | 120 | 19.6% | 89.2% | 0.0% to 64.9% |
| over 100x | 65 | 36.3% | 98.5% | 13.7% to 97.2% |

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

- The accuracy above needs final institutional numbers. They lock at 4 pm on closing day; UPI mandates can be approved until 5 pm.
- Grey-market premium is not used (unofficial and unverifiable).
- Good IPOs are heavily oversubscribed, so most applications get no shares. Income is limited by allotment, not by accuracy.
- A few hundred IPOs is a small sample, and IPO cycles shift; treat ranges as wide, not precise.
