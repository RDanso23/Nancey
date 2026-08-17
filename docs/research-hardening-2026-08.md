# Nancy research hardening — August 2026

This pass separates correctness from profitability and keeps live trading locked.

## Evidence used

- Moskowitz, Ooi & Pedersen, *Time Series Momentum* (Journal of Financial Economics, 2012): trend direction contains persistent information across liquid markets. Nancy therefore requires point-in-time SPY/QQQ alignment before initiating ordinary long momentum exposure.
- Moreira & Muir, *Volatility-Managed Portfolios* (Journal of Finance / NBER WP 22208): scaling risk down when volatility is elevated can improve risk-adjusted outcomes. Nancy therefore reduces new-position size in high-volatility broad-market conditions.
- Bailey, Borwein, Lopez de Prado & Zhu, *The Probability of Backtest Overfitting*: repeated tuning to one historical sample can select noise. Exact thresholds in Nancy are conservative engineering defaults and must be evaluated with walk-forward/out-of-sample tests rather than tuned until one period turns profitable.
- Alpaca Market Data documentation: IEX is a single exchange while SIP is consolidated; historical bars, quotes, news and options are separate products/endpoints. Missing point-in-time feeds must not be replaced with fabricated confirmations.

## Guardrails

- Catalyst/news/earnings detectors remain available for diagnostics, but the scanner excludes those strategy families from tradable composite confidence until a point-in-time verified catalyst adapter is connected.
- Options detectors remain available for diagnostics, but the scanner excludes options strategy families until historical contract selection/data and executable options orders are integrated.
- Replay uses only information timestamped at or before the simulated clock.
- The point-in-time SPY/QQQ regime gate applies to real market data. Deterministic demo replay bypasses it so demo remains a pipeline/test fixture rather than a source of trading-performance evidence.
- Internal replay capital is carried at full precision between sessions; display/report values may be rounded to cents.
- ATR-style stop distance is bounded to avoid both unrealistically tight and excessively wide intraday stops.
- Pyramiding is high-conviction-only and remains subject to portfolio, concentration, sector, buying-power and drawdown gates.

## Independent evidence and churn control

- Momentum, trend and relative-strength are treated as one directional-trend confirmation cluster rather than three independent confirmations. A tradable composite needs at least two independent clusters.
- A symbol that fully exits is blocked from immediate re-entry for 60 minutes. The purpose is to reduce repeated stop-out/re-entry churn, not to raise the daily trade cap.
- The broad-market gate uses only the actually visible intraday SPY/QQQ bars; it does not manufacture pseudo higher-timeframe bars from one-minute data.
- The independent-confirmation gate is enforced when an opportunity contains real scanner signal evidence; evidence-less test fixtures remain available for isolated engine tests such as restart recovery and daily trade-cap behavior.

## Market-data integrity pass

- Momentum, trend and relative-strength no longer stack separate family-score caps; they share one directional-trend cluster cap and one directional-quality component.
- Intraday 5m/15m/1h trend bars are real OHLC aggregates of only the visible 1-minute bars. Same-session minute history is no longer labeled as daily or weekly data.
- Strategy relative-volume input is the latest real minute volume versus recent real minute volume, not a fabricated constant.
- Normal Alpaca quote timestamps come from Alpaca source data, and snapshot daily/previous-day volume replaces placeholder quote volume.
- The research workflow requests historical SIP, which is consolidated across US exchanges; it fails closed if Alpaca denies the request.
- Historical bid/ask replay remains modeled until an efficient point-in-time historical-quote cache is implemented.
- The Alpaca Trading-API broker adapter now understands Alpaca order states and stop/stop-limit fields, but NancyRuntime still intentionally uses the local simulated PaperBroker until asynchronous fill and restart reconciliation are completed end-to-end.

## Signal-score and risk-budget integrity

- Raw strategy detector confidence is kept separate from market-quality inputs. `Opportunity.score` now represents detector confidence; trend, chart, catalyst, execution, volume and risk are blended once at the composite layer instead of being folded into the raw score and counted again.
- The trend engine uses normalized slope, higher-high/higher-low ratios, directional consistency, price location and volume expansion instead of raw counts that grow with the number of bars.
- Relative strength is point-in-time excess return versus SPY on the same visible timeframe, not a renamed absolute trend score.
- Normal planned stop-risk is 1.5% of equity per trade, Turbo is 2.5%, and High Conviction is capped at 5%. All simultaneous positions share a 6% open-stop-risk budget.
- New planned stop-risk is additionally limited to half of the remaining daily hard-loss capacity. The daily hard-loss threshold remains 7%; the new budgets are intentionally below it so one ordinary stop cannot consume the entire daily loss allowance.
- Total portfolio exposure, individual-position concentration, sector concentration, open stop-risk, buying power, drawdown and signal conflict remain separate blockers. No risk limit is relaxed to force profitability.
