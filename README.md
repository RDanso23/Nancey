# Full Nancy

## Phase 14 Research and Forward Evidence

Historical Research and Forward Validation are separate, private systems.
Research uses real cached inputs with explicit approximations; missing execution
evidence still blocks financial results. Observation-only recording never starts
Paper. Live remains locked. See [architecture, actual results, limitations and
Mac commands](docs/PHASE14_RESEARCH_AND_FORWARD_VALIDATION.md).

## Monthly Historical Replay

The Parquet conversion, indexed streaming and exact paused-recovery changes are
documented in [Execution Archive Pipeline](docs/EXECUTION_ARCHIVE_PIPELINE.md).
Real September 1 SPY SIP quotes/trades/bars were acquired and converted, but
**strategy execution remains blocked by missing point-in-time inputs**. This is
not a completed replay or a credible September profit/loss report.

Practice now includes an isolated **Monthly Historical Replay** account, frozen
production Alpha Profit V4 scanner/trader/risk logic, real archival quote/print
execution, three deterministic cost scenarios, T+1 cash settlement, and JSON/CSV
reports. There is no synthetic-data fallback and no external order transmission.

**September 2026 is INCOMPLETE, not a reported profit or loss.** Local credentials,
the complete historical archive, past-only universe/halts/corporate-action coverage
and matching pre-period model provenance are not currently available. A read-only
GitHub Actions job probes September SIP availability using repository secrets;
sample availability is not a complete month or a profitability result.

See [monthly replay operation, integrity and limitations](docs/MONTHLY_HISTORICAL_REPLAY.md).
The existing Basic/demo Replay remains separate and is still pipeline testing only.
Live trading remains locked.

## Phase 10: Autonomous Paper Trading

Nancy now has a persistent, exchange-calendar-driven Paper Auto supervisor, verified
Alpaca paper execution, risk profiles, crash-safe order intents, restart reconciliation,
and an in-app event history. The existing Alpha Profit V4, composite scanner,
Trend/Chart Intelligence, Replay and Validation architecture is preserved.

See [Phase 10 operation and verification](docs/PHASE10_AUTONOMY.md) for the new API,
migration, complete test results, screenshots, launch commands and limitations.

**Live trading remains disabled. Live Manual and Live Auto are unavailable.**
Automated pipeline tests demonstrate unattended simulated execution, not profitability.

Full Nancy is a paper-first adaptive trading platform scaffold with a responsive PWA, FastAPI backend, broker and market-data abstractions, risk controls, strategy scoring, backtesting, and safety-gated live-trading architecture.

Nancy does not guarantee profits. The weekly and monthly objectives are opportunity targets only; hard risk limits and data/legal safety always outrank profit targets.

## v0.2 - Autonomous Paper Trader

Full Nancy v0.2 adds an autonomous paper-session engine:

```text
scan -> rank -> approve/reject -> enter -> manage -> exit -> journal -> analyze
```

The loop runs in paper mode only. It can be started from the dashboard or API, scans continuously, places approved paper trades, manages open paper positions, journals accepted and rejected setups, tracks equity, computes analytics, and generates an end-of-day report.

The scanner now aggregates raw strategy detections into one composite opportunity per symbol. Correlated strategy families do not multiply confidence, conflicting signals reduce confidence instead of inflating it, and every raw strategy signal remains available in the composite payload for audit/debugging.

## Current Launch Defaults

- Trading: `PAPER`
- Market data: `BASIC`
- Full Market support: installed but inactive
- Turbo: active
- High-Conviction: active in paper mode only
- Live trading: disabled
- Maximum trades/day: 4
- Starting Turbo paper profile: `$2,000`
- Autonomous paper session: manual start by default
- Live trading: disabled and inaccessible

## Repository Layout

- `frontend/` - Next.js, React, TypeScript installable PWA dashboard.
- `backend/` - FastAPI backend, engines, adapters, persistence models, API routes.
- `backend/migrations/` - initial database schema.
- `tests/backend/` - backend unit/API tests.
- `docs/` - architecture, safety, strategy, mobile, and integration notes.
- `scripts/` - local setup helpers.
- `docker-compose.yml` - PostgreSQL, Redis, backend, frontend.

## Install

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -e "backend[dev]"
cd frontend
npm install
```

## Run Locally

Backend:

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --app-dir backend
```

Frontend:

```bash
cd frontend
npm run dev
```

Open `http://localhost:3000`. The API runs on `http://localhost:8000`.

## Run v0.2 Autonomous Paper Session

From the dashboard:

1. Open `http://localhost:3000`.
2. Press `Start` to start the autonomous paper session.
3. Press `Tick` to run one deterministic cycle, or leave the session running for the background loop.
4. Press `Pause`, `Resume`, `Reduce Risk`, or `Halt` as needed.
5. Press `Stop` to stop the paper session and generate an EOD report.

API:

```bash
curl -X POST http://localhost:8000/api/paper-session/start
curl -X POST http://localhost:8000/api/paper-session/tick
curl http://localhost:8000/api/paper-session/status
curl http://localhost:8000/api/scanner/snapshot
curl http://localhost:8000/api/journal
curl http://localhost:8000/api/analytics
curl http://localhost:8000/api/analytics/equity-curve
curl -X POST http://localhost:8000/api/reports/eod
curl -X POST http://localhost:8000/api/paper-session/stop \
  -H "Content-Type: application/json" \
  -d '{"generate_report": true}'
```

## Replay Practice Mode

Replay Practice is a separate historical simulation mode:

```text
historical data -> scanner -> composite opportunities -> Trend/Chart Intelligence -> Opportunity Score -> Risk Meter -> approval -> simulated order -> management -> exit -> replay journal
```

It is not Live and it is not current-market Paper. Normal Paper Mode still refuses executable paper orders when the real market is closed. Replay uses a historical simulated clock and the XNYS calendar for the selected historical date.

Dashboard flow:

1. Open `http://localhost:3000` from a computer browser or the installed phone PWA.
2. Go to `Practice`.
3. Choose a historical trading date.
4. Leave starting balance at `$2,000` or enter another practice balance.
5. Choose `1x`, `5x`, `20x`, or `Instant`.
6. Press `Start Practice`.
7. Use `Pause`, `Resume`, `Step / Tick`, `Stop`, `Restart Day`, `Next Day`, `Reduce Risk`, or `Halt`.

Replay APIs:

```bash
curl -X POST http://localhost:8000/api/replay/start \
  -H "Content-Type: application/json" \
  -d '{"replay_date":"2026-03-09","starting_balance":2000,"speed":"20x"}'
curl -X POST http://localhost:8000/api/replay/tick
curl -X POST http://localhost:8000/api/replay/pause
curl -X POST http://localhost:8000/api/replay/resume
curl -X POST http://localhost:8000/api/replay/stop \
  -H "Content-Type: application/json" \
  -d '{"generate_report":true}'
curl -X POST http://localhost:8000/api/replay/restart-day
curl -X POST http://localhost:8000/api/replay/next-day
curl -X POST http://localhost:8000/api/replay/reduce-risk
curl -X POST http://localhost:8000/api/replay/halt
curl http://localhost:8000/api/replay/status
curl http://localhost:8000/api/replay/snapshot
curl http://localhost:8000/api/replay/positions
curl http://localhost:8000/api/replay/orders
curl http://localhost:8000/api/replay/journal
curl http://localhost:8000/api/replay/equity-curve
curl http://localhost:8000/api/replay/report
```

Replay sessions, replay positions, replay equity curves, replay reports, and replay journals use separate `replay_*` tables. Paper, Replay, Backtest, and Live statistics are not mixed.

Look-ahead protection: the historical replay provider only returns quotes and bars timestamped at or before the simulated clock. At 10:15 AM in Replay, Nancy cannot see 10:16 AM bars, later news, later filings, or end-of-day results.

Basic Replay limitations are shown in the UI:

- Basic Replay uses deterministic historical demo bars when full historical data is unavailable.
- Historical options contract data is unavailable; calls, puts, and spreads are marked unavailable instead of estimated from stock prices.
- News, SEC filing, and macro replay feeds are not connected in Basic mode.

Historical options trades require actual historical contract data; if options data is unavailable, options/calls/puts/spreads are marked unavailable instead of estimating option P/L from the underlying stock.

Replay is for watching Nancy operate through one historical day at a time. Backtest remains separate and is for rapidly testing many days, weeks, or months.

## Blind Validation and Performance Lab

Performance Lab adds blind, chronological validation so Nancy can be measured without cherry-picking winners or retuning after seeing results.

Validation uses the same scanner, composite opportunity system, Trend/Chart Intelligence, Opportunity Score, Risk Meter, approval gate, realistic paper execution, position management, High-Conviction rules, daily trade cap, and journal logic used by Replay/Paper. Before each validation run, Nancy freezes the active configuration and stores a `validation_config_id` covering strategy versions, scoring weights, risk rules, position sizing, High-Conviction thresholds, stop/target logic, options rules, market-regime settings, AI settings, data provider, and starting balance.

Performance Lab supports:

- Blind Historical Validation
- Final Holdout Validation
- Walk-Forward Validation
- Basic Data vs Full Market A/B comparison
- Formal real-time Paper Validation reset from `$2,000`
- Live Validation Readiness reporting

Historical validation is fail-closed for look-ahead bias. Bars, quotes, news, filings, macro events, and options data must be timestamped at or before the simulated clock. Future leakage invalidates the run. Historical options results require actual historical contract data; if unavailable, the run labels options data as unavailable instead of estimating option profit from the underlying stock.

The dashboard `Lab` panel shows current test mode, test period, frozen config ID, starting/current balance, simulated clock, market regime, status, metrics, data-quality warnings, outlier dependency, strategy contribution, regime breakdown, Opportunity Score buckets, recent validation history, Basic vs Full comparison, and live-readiness checks. It shows insufficient-data statuses instead of implying validation from small samples.

Validation APIs:

```bash
curl -X POST http://localhost:8000/api/validation/historical/run \
  -H "Content-Type: application/json" \
  -d '{"start_date":"2026-03-09","end_date":"2026-03-13","starting_balance":2000,"official":true,"partition":"OUT_OF_SAMPLE","mode":"blind_historical","data_mode":"basic","tick_minutes":60,"max_sessions":2}'

curl -X POST http://localhost:8000/api/validation/final-holdout/run \
  -H "Content-Type: application/json" \
  -d '{"start_date":"2026-03-09","end_date":"2026-04-10","starting_balance":2000,"official":true,"tick_minutes":15}'

curl -X POST http://localhost:8000/api/validation/walk-forward/run \
  -H "Content-Type: application/json" \
  -d '{"start_date":"2026-01-02","end_date":"2026-07-31","training_months":3,"validation_months":1,"starting_balance":2000,"tick_minutes":30}'

curl -X POST http://localhost:8000/api/validation/basic-vs-full/run \
  -H "Content-Type: application/json" \
  -d '{"start_date":"2026-03-09","end_date":"2026-03-13","starting_balance":2000,"tick_minutes":60,"estimated_subscription_cost":0,"max_sessions":2}'

curl http://localhost:8000/api/validation/runs
curl http://localhost:8000/api/validation/runs/latest
curl http://localhost:8000/api/validation/live-readiness
curl -X POST http://localhost:8000/api/validation/paper/start \
  -H "Content-Type: application/json" \
  -d '{"starting_balance":2000}'
```

For a full 12-month validation, use a continuous historical range, keep `official` true, and omit `max_sessions`. A capped demo run is useful for local smoke testing, but it will not satisfy official anti-cherry-picking/sample-size requirements.

Basic vs Full Market validation does not assume the paid feed is better. If Full Market historical entitlements are unavailable, Nancy falls back to Basic replay and labels the limitation in data-quality notes. Full Market net advantage is measured as Full Market P/L minus Basic P/L minus the estimated subscription cost.

Live Validation Readiness never enables live trading. It only reports whether historical validation and formal real-time paper validation requirements are satisfied. Live trading remains blocked by the existing live-trading gate and explicit security requirements.

## Configure Alpaca Paper Credentials

1. Create or open an Alpaca paper account.
2. Add paper credentials to `.env`:

```bash
ALPACA_PAPER_API_KEY=...
ALPACA_PAPER_SECRET_KEY=...
ALPACA_PAPER_BASE_URL=https://paper-api.alpaca.markets
```

Keep all broker keys server-side. Never place broker keys in `frontend/` or `NEXT_PUBLIC_*` variables.

## v0.2 Environment Variables

Key paper-session and risk settings:

```bash
NANCY_AUTO_START_PAPER_SESSION=false
NANCY_PAPER_LOOP_INTERVAL_SECONDS=5
NANCY_PAPER_SLIPPAGE_BPS=8
NANCY_PAPER_STALE_QUOTE_SECONDS=30
NANCY_ALLOW_EXTENDED_HOURS_PAPER=false
NANCY_STALE_TRADE_SECONDS=15
NANCY_STALE_BAR_SECONDS=180
NANCY_STALE_NEWS_SECONDS=900
NANCY_STALE_SEC_FILING_SECONDS=86400
NANCY_STALE_MACRO_SECONDS=3600
NANCY_SIGNAL_FAMILY_CAP_MOMENTUM=16
NANCY_SIGNAL_FAMILY_CAP_BREAKOUT=16
NANCY_SIGNAL_FAMILY_CAP_TREND=14
NANCY_SIGNAL_FAMILY_CAP_MEAN_REVERSION=12
NANCY_SIGNAL_FAMILY_CAP_CATALYST=14
NANCY_SIGNAL_FAMILY_CAP_OPTIONS=10
NANCY_SIGNAL_FAMILY_CAP_CHART_PATTERN=12
NANCY_SIGNAL_FAMILY_CAP_RELATIVE_STRENGTH=12
NANCY_SIGNAL_FAMILY_CAP_VWAP=10
NANCY_MAX_TRADES_PER_DAY=4
NANCY_MAX_SIMULTANEOUS_POSITIONS=3
NANCY_MAX_PORTFOLIO_EXPOSURE_PCT=0.90
NANCY_MAX_POSITION_CONCENTRATION_PCT=0.38
NANCY_MAX_HIGH_CONVICTION_EXPOSURE_PCT=0.75
NANCY_MAX_SECTOR_EXPOSURE_PCT=0.55
NANCY_DRAWDOWN_CAUTION_PCT=0.04
NANCY_DRAWDOWN_DEFENSIVE_PCT=0.06
NANCY_DAILY_HARD_LOSS_PCT=0.07
NANCY_PROFIT_PROTECTION_START_PCT=0.12
```

`NANCY_AUTO_START_PAPER_SESSION=true` starts the paper loop after backend startup/reconciliation. It still cannot place live orders.

`NANCY_ALLOW_EXTENDED_HOURS_PAPER=false` means premarket and after-hours data can be displayed for research, but new paper orders are not treated as executable outside regular market hours.

## Composite Scanner

`GET /api/scanner/snapshot` returns:

- symbol-level composite opportunities
- scanner metrics: symbols scanned, raw strategy signals, qualified symbols, approved, watching, rejected, stale
- market-session status
- visible Nancy state

Each composite opportunity includes detected strategies, raw strategy signals, confirming signals, conflicting signals, independent confirmation count, composite score, score breakdown, confidence, proposed entry, stop, targets, reward/risk, expected slippage, proposed size/risk, approval status, reason codes, rejection reasons, and feed-specific data freshness.

Signal-family awareness prevents correlated strategies from being counted as unlimited independent evidence. Families include `momentum`, `breakout`, `trend`, `mean_reversion`, `catalyst`, `options`, `chart_pattern`, `relative_strength`, and `vwap`. Each family has a configurable contribution cap. High-Conviction classification requires genuinely independent confirmation and no material conflicts.

Each composite also includes a score breakdown explaining why a setup received its Opportunity Score, including base components, capped family contributions, independent-confirmation bonus, duplicate-signal penalty, conflict penalty, freshness penalty, and risk penalty.

Approval/rejection reason codes include `RISK_TOO_HIGH`, `DATA_STALE`, `MARKET_CLOSED`, `SPREAD_TOO_WIDE`, `CONFLICTING_SIGNALS`, `LOW_RR`, `INSUFFICIENT_LIQUIDITY`, `MAX_DAILY_TRADES`, and `CORRELATED_EXPOSURE`.

## Nancy State Machine

The dashboard and API expose Nancy's visible state:

```text
MARKET CLOSED
WATCHING
SCANNING
EVALUATING
APPROVED
ENTERING
MANAGING
PAUSED
REDUCED RISK
HALTED
DATA STALE
RECONCILIATION REQUIRED
```

Data freshness is tracked with source timestamp, received timestamp, age, stale threshold, and stale/fresh state. Thresholds are feed-specific for quotes, trades, bars, news, SEC filings, and macro data. Stale data rejects new trades and surfaces `DATA STALE`.

## Market Hours

Full Nancy uses the maintained `exchange-calendars` XNYS calendar and America/New_York as the canonical U.S. equities trading timezone. It classifies the session as premarket, regular market, after-hours, closed, or holiday, and handles weekends, market holidays, daylight-saving changes, and early-close sessions. New paper orders are allowed during regular market hours by default. Extended-hours paper orders require explicit configuration and still remain paper-only.

## Launch Nancy

1. Start the backend.
2. Start the frontend.
3. Confirm the top banner says `PAPER`, `BASIC DATA`, and `READY`.
4. Use `Paper Cycle` to run one paper-trading evaluation cycle.
5. Use `Pause`, `Resume`, or `Halt` from the dashboard at any time.

## Risk Behavior

Every proposed paper trade passes through `RiskManager.approve_trade()`.

The v0.2 approval gate considers account equity, buying power, daily realized and unrealized P/L, current drawdown, trade count, open positions, total exposure, position concentration, sector/correlation concentration, stop distance, liquidity/spread quality, and system blockers.

Drawdown modes:

- `normal`
- `caution`
- `defensive`
- `emergency_halt`

Increasing drawdown reduces allowed size and raises setup-quality requirements. Emergency halt blocks all new paper orders.

Profit protection reduces risk after unusually strong gains so a major portion of paper gains is not immediately handed back. It is percentage/equity based, not a fixed-dollar lock.

## Turbo Profile

The default paper account starts at `$2,000`. Turbo mode is aggressive in scanning and opportunity hunting, but it does not force trades and does not chase a dollar quota. The monthly stretch objective is aspirational only and is never used as a reason to override risk controls.

## High-Conviction Behavior

High-Conviction Mode remains part of Full Nancy. It requires stronger evidence than normal setups:

- higher Opportunity Score
- stronger Trend Intelligence
- stronger Chart Intelligence
- verified public information
- excellent execution quality
- low Risk Meter
- no material signal conflict

High-Conviction can receive larger but bounded paper exposure. It cannot bypass daily-loss limits, emergency halt, liquidity checks, correlation checks, concentration checks, or portfolio-risk limits.

## Trade Journal and Analytics

Nancy records considered, rejected, entered, managed, and exited setups in `trade_journal`.

The journal stores the setup, Trend/Chart scores, Opportunity Score, confidence, High-Conviction flag, proposal, fills, stops, targets, risk amount, spread, slippage, approval/rejection reasons, management actions, exits, realized P/L, P/L %, MFE/MAE, and holding time.

Analytics intentionally marks statistics as insufficient when sample size is too small. Nancy does not display made-up win rates or guaranteed profitability.

## Phone/PWA Use

On iPhone or iPad, open the frontend URL in Safari and choose Share -> Add to Home Screen. On desktop Chrome or Edge, use the install icon in the address bar. Nancy continues running in the backend; the installed app is a dashboard/control surface.

## Activate Full Market Later

1. Purchase/enable supported full market-data entitlements at the provider.
2. Add/confirm server-side Alpaca credentials.
3. Open Nancy -> Settings -> Market Data.
4. Select `Full Market`.
5. Nancy runs an entitlement test. If consolidated equities and real-time options pass, full-market scanner capability is enabled with no code rewrite.

## Run Backtests

API:

```bash
curl -X POST http://localhost:8000/api/backtests/run
```

The initial backtester includes losers and calculates P&L, win rate, expectancy, profit factor, and drawdown from processed bars rather than hard-coded profitability.

## Run Tests

```bash
source .venv/bin/activate
PYTHONPATH=backend pytest tests/backend
ruff check backend/app tests/backend
pip check
pip-audit
cd frontend
npm run typecheck
npm run build
npm test
npm audit
```

## Docker

```bash
docker compose up --build
```

This starts PostgreSQL, Redis, the API, and the PWA. For real deployment, set secrets through your host/cloud secret manager rather than committing `.env`.

## Deploy

Deploy the backend as a long-running FastAPI service with PostgreSQL and Redis. Deploy the frontend as a Next.js app. Required runtime variables are listed in `.env.example`. Live trading should remain disabled until production authentication, passkey/2FA, encrypted secret storage, broker reconciliation, observability, and live-gate confirmations are fully configured and tested.

## Known Limitations

The September 1 SPY cache now supports checksum-validated, streaming **research
feature diagnostics**, not a verified execution replay. No session ran and P/L
remains null. See [historical execution evidence](docs/HISTORICAL_EXECUTION_EVIDENCE.md)
for the actual coverage report, remaining blockers, authoritative source
candidates and zero-download local commands. Live trading remains locked.

Historical-data recovery now adds shared, header-aware throttling, verified
historical page caching and resumable Parquet acquisition. The Monthly Historical
Replay selector distinguishes Historical-As-Of from Retrospective research.
See [recovery architecture, commands and limitations](docs/HISTORICAL_RECOVERY.md)
and [root causes](docs/HISTORICAL_RECOVERY_ROOT_CAUSES.md). Missing data or model
provenance still means INCOMPLETE, never invented September profitability.

- v0.2 is still paper-only.
- The default market-data fallback is deterministic demo data when Alpaca credentials are missing.
- Paper fills model spread, slippage, stale quotes, market closed, partial fills, and buying-power limits, but they are still simulations.
- Sharpe and Sortino are withheld until enough trade samples exist.
- The learning section in EOD reports is analytical only and does not modify production strategy parameters.
- Basic historical validation uses deterministic demo historical equity bars unless real historical provider entitlements are configured.
- Full Market historical A/B tests are labeled as fallback comparisons when the paid historical feed is unavailable.
- Historical options validation requires actual historical contract data; unavailable options data is reported as unavailable/modeling-limited and is not presented as actual contract performance.
- Formal paper validation requires real-time sample collection; one strong day or week is not enough for live readiness.
- Live trading remains disabled. No UI button or environment variable alone can activate live orders.
