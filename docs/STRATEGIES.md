# Strategies

Strategies emit structured signals. They do not submit orders.

Initial strategy registry:

- momentum
- breakout
- opening-range-breakout
- gap-continuation
- gap-fade
- trend-following
- VWAP continuation
- VWAP reversal
- mean reversion
- earnings momentum
- catalyst momentum
- news momentum
- volatility breakout
- relative strength
- bullish options momentum
- bearish options momentum

The adaptive layer tracks metrics and adjusts bounded weights. It can reduce, pause, or reactivate strategies inside configured limits. It cannot rewrite live source code while real money is exposed.
