# Nancy Alpha Intelligence Brain

Alpha Brain is a profitability-research layer on top of Nancy's existing scanner, execution engine, portfolio Risk Manager, Paper Broker, Replay Practice and real-time Event Brain.

## Objective policy

Nancy tracks stretch objectives of **$250/week** and **$1,000/month**. They are not quotas or promises. Being behind pace never raises leverage, trade count, concentration or drawdown limits. Alpha Brain is allowed to do the opposite: wait for a better setup.

## What changed

### Expected-value entry gate

Each qualified composite opportunity receives an Alpha assessment before entry. It combines opportunity/execution quality, signal consensus, trend/chart state, relative volume, short-horizon momentum, realized volatility, support/VWAP structure, verified public catalysts, learned setup history, and modeled spread/slippage costs.

A setup must clear both the existing Turbo quality gate and the Alpha EV gate. Alpha may tighten an approved stop or reject the trade; it does not expand the Risk Manager's hard limits.

### Setup learning

Completed paper trades are fingerprinted by strategy, score bucket, trend bucket, relative-volume bucket, market regime, catalyst state and time of day. Results update shrunk setup and strategy statistics. Sufficiently sampled negative-expectancy setups can be suppressed instead of repeated.

Replay learning is reset for a newly requested historical replay day so later replay outcomes do not leak backward into an earlier partition.

### Adaptive exits

Alpha management adds volatility/structure-aware protection: stops tighten as R grows, partial profit is considered around 1.5R when quantity allows, runners target roughly 3R, ATR-style trailing protects stronger winners, stale trades can time out, VWAP/momentum thesis failure can exit early, and strong adverse verified public catalysts can trigger an exit. Pyramiding requires an already-protected winner plus remaining risk capacity.

### Public catalyst intelligence

Alpaca real-time news is ingested over a news WebSocket. Only directional high-confidence public news wakes a fast symbol analysis; neutral mentions do not receive invented directional score.

SEC EDGAR submissions polling is implemented for watched symbols. It stays inactive until `NANCY_SEC_USER_AGENT` contains a declared operator identity/contact string. The first poll establishes a filing baseline instead of replaying old filings as fresh events. Dilutive registration/offering forms are adverse to long setups; material neutral filings wake analysis without fabricated sentiment.

### Symbol-first real-time path

A meaningful price, volume, news, or filing event analyzes the triggering ticker first through `event_tick(symbol)`. The existing serialized portfolio-decision lock remains authoritative, so event-driven and scheduled cycles cannot race each other.

## Observability

- `GET /api/alpha/status` exposes objective policy, learning counters and Alpha decisions.
- `GET /api/realtime/status` exposes stock-stream counters plus news and SEC subsystem state.

## Safety and validation

- Live trading remains disabled unless the existing live gate is explicitly enabled and passes all checks.
- Existing loss, concentration, exposure, buying-power and exceptional-trade rules are not relaxed.
- Catalyst intelligence is restricted to public feeds; possible MNPI remains blocked.
- The $250/week and $1,000/month values are research objectives. No return level is guaranteed.
- Historical replay does not reproduce a live WebSocket timing advantage without matching historical event timestamps. Multi-period walk-forward testing and long paper validation remain required before live promotion.
