# Risk Engine

All sizing passes through `RiskManager.approve_trade()`.

The Risk Meter is 0 to 100:

- 0-24 LOW
- 25-49 MODERATE
- 50-69 ELEVATED
- 70-84 HIGH
- 85-100 CRITICAL

Inputs include daily P&L, weekly/monthly drawdown, concentration, correlated sectors, leverage, options exposure architecture, liquidity, spread, losing streaks, strategy deterioration, system health, and data health.

Initial hard limits:

- Daily hard loss: 7%
- Weekly hard drawdown: 15%
- Monthly hard drawdown: 20%
- Maximum trades/day: 4

Hard safety caps cannot be overridden by AI.
