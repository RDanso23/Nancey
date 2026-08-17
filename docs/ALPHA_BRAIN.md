# Nancy Alpha Intelligence Brain

Alpha Brain is a profitability-research layer on top of Nancy's existing scanner, execution engine, portfolio Risk Manager, Paper Broker, Replay Practice and real-time Event Brain.

## Objective policy

Nancy tracks stretch objectives of **$250/week** and **$1,000/month**. They are not quotas or promises. Being behind pace never raises leverage, trade count, concentration or drawdown limits. Alpha Brain is allowed to do the opposite: wait for a better setup.

## What changed

### Expected-value entry gate

Each qualified composite opportunity receives an Alpha assessment before entry. It combines opportunity/execution quality, signal consensus, trend/chart state, relative volume, short-horizon momentum, realized volatility, support/VWAP structure, verified public catalysts, learned setup history, and modeled spread/slippage costs.

A setup must clear both the existing Turbo quality gate and the Alpha EV gate. Alpha may tighten an approved stop or reject the trade; it does not expand the Risk Manager's hard limits.

### Conservative calibrated edge gate

The calibrated V2 layer deliberately uses a lower cold-start win-probability prior and a payoff assumption tied to Nancy's partial/runner management rather than assuming every winner reaches the full runner target. Cold-start setups must show stronger Opportunity Score, execution quality and true SPY/QQQ relative strength before entry.

The calibration includes penalties for weak/late tape, low volatility and broad-index selloffs. Negative setup/strategy evidence can activate past-only circuit breakers after small but non-trivial samples. A verified public catalyst may strengthen evidence, but it cannot bypass the portfolio Risk Manager, trade cap, concentration limits or live-trading lock.

### Executed-trade setup learning

Completed paper trades are fingerprinted by strategy, score bucket, trend bucket, relative-volume bucket, market regime, catalyst state and time of day. Results update shrunk setup and strategy statistics. Sufficiently sampled negative-expectancy setups can be suppressed instead of repeated.

Chronological validation uses a fresh Alpha brain for each complete validation run and only learns an executed trade after it closes. No later replay outcome is preloaded into an earlier simulated timestamp.

### Past-only shadow learning

A conservative entry gate can starve itself of learning samples because many candidates are rejected. Shadow learning addresses that without spending capital: qualified candidates may be registered as research observations, then labeled only after the configured future horizon has actually elapsed in market/replay time.

Shadow observations never submit orders. Their statistics are stored separately from executed trades, receive lower Bayesian weight, and cannot be reported as real fills or realized P&L. Repeated negative matured shadow evidence can suppress a setup; positive shadow evidence can only modestly influence modeled probability and still has to pass every normal entry and risk gate.

Default shadow settings use a 30-minute horizon, a 30-minute same-setup cooldown, at least 12 matured observations before probability influence, and at least 20 observations before the shadow negative-evidence circuit breaker can activate.

### Adaptive exits

Alpha management adds volatility/structure-aware protection: stops tighten as R grows, partial profit is considered around 1.5R when quantity allows, runners target roughly 3R, ATR-style trailing protects stronger winners, stale trades can time out, VWAP/momentum thesis failure can exit early, and strong adverse verified public catalysts can trigger an exit. Pyramiding requires an already-protected winner plus remaining risk capacity.

### Public catalyst intelligence

Alpaca real-time news is ingested over a news WebSocket. Only directional high-confidence public news wakes a fast symbol analysis; neutral mentions do not receive invented directional score.

SEC EDGAR submissions polling is implemented for watched symbols. It stays inactive until `NANCY_SEC_USER_AGENT` contains a declared operator identity/contact string. The first poll establishes a filing baseline instead of replaying old filings as fresh events. Dilutive registration/offering forms are adverse to long setups; material neutral filings wake analysis without fabricated sentiment.

### Symbol-first real-time path

A meaningful price, volume, news, or filing event analyzes the triggering ticker first through `event_tick(symbol)`. The existing serialized portfolio-decision lock remains authoritative, so event-driven and scheduled cycles cannot race each other.

## Observability

- `GET /api/alpha/status` exposes objective policy, executed-trade learning, shadow-learning counters, calibration rejection reasons and Alpha decisions.
- `GET /api/realtime/status` exposes stock-stream counters plus news and SEC subsystem state.
- Historical validation reports calibration assessments/passes/rejections and registered/settled shadow observations separately.

## Historical-data integrity

Real historical validation never silently replaces a missing Alpaca day with demo prices. An isolated historical feed hole is retained in the requested period and marked as a data-quality gap/invalid day. This prevents a missing date from being silently cherry-picked out of a holdout while keeping the rest of the period auditable.

## Safety and validation

- Live trading remains disabled unless the existing live gate is explicitly enabled and passes all checks.
- Existing loss, concentration, exposure, buying-power and exceptional-trade rules are not relaxed.
- Catalyst intelligence is restricted to public feeds; possible MNPI remains blocked.
- Shadow observations are research labels, not executed trades, and never affect account P&L.
- The $250/week and $1,000/month values are research objectives. No return level is guaranteed.
- Historical bar replay does not reproduce the live WebSocket/news latency advantage. Multi-period testing and 30–60 day real-time paper validation remain required before any live promotion.
