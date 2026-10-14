# Phase 14: Research and Forward Evidence

Built from PR #26 / `1ab54dd5a7efa7ccb2dc14b68a2069d7ef1a79d0` on
`codex/phase14-research-forward-validation`. See the pre-change
[audit and plan](PHASE14_AUDIT_AND_PLAN.md).

**Live trading remains disabled. These systems never authorize live trading.**

## Architecture and Isolation

System A uses the explicit `RETROSPECTIVE_RESEARCH_BACKTEST` namespace. It
reuses existing real-data cache inspection, Parquet batches, exchange calendar,
TradeFeatureBuilder, indexed quote retrieval, frozen V4 scanner/risk classes,
restricted checkpoint codec and canonical monthly accounting. Its separate
broker reuses the offline quote/print costs and settlement mechanics, with a
distinct account mode/identity and daily entry reservation cap. It is never
registered as an application Paper/Live broker.

The current run path is **signal diagnostics**, not executable financial research.
Complete halt/LULD coverage and supported corporate-action reference/entitlement
adapters are still unavailable. All financial execution is blocked. The research
broker mechanics are tested with synthetic reference fixtures, but are not an
enrolled historical execution/reference pipeline. Do not confuse this with a
completed backtest or a valid zero-trade financial result.

System B records the actual input and decision boundaries of a paper runtime.
Starting recording does not start Paper, change its broker, reset its account,
change its schedule or modify its learned weights. Observation-only requires an
empty, stopped/paused account and disabled schedule. It refuses new orders.
Authorized paper capture requires an explicit confirmation; the existing
Paper Start remains a separate action with unchanged risk gates.

Stores are independent:
- `validation-evidence/research/runs.sqlite3`: checksummed run/checkpoint state
  and chronological diagnostic decisions, committed together.
- `validation-evidence/research/features/<date>/<symbol>/`: immutable feature
  and tape-aware research print sidecars. Original raw cache/archive unchanged.
- `validation-evidence/forward/<uuid>/`: append-only authenticated receipts,
  immutable compressed segments, signed manifest and private replay report.
- Application Paper/Live/Practice/Monthly journals and counters are not used as
  research performance stores. Forward capture observes existing accounts; it
  does not copy their trades into a new performance account.

Schema migration `backend/app/persistence/migrations/001_evidence.sql` is
packaged and applied only to the dedicated SQLite stores using `user_version=1`.
It creates `runs`, `research_decisions`, `events`, indexes and append-only event
triggers. **No application account database migration is required.**

## Research Fidelity

- Fixed universe is a user-selected experiment, not the original dynamic
  scanner. Point-in-time universe selection remains unavailable and fails
  explicitly. Listings, delistings, security identities and survivorship
  coverage are not inferred from present-day symbols.
- `RESEARCH_FEED=SIP`, `PRODUCTION_FEED=IEX`, feed parity false for the actual
  September cache. IEX can be explicitly requested when a matching real local
  archive/raw cache exists; none was supplied or downloaded for this test.
- Price-eligible research prints use the supplier's tape-specific minute-bar
  conditions. CTA space codes are not unknown or silently treated as UTP `@`.
  Original tape, venue, conditions, IDs and nanoseconds are retained beside the
  research normalization. Unknown/invalid records remain ineligible. The
  production execution filter is unchanged.
- Closed bars use interval-end visibility plus a declared publication delay
  (default 500 ms). Quote/print visibility uses a declared delivery delay
  (default 100 ms), rounded up, never before source timestamps. Neither is a
  verified original receipt time. Later REST corrections remain a limitation.
- RTH session volume / previous RTH volume approximation and final-REST warmup
  each require explicit authorization. They are not production snapshots or
  premarket data. Unsupported intervals and ambiguous bars are never filled.
- The V4 scanner uses SPY **and QQQ** benchmarks. A SPY-only cache cannot fully
  evaluate relative-strength paths. Unsupported news/catalyst/SEC/macro/options
  features are absent, not estimated from an unrelated source.
- Baseline/adverse/favorable inherit the existing versioned offline scenarios:
  order latency 250/1000/100 ms; slippage 2/8/0.5 bps; participation 5/1/10%;
  spread multipliers 1/1.5/1; queue-ahead 1/2/0.5. Fees remain explicitly modeled
  assumptions, not current regulatory fee quotations. Favorable is not expected
  performance. No scenario comparison completed on real historical execution.
- Offline broker mechanics are cash-funded, long equities only, whole shares,
  settled cash T+1, no leverage/shorting and no synthetic option contracts.
  Quotes/prints do not establish true exchange queue liquidity. Partial fills,
  unfilled limits, stops, cancellations, fees and account reconciliation reuse
  existing mechanics. Risk/exit strategy logic is not rewritten.

The diagnostic cadence is one completed-minute checkpoint, explicitly different
from the production event/scheduler driver. Today's frozen learned model is
retrospective, never historically out-of-sample. Each run records source,
settings/model evidence and data hashes. No official validation status can be
promoted by research results or quality flags.

## Actual September Test

September 1, 2026, SPY only; requested starting capital $2,000. The real cache
contained 390 bars, 2,363,981 quotes, 545,281 trades and 20 prior bar sessions.
Separate normalization produced **236,021 price-eligible research prints**.
No Alpaca historical acquisition was performed.

The separate verification instance ran all **390 diagnostic checkpoints**:
390 blocked required-path evaluations, 0 fully evaluated production-path
decisions, 2 raw strategy detections, 0 qualified composites, 0 orders/trades.
Failure-call counts: missing benchmark 360; ambiguous/missing research bar 90.
These count input calls, not distinct rejected composite opportunities. The
one ambiguous minute affects several rolling windows and call paths.

The production pipeline was not forced to trade. Ending capital, P/L, return,
drawdown and financial metrics remain **null**; this is `INCOMPLETE`, with
`diagnostic_complete=true` and `financial_run_completed=false`, not a successful
zero-trade backtest. The private export includes all 390 journal checkpoints.

The test instance used the current V4 code/default model on a separate empty
application database, with streaming/news/after-hours tasks disabled to avoid
interfering with the user's already-running production paper instance. Its
intraday learned-state equivalence to that running instance is **not verified**.
The normal research API freezes its own attached runtime's complete Alpha state.
The user-facing research report records the exact tested variant/configuration;
the test does not claim an exact evaluation of the still-running primary model.

Full September remains blocked. XNYS defines 21 sessions; September 7 is Labor
Day. Only September 1's execution tape is locally complete. No massive download
was initiated. A planning approximation from the observed SPY archive is roughly
1.9 GB indexed/day, about 40 GB for 21 SPY sessions, before extra features,
journals and backups. A 30-symbol month could exceed a terabyte under a naive
linear extrapolation; actual symbol/activity/codec sizes vary. Acquire missing
benchmark/reference evidence first, validate a defensible one-day experiment,
then estimate each requested dataset with the existing shared request manager.

## Forward Recorder and Replay

The recorder preserves application-decoded provider payloads losslessly with
respect to the values consumed by the original code (not wire whitespace or
hardware receive time). Raw fields remain raw; provider timestamps/IDs are not
invented. Receipt time and process-scoped monotonic sequence are separate fields.

Hooks cover raw equity messages, connection/reconnects, REST snapshots/bars,
actual screener responses/membership, cache updates, original feature-transform
inputs/results, raw strategy signals, scanner outputs, risk calculations,
paper order intents/returns and order HTTP responses where applicable,
journals/positions, supervisor activity and shutdown.

Existing subscriptions are not changed. Corrections/cancels supplied on trade
subscriptions are recorded even if the production consumer ignores them.
Updated bars, status/LULD and corporate actions are recorded only if supplied;
their complete provider/session coverage is not claimed. Existing SEC/news
paths and full scheduler/queue reconstruction remain incomplete integrations.
See [Alpaca's channel contract](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data).

Writes use a bounded background queue (event count **and bytes**), payload cap,
disk/free-space checks, a single writer, durable SQLite commits, checksum chain
and local-key HMAC. Closed segments rotate/compress and retain checksum anchors.
Explicit retention removes only stopped session data and marks it expired; it
cannot continue to claim replay/integrity availability. API exports omit raw
payloads, account snapshots, full model state and credentials. Local directories
are private and git-ignored; keys are never placed in Git or browser bundles.

Queue/persistence faults mark coverage lost. Authorized paper capture blocks new
entries while protective sells remain available. Halt/loss gates are never
cleared. A backend crash preserves durable receipts and marks a restart gap;
explicit restart/resume authorization is required, with source/config checks.
Recording completeness remains partial until source coverage can be established.

Recorded replay authenticates and streams receipts in sequence, restores captured
model/scanner state, supplies original input results and clock reads to fresh
offline V4 instances, and recomputes scanner/risk/feature boundaries. It reports
matches, unsupported/concurrent frames and the first divergence. Audit UUIDs and
non-semantic generated timestamps are excluded from comparison only; original
evidence remains intact. This is **decision-boundary replay**, not complete
scheduler, queue/object-alias or independently reproduced broker execution.

Actual October 14 IEX REST-observation test in the separate instance:
- 157 authenticated events; stopped cleanly; no orders submitted.
- One snapshot response, four bar responses, two screener responses, one actual
  membership decision, six cache updates, two feature input/output pairs, one
  scanner/raw-signal boundary and 26 supervisor call/result pairs. Paper events
  were read-only account/position calls, not order submissions.
- One recomputed scanner boundary matched (1/1, 100% of this tiny selected sample);
  no divergence or unsupported frame. This is not a full-session match rate.
- Maximum measured enqueue capture time in this sample: 3.80 ms. It excludes
  state-factory preparation; no sustained SIP load/latency guarantee is claimed.
- WebSocket, halt/LULD and corporate-action coverage: **MISSING** in this test.
  Primary stream/paper session was deliberately left untouched. Snapshot,
  scanner, decisions, scheduler, timestamps and continuity remain **PARTIAL**.
  Paper-order coverage is NOT_APPLICABLE in observation-only mode.

## Controls, Security and Commands

Dashboard areas: Historical Research and Forward Validation, under Evidence.
Controls are wired: start/pause/resume/step/stop/export research; start/stop/replay/
export recording. Observation-only never starts trading. Paper capture has a
separate confirmation, and the existing Paper Start is still required.

All new endpoints share `/api/phase14`. Research endpoints: `GET /research/status`,
`POST /research/preflight`, `/research/start`, `/research/tick`,
`/research/control/{pause|resume|stop|halt}`, `GET /research/export`.
Forward endpoints: `GET /forward/status`, `POST /forward/start`, `/forward/stop`,
`/forward/replay`, `/forward/retention/{uuid}`, `GET /forward/export`.

Sensitive endpoints accept only direct loopback requests with a local origin and
no forwarded-proxy headers, or a configured bearer control token. Local browser
panels use the direct loopback API; LAN/proxy use requires the token. Production
deployment still needs the existing app-wide authentication/TLS/authorization
work. Do not expose legacy unauthenticated paper controls publicly.

Mac commands, after deciding when to safely restart the existing paper backend:

```bash
cd "/Users/ronalddanso/Documents/ChatGPT/Nancey-phase10.lyxgrp"
git fetch origin
git switch codex/phase14-research-forward-validation
git pull --ff-only
SSL_CERT_FILE="$(.venv/bin/python -m certifi)" .venv/bin/uvicorn app.main:app \
  --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

Frontend, second terminal:
```bash
cd "/Users/ronalddanso/Documents/ChatGPT/Nancey-phase10.lyxgrp/frontend"
npm run build
npm run start -- -p 3000
```

Research and observation, third terminal from repository root:
```bash
PYTHONPATH=backend .venv/bin/python scripts/phase14.py research \
  --date 2026-09-01 --symbols SPY --balance 2000 --scenario all \
  --rth-volume --final-rest-warmup \
  --output reports/phase14-private/september-1-research.json
# Read-only full-month completeness check, not acquisition:
PYTHONPATH=backend .venv/bin/python scripts/phase14.py research \
  --whole-month --preflight --rth-volume --final-rest-warmup
PYTHONPATH=backend .venv/bin/python scripts/phase14.py forward start
PYTHONPATH=backend .venv/bin/python scripts/phase14.py forward status
PYTHONPATH=backend .venv/bin/python scripts/phase14.py forward stop
PYTHONPATH=backend .venv/bin/python scripts/phase14.py forward replay
PYTHONPATH=backend .venv/bin/python scripts/phase14.py forward report \
  --output reports/phase14-private/forward-coverage.json
```

Forward start defaults to observation only. It will refuse a running/nonempty
paper session rather than stopping it. Stop/pause existing paper only deliberately:
`POST /api/trading/pause` preserves protective position management. Do not stop
the backend while it owns protective exits for open positions. Verify positions
are flat before `POST /api/paper-session/stop` and Ctrl-C in server terminals.
Stop recording and research first using their controls; those never stop Paper.

For authenticated LAN/proxy control, set `NANCY_PHASE14_CONTROL_TOKEN` as a strong
server-side secret, restart deliberately, then enter it in the Control Token
field. Do not reuse broker credentials. The token never enables live trading.
Other new settings: `NANCY_PHASE14_DIR`, `NANCY_RESEARCH_DISK_BUDGET_MB`,
`NANCY_FORWARD_QUEUE_SIZE`, `NANCY_FORWARD_QUEUE_BYTES_MB`,
`NANCY_FORWARD_SEGMENT_EVENTS`, `NANCY_FORWARD_DISK_BUDGET_MB`,
`NANCY_FORWARD_MIN_FREE_MB`. Existing risk settings are unchanged.

The verification instance uses 8001/3001 and separate data storage, not your
current paper account. `--url http://127.0.0.1:8001` selects it in CLI commands.
To build a separate frontend without replacing a running production build, use
`NANCY_NEXT_DIST_DIR=.next-phase14 NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8001
NANCY_API_PROXY_URL=http://127.0.0.1:8001` on both build/start, with `-p 3001`.
Do not set these test settings on the primary process accidentally.

## Verification and Remaining Work

Automated tests cover research normalization/as-of/delays/cache/corruption,
calendar DST/holidays/early close, reference rejection, modeled fees/partial
fills/unfilled orders/account identity/recovery/daily cap, mode contracts,
append-only authentication/rotation/retention, duplication/restart gaps, actual
process crash recovery, observation-only order rejection, paper authorization,
fault entry blocking, recomputation/divergence, source preservation and API
authorization. Existing monthly risk/accounting/recovery tests remain in place.

The AST preservation check mechanically compares PR #26 with current protected
strategy/risk/scoring/transformation/schedule/config defaults and verified gates,
excluding declared observation expressions, new infrastructure fields, the
research enum and the separately tested paper HTTP capture wrapper. It reports
no production strategy changes. No primary learned weights were written.

Status categories:
- **Implemented:** private research diagnostics, print normalization, isolated
  offline broker mechanics, recording/log integrity, boundary recomputation,
  API authorization, dashboard controls and private reports.
- **Real historical data tested:** September 1 SPY feature/print coverage and
  all 390 diagnostic checkpoints; not financial backtest execution.
- **Actual observations tested:** small real IEX REST/screener/scanner sample,
  157 receipts, one replay match; not original primary WebSocket capture.
- **Synthetic fixtures tested:** broker execution/reference mechanics, crash,
  corruption/resource faults, altered-feature divergence and authorization.
- **Blocked / incomplete:** complete financial research execution, real halt/
  LULD/action/reference coverage, historical QQQ/universe/options/catalysts,
  whole-September tape/strategy evaluation, full scheduler/alias replay and
  independent paper-fill reproduction.
- **Requires authorization:** restart/upgrade the user's currently running
  paper process; enable paper capture and separately start actual Paper.
- **Not yet tested:** sustained full-market recording, complete real trading
  session, complete-month execution, real Alpaca paper lifecycle, comprehensive
  news/SEC/status/action ingestion and application-wide production auth.

No credible September profit/loss estimate is claimed. No source quality score,
successful mocked test or tiny replay match overrides a missing mandatory input.

Verification results at this phase's local check:
- Backend: 313 passed (35 new cases), 45.84 seconds.
- Frontend: 11 passed (3 new contract tests).
- Browser: 2 passed, 1 skipped during the real open market. The skipped existing
  Paper-control test retains its empty-account/closed-market safety guard.
  The new evidence controls passed desktop, 390px iPhone, 412px Android and
  768px tablet checks, with exports and no account/counter contamination.
- Python Ruff, frontend lint/typecheck and production build passed. `pip check`
  found no broken requirements. `pip-audit --skip-editable` found no known
  vulnerabilities (editable application code excluded); `npm audit` found zero.
- Real observations and real historical diagnostics are distinct from the
  synthetic broker/corruption/recovery tests. No real financial simulation ran.
