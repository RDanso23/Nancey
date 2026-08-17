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
