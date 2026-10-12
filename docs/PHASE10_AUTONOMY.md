# Phase 10 Autonomous Paper Trading

## Readiness

PAPER-READY for the tested unattended local simulation and broker-mock scenarios.
Real Alpaca paper operation still requires paper credentials, available market-data
entitlements, an empty or fully reconciled dedicated paper account, and a monitored
broker-connected soak test. No real broker orders were submitted during development.
Live Manual and Live Auto are locked; selecting either returns HTTP 409.
These tests do not validate strategy profitability or expected returns.

## Confirmed Defects Fixed

- Cash, fill history, duplicate IDs, daily counters, risk reduction and emergency state
  now persist with the paper session. Missing or mismatched legacy state halts execution.
- Unfilled/partial exits retain remaining positions. Partial profits accumulate in the
  journal; pyramiding updates cost basis and consumes daily trade capacity.
- Every entry, event-driven entry, pyramid and exit uses one task-reentrant portfolio
  lock. Operator risk reduction applies to actual entries, not only dashboard analysis.
- Entries reject unsupported short/options directions rather than buying stock for a
  bearish or options signal. Autonomous execution currently supports long equities/ETFs.
- Broker submission is distinct from execution. Alpaca fills and remaining quantities
  are read back; unsettled remainders are cancelled and verified. Ambiguous state halts.
- Configured Alpaca feed failures cannot fall back to demo prices. Missing timestamps,
  future quotes and stale bid/ask fail closed. Trades cannot refresh an old quote's age.
- Alpaca snapshots supply reported session volume instead of fabricated quote volume.
- Empty credentials are treated as missing. The external adapter only permits the exact
  HTTPS Alpaca paper endpoint, including on every request; redirects are disabled.
- UTC timestamps restored from SQLite retain an explicit offset in autonomous events.
- Mobile health messages wrap, and the navigation rail stays within the viewport.

## Architecture

`AutonomousSupervisor` runs in FastAPI lifespan independently of dashboard polling.
It checks account, broker orders/positions, clock and executable feed freshness, observes
the configured New York session window, starts the inherited paper trader, and closes
the session before the exchange close. XNYS controls weekends, holidays, DST and early
closes. The final admission check also checks the schedule to prevent a slow scan from
submitting beyond the configured cutoff.

The session loop reuses the production scanner, composite opportunities, raw signal
audit, Trend/Chart Intelligence, Alpha evidence gate, execution planner and Risk Meter.
No AI opinion can bypass deterministic admission. At most four new paper entries/adds
are admitted daily, with zero trades valid. Existing extended-frequency research APIs
remain separate from this Paper Auto ceiling.

`AlpacaPaperBroker` shares the local broker's cache interface but never manufactures
external fills. It verifies ACTIVE/unblocked account status, tradable assets, cash buying
power, market clock, quote age, whole-share quantity, order compatibility and client IDs.
It looks up client IDs before submitting and after a lost acknowledgement. It never
blindly retries POST. Polling is bounded; cancellation uncertainty requires recovery.

Order intent is committed before submission. A crash between broker execution and
durable accounting cannot silently produce a second order: unresolved intents halt on
restart. Reconciled state restores cash, positions, orders, risk controls and counters.
Emergency halts persist and cannot be cleared by scheduler startup. Explicit Resume can
clear an operator halt; loss, reconciliation and execution-failure halts remain blocked.
Transient disconnections pause entries, reconnect with backoff, and require Resume.
Pause continues protective position management while disabling entries/pyramids.

A file lock for SQLite and advisory lock for PostgreSQL prevent competing backend
workers from executing against the same database. Ownership is checked before orders.
Use one dedicated database per paper account and one backend worker.

## Risk Profiles

| Profile | Base risk per entry | Daily loss ceiling |
| --- | ---: | ---: |
| Conservative | 0.25% | 1% |
| Balanced (default) | 0.50% | 2% |
| Aggressive | 0.75% | 3% |

These are paper testing parameters, not optimized or proven profitable. High-Conviction
requires the existing stronger evidence and can use up to 1.5x the base entry risk,
capped at 0.75% equity. Portfolio stop risk defaults to 2% equity. Buying power, exposure,
concentration, correlation, drawdown, emergency halt and daily-loss rules still apply.
Pyramids require a confirmed winner and a fresh independently qualifying setup; they
cannot increase a losing position or bypass the four-entry ceiling. No forced quotas.

## Strategy Evaluation

The persistent performance guard can only disable a strategy/composite group. It cannot
raise risk, rewrite code, deploy a strategy or automatically re-enable a disabled group.
At Friday EOD checkpoints it evaluates completed real-feed PAPER trades only, requiring
at least 50 trades and 20 non-flat sessions. An exact one-sided binomial sign test for
excess losing sessions, negative net P/L, Bonferroni group correction and summable
alpha spending across evaluations must all qualify. Demo/Replay evidence cannot count.
Session outcomes can still be serially dependent; this conservative circuit breaker is
not a claim of statistically proven future performance.

## Persistence and API

Migration: `backend/migrations/005_autonomous_control.sql` adds `autonomous_control`.
Startup creates this additive table through the existing SQLAlchemy schema bootstrap;
the SQL is also available for externally managed deployments. No existing account,
Paper, Replay or Live journal tables are merged. Paper status uses existing JSON payloads
for complete broker snapshots, trading date, entry blockers and the halt latch.
Significant session, connection, fill and policy events persist in `system_events`.

New APIs:

- `GET /api/autonomy/status`: schedule, mode, broker health, profile, halt latch and policy.
- `PUT /api/autonomy/schedule`: explicit persisted schedule with New York timezone.
- `GET /api/autonomy/events?limit=30`: persistent in-app notifications/audit events.
- `POST /api/autonomy/mode`: accepts `paper_auto`; live modes remain locked.

The existing `/api/paper-session/*`, `/api/trading/*`, journal, analytics, report, Replay
and Validation APIs remain available. EOD reports now include ledger/equity reconciliation.

## Dashboard

Paper Auto adds schedule enablement, New York start/end times, close buffer, extended
analysis, active broker/profile, risk limits, health and a visible emergency latch.
Start, Pause, Resume, Stop, Halt and Save Schedule are functional. Events remain available
after restart. Existing composite score breakdowns, raw signals, risk, account separation,
Replay, Performance Lab and PWA controls are retained. Same-origin API proxying makes
the default frontend work from a phone without using the phone's localhost as backend.

![Desktop Paper Auto](phase10-desktop.png)
![Phone Paper Auto](phase10-mobile.png)

## Local Launch

From this repository:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip setuptools
.venv/bin/python -m pip install -e 'backend[dev]' pip-audit
cd frontend
npm ci
cd ..
.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second terminal in this repository:

```bash
cd frontend
npm run dev
```

Open `http://localhost:3000`. A phone on the same trusted Wi-Fi can open the computer's
LAN address at port 3000. Keep `NEXT_PUBLIC_API_BASE_URL` unset to use same-origin
proxying. For an alternate backend set the server-side `NANCY_API_PROXY_URL` before
building Next.js. Production authentication/TLS remains required before public access.

Paper Auto configuration in a server-side `.env`:

```dotenv
NANCY_TRADING_MODE=paper
NANCY_LIVE_TRADING_ENABLED=false
NANCY_PAPER_BROKER=alpaca
ALPACA_PAPER_API_KEY=your-paper-key
ALPACA_PAPER_SECRET_KEY=your-paper-secret
ALPACA_PAPER_BASE_URL=https://paper-api.alpaca.markets
NANCY_RISK_PROFILE=balanced
NANCY_MAX_TRADES_PER_DAY=4
NANCY_MAX_PORTFOLIO_STOP_RISK_PCT=0.02
NANCY_AUTONOMOUS_SCHEDULE_ENABLED=false
NANCY_AUTONOMOUS_START_TIME=09:30
NANCY_AUTONOMOUS_END_TIME=16:00
NANCY_AUTONOMOUS_CLOSE_BUFFER_MINUTES=5
NANCY_ALLOW_EXTENDED_HOURS_PAPER=false
```

Use `local` for local simulated fills; scheduled execution still requires real data.
Enable Scheduled Sessions in Paper Auto and press Save Schedule to authorize future
paper sessions. Enabling a schedule never clears an existing halt. Pause/Stop hold the
current day; Stop cancels/settles exits and creates a report. Resume is an explicit action.
Do not change broker/account/database underneath a session or delete state to clear a halt.

Additional settings in `.env.example` include health interval, reconnect backoff ceiling,
order polling/settlement timeout, extended-hours analysis, and strategy sample thresholds.
Early closes always shorten the intraday session. Premarket execution needs explicit
extended-hours configuration and supported limit orders; after-hours is analysis/research.

## Verification

```bash
.venv/bin/python -m pytest tests/backend -q
.venv/bin/ruff check --config backend/pyproject.toml backend/app tests/backend
.venv/bin/python -m pip check
.venv/bin/pip-audit
cd frontend
npm test
npm run lint
npm run typecheck
npm run build
npm audit
# With the empty local dashboard/backend running while the real market is closed:
npx playwright install chromium
npm run test:e2e
# Existing Chrome can be used with NANCY_BROWSER_CHANNEL=chrome.
```

The end-to-end automated test uses synthetic timestamped data with the production scanner
and execution pipeline; it waits for background entry, management, complete exit and
canonical-ledger reconciliation without manual decisions. Separate HTTP broker mocks
test actual acknowledgement/fill distinction, partial cancellation and timeout lookup.
Interactive Playwright checks buttons, persisted schedules/halt, zero closed-market orders,
desktop/mobile screenshots and viewport overflow. Original backend regression coverage
continues to test Replay isolation, no look-ahead, stale data, market calendar and validation.

## Limitations

- No credentialed Alpaca soak run or new real-data backtest comparison was performed.
- No profitable returns, annualized performance or official validation are inferred
  from synthetic scenarios. Demo historical data remains PIPELINE TEST ONLY.
- Stops are backend-managed, not persistent broker bracket orders. Keep the service
  running; crash-safe intents prevent duplication but unresolved executions require
  operator reconciliation rather than automatic guessing.
- External notifications are not configured. Significant events are persisted and
  visible in the dashboard; closing the PWA does not provide phone push alerts.
- External paper execution supports whole-share long equities/ETFs. Options and short
  execution remain unavailable; historical options still require real contract data.
- Market-wide/broker clock disagreement and stale data block trading. A delayed halt
  feed can only be detected through broker rejection, execution timeout or data staleness.
- EOD reports mark reconciliation failure instead of validating unaccounted executions,
  brokerage adjustments or fees absent from the order feed.
- SQLite is for one local account/service. The PostgreSQL ownership path is implemented,
  but only the SQLite ownership path was exercised locally.
- The existing development dashboard has no production authentication. Keep it on a
  trusted machine/network; live trading remains inaccessible.
- Docker Compose forwards frontend API requests to the backend service at build time;
  a Docker image build was not exercised locally.

## Recorded Local Results

- Baseline latest-main backend: 123 passed, 6 failed before changes.
- Final backend: 165 passed, 0 failed (36 new parametrized cases plus the 129 existing cases).
- Frontend unit tests: 4 passed in 2 files.
- Playwright desktop/mobile controls: 1 passed, 0 failed, 0 skipped.
- Python Ruff, frontend lint/typecheck, production Next.js build and pip check: passed.
- npm audit: 0 vulnerabilities. pip-audit: no known vulnerabilities in audited packages;
  the local editable Nancy package is not on PyPI and is excluded from registry auditing.
- Both services launched successfully and the backend reconciled persisted local state
  on restart. No Alpaca credentials were configured and no external orders were sent.

Baseline failures were missing API database setup, a shadow-only promotion fixture and
an entry fixture that failed the current conservative EV gate. Tests now initialize isolated
databases and use qualifying executed evidence, without weakening those gates. New tests
cover unattended scan-to-journal completion, concurrent entry admission, four-trade cap,
multiple positions, stale/future/demo data, partial/rejected exits, cash/counter/halt recovery,
crashes after intent, Eastern daily resets, weekends/holidays/early closes, paused protective
management, valid pyramiding, broker failures, account restrictions, duplicate/timeout
handling, live-host locking, execution ownership and strategy-disable evidence isolation.
Startup failure also shuts down execution before releasing exclusive backend ownership.
