# Weekly momentum portfolio: backtest

Generated 2026-12-27T18:20:21. Data: NSE daily files, 2021-01-22 to 2026-12-24, including companies later delisted (1530 different shares qualified at some point).

Rule: once a week hold up to 15 liquid shares (Rs 5 crore+ traded daily) in an uptrend and within 15% of their 1-year high, ranked by 6- and 12-month gain per unit of volatility. Sell when a holding leaves the top 35 or breaks its uptrend. Hold half as many when the market weakens, none in a clear downtrend.
Orders fill at the next day's open, whole shares only, starting with Rs 100,000, after Groww's fees, taxes on trades (STT, stamp duty, GST) and 0.1% slippage each way. Income tax on gains is not deducted.

## Test years: 2023 onwards

The settings were chosen on 2017-2022 (Yahoo prices of today's index members). These later years are mostly, not fully, unseen: an earlier 10-stock version and one alternative rule were run on them once with Yahoo prices, and the better of the two was kept. Expect live results to be somewhat worse than this table.

| | Return per year | Worst fall | Sharpe | Trades a year | Win rate |
|---|---|---|---|---|---|
| **This strategy** | 22.6% | 28.0% | 1.2 | 111 | 35.1% |
| All liquid shares, equal weight, no costs | 17.5% | 24.6% | 0.99 |  |  |
| Nifty 50 | 8.6% | 15.8% | 0.72 |  |  |

- Average win +23.6%, average loss -7.7%, held about 24 trading days. It wins less than half the time and makes money because wins are much bigger than losses.
- Same rules with the ranking shuffled at random (12 runs): 6.6% to 22.8% a year, middle 11.9%. The real ranking beat 10 of 12.
- Rebalancing on a different day of the week: 22.6%, 26.3%, 25.3%, 22.9%, 17.8% a year.
- The best 5 trades made 81% of the profit and the best 10 made 121%: without a few big winners there is no profit.
- Chance that the lead is real rather than luck: 76% against all liquid shares, 91% against Nifty (95% is the usual bar for proof).
- With 10 times the capital (lower fees per rupee): 27.4% a year.

## Pass marks (set before this test was run on the full NSE history)

Beat all liquid shares and Nifty; beat 11 of 12 random rankings; beat Nifty on every rebalance weekday; never fall more than 40%.

**Failed**, so orders are for tracking only: beat only 10 of 12 random rankings.

## Earlier years (used while choosing the rule)

| | Return per year | Worst fall | Sharpe | Trades a year | Win rate |
|---|---|---|---|---|---|
| This strategy | 27.5% | 40.1% | 1.17 | 108 | 41.4% |
| All liquid shares | 22.0% | 23.2% | 1.13 |  |  |
| Nifty 50 | 12.7% | 17.2% | 0.81 |  |  |

## Year by year

| Year | Strategy | All liquid shares | Nifty 50 | Trades closed | Win rate |
|---|---|---|---|---|---|
| 2021 | 112.5% | 44.9% | 20.7% | 99 | 49.5% |
| 2022 | -24.7% | 1.4% | 4.3% | 111 | 34.2% |
| 2023 | 77.9% | 50.4% | 20.0% | 112 | 42.0% |
| 2024 | 22.4% | 27.6% | 8.8% | 123 | 38.2% |
| 2025 | -7.9% | -3.5% | 10.5% | 122 | 30.3% |
| 2026 | 12.2% | 3.3% | -3.2% | 82 | 37.8% |

## Limits

- A few years is a short test. Expect worse than this live, and falls at least as deep as the worst shown.
- Momentum can lose for a year or more, usually when the market turns suddenly.
- Stocks locked in a circuit all day are treated as untradable; partial fills are not modelled.
