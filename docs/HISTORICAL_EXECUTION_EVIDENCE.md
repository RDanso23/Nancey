# Historical Execution Evidence

This phase builds on `codex/spy-execution-streaming-recovery`, commit
`e517fbf293c6b32a80559b1c7a3511d60cb5ea2a`. It does not change production
strategies, scoring, position sizing, risk limits, paper/live separation or live
authorization. **Live trading remains disabled.**

## What actually ran

The September 1, 2026 SPY audit used the existing local Alpaca SIP Parquet cache
and indexed execution archive. It made **zero Alpaca requests** and did not
download or replace the original tape. The selected regular session was
09:30-16:00 America/New_York, determined by the existing exchange calendar.

| Coverage | Observed |
| --- | ---: |
| Original archive events, including warmup | 2,917,452 |
| Regular-session quotes | 2,363,981 |
| Regular-session trades | 545,281 |
| Prior regular bar sessions | 20 |
| Expected / reconstructed / cached REST minute bars | 390 / 390 / 390 |
| Matching open, high, low and close fields | 390 / 390 each |
| Matching volume fields | 389 / 390 |
| Missing regular minute intervals | 0 |
| Research-unusable minutes | 1 |
| Equal-timestamp differing-price transitions | 3,671 |
| Missing identities / unknown conditions / conflicting identities | 0 / 0 / 0 |
| Frozen historical execution filter eligible trades | 0 / 545,281 |
| Quotes missing production snapshot volume inputs | 2,363,981 / 2,363,981 |

Timestamp ties are counted, not silently resolved as original reception order.
Only ties affecting a minute's first or last price-eligible trade invalidate
its research open/close. One minute remains unusable even though the chosen
REST ordering happens to match final OHLC. The single volume discrepancy is
reported, not patched to the final bar. Its cause has not been established.

**Result: `EXECUTION_BLOCKED_RESEARCH_FEATURES_AVAILABLE`.** The requested
$2,000 session was not started because required gates failed. There were no
execution orders, no completed financial backtest, and no profit/loss result.
`real_simulation_passed=false`, `net_pnl=null`, `official_validation=INVALID`.
The sanitized [aggregate audit report](historical-evidence/september-1-coverage.json)
contains the input hashes, coverage and blockers. Its Git SHA is the base HEAD
at audit time; the source hash identifies the then-uncommitted backend code.
Licensed prices and private paths are excluded from the public report.

## Reconstruction and isolation

- `TradeFeatureBuilder` uses raw trade timestamps, tape-specific sale-condition
  rules, identities, prices and sizes. Unknown conditions/identity conflicts
  mark features incomplete; chronology and resource-budget violations fail
  closed. No candles or missing intervals are invented.
- Condition rules are pinned to Alpaca's September 21 documentation for
  reproducible diagnostics. Their deployment on September 1 is **not proven**.
- Raw Parquet is read in batches of 2,048. Only one minute's identity set is
  retained, bounded at 100,000. SQLite stores minute bars and cumulative volume
  prefixes; the whole day/month is not loaded into a Python list.
- Nanosecond raw events are rounded **up** to microsecond visibility. A query at
  10:15 cannot include later timestamps. Closed-minute features become visible
  at the assumed interval end, not before. Reads report observation age.
- These are exchange-time assumptions, **not evidence of original vendor
  publication or reception**. REST records may include later corrections or
  cancellations. Matching final bars does not prove absence of look-ahead bias.
- RTH cumulative volume is a distinct diagnostic field. It cannot replace
  production `dailyBar`, `prevDailyBar`, premarket volume or snapshot cache state.
- Sidecars have `usage=RESEARCH_ONLY`, `availability_proven=false` and content
  checksums. The execution loader rejects them. They are not market-data/broker
  adapters and cannot submit orders. Original execution manifests stay unchanged.
- Exact input/transform hashes and sidecar checksums permit safe reuse. A failed
  build cannot publish a valid manifest. A corrupt matching sidecar fails closed
  rather than being silently trusted. Repeat audits do not redownload data.
- No application database migrations, dependencies, Paper/Live account writes or
  new financial journal types are introduced. Sidecar tables are `minutes` and
  `volume_prefix`, outside the application account database.

The existing indexed monthly streaming/checkpoint mechanism is preserved. This
PR has **not** demonstrated a complete-month run or restart of a real financial
session: execution gates still prevent those runs.

## Missing evidence and authoritative candidates

These sources have been identified, not acquired or enrolled as verified
evidence. Purchasing a product is not itself a completeness receipt.

| Missing capability | Candidate and required checks |
| --- | --- |
| Original bars, updates, corrections, publication and reception | [NYSE Daily TAQ](https://www.nyse.com/data-products/catalog/daily-taq) can supply SIP message history; validate sequence/publication/correction semantics. [Alpaca stream](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data) recordings are needed for original Nancy vendor arrival/cache behavior. REST reconstruction cannot recover that behavior. |
| Complete halt/LULD state | [TAQ specification](https://www.nyse.com/publicdocs/nyse/data/Daily_TAQ_Client_Spec_v3.3.pdf), dated symbol/venue coverage, initial state, sequences and gap detection. [Nasdaq halt search](https://www.nasdaqtrader.com/trader.aspx?id=tradinghaltsearch) is corroboration, not a complete intraday LULD receipt. |
| Corporate actions and account entitlements | [NYSE Market Event Feed](https://www.nyse.com/publicdocs/nyse/NYSE_Market_Event_Feed_Factsheet.pdf), with scope and publish/effective/revision evidence; [Alpaca process-date actions](https://docs.alpaca.markets/us/v1.1/reference/corporateactions-1) alone cannot prove original visibility. Split/dividend/symbol-change position and cash accounting must be implemented and tested for supported actions before execution. Empty results do not certify no actions. |
| Security identity and historical universe | [NYSE reference data](https://www.nyse.com/market-data/reference) can support historical identities. It does not reconstruct Alpaca most-actives/movers, membership refresh times/failures, curated fallback or frozen scheduling. The September 1 past-only production universe is still absent. |
| Production volume/snapshots | Original timestamped [Alpaca snapshots](https://docs.alpaca.markets/us/reference/stocksnapshots-1), responses/failures and callback/cache updates are missing. All cached quotes lack required production daily and prior-daily volume inputs. |
| Tape-aware execution normalization | Raw CTA regular-sale condition is a space, while the frozen historical trade filter admits `@`. Indexed v1 execution payloads omit raw tape/venue identity. An independently tested tape-aware execution adapter is required; this PR does not change the filter or silently relabel prints. |
| Frozen feed parity | The archive is SIP; current frozen production configuration is IEX. A SIP research experiment is not exact IEX production reproduction. No feed switch was made. |
| Catalysts, options, news, SEC and macro where used | No historical contracts or full publication/revision/reception archives are enrolled. [SEC APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) are a filing source, not a substitute for licensed news/macro/option histories. Capabilities remain unavailable; no underlying-derived option P/L. |
| Preperiod model provenance | Required for Historical-As-Of, absent here. Explicit Retrospective uses today's frozen model, never historically out-of-sample status. |

No independent receipt adapters are enrolled yet. True manifest quality flags,
reconstructed candles, matching final REST bars or a self-declared universe cannot
certify these capabilities. The preflight reports assertions separately and
refuses execution even if those flags are manually changed to true.

No additional Alpaca subscription is needed to rerun **this cached audit**.
The successful download demonstrates access to those historical SIP requests,
not entitlement to every missing product. An Alpaca plan upgrade cannot invent
Nancy's original reception/screener history. Licensed TAQ/reference/event data
may help a separate SIP-native research experiment, subject to confirmed date,
security, message and license coverage; no purchase is recommended as a promise
that exact production reproduction will become possible.

## Safest next validation

1. Obtain supplier confirmation of retained publication/sequence/correction,
   halt/LULD and corporate-action coverage for the proposed historical scope.
   Build receipt validators and supported entitlement accounting before any
   execution-quality claim. Do not repeatedly download the same raw session.
2. For retrospective research, define a separate, explicitly lower-fidelity
   experiment: fixed as-of universe, declared feed, revision limitations and
   modeled fills. It must not claim exact production parity, official validation
   or verified execution. This PR produces feature diagnostics, not that P/L run.
3. For reproducible production validation, prospectively record the actual
   production feed, arrival order/time, snapshots, dynamic screener membership,
   refresh failures, scheduler/callback events, frozen model/config and order
   decisions. Include status/LULD, corrections, updated bars and reference/actions
   from sources that actually supply them. Start in shadow or authorized paper
   mode with the unchanged risk gates. This recording adapter is still TODO.
4. Replay those recordings against the frozen pipeline and compare decisions,
   then collect a predefined multi-session paper sample. Hypothetical fills remain
   simulated, not proof of exchange queue execution or future profitability.

## Local commands

From the existing installation and cache:

```bash
cd "/Users/ronalddanso/Documents/ChatGPT/Nancey-phase10.lyxgrp"
git fetch origin
git switch codex/historical-execution-evidence
PYTHONPATH=backend .venv/bin/python scripts/historical_evidence.py \
  --session-date 2026-09-01 \
  --asof 2026-09-01T10:15:00-04:00 \
  --attempt-session
```

Private reports are in `historical-archives/evidence/2026-09-01/SPY/`:
`coverage-report.json`, `research-manifest.json`, and a checksum-named SQLite
feature file. Subsequent unchanged runs validate and reuse that artifact. The
command has **no download option**. `--datasets`, `--output` and existing
`NANCY_MONTHLY_ARCHIVE_DIR` select local inputs/outputs; it honors the frozen
production settings rather than changing the feed/risk configuration.

`--attempt-session` does not bypass a gate. When gates fail it makes no runtime
HTTP calls. A future verified path would first recheck the running local API's
preflight and freeze hashes, use the isolated monthly engine and preserve any
pause/halt; receipt adapters are not implemented, so this path cannot start now.

To inspect the running application's actual learned-state preflight after
restarting it on this branch:

```bash
# Backend terminal; the CA bundle also supplies trust for Python/macOS websockets.
SSL_CERT_FILE="$(.venv/bin/python -m certifi)" .venv/bin/uvicorn app.main:app \
  --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

In another terminal, from the repository root:

```bash
cd frontend
npm run build
npm run start -- -p 3000
```

The dashboard is at `http://localhost:3000`. Paper scheduling stays disabled;
starting the web services does not authorize live trading. This environment's
Python default CA store rejected the streams; the explicit installed CA bundle
resolved it without disabling certificate verification. Existing Next.js
`next start` emits a standalone-output advisory; the dashboard and smoke tests
work, but deployment should follow the project's standalone packaging setup.

```bash
curl -X POST http://127.0.0.1:8000/api/monthly-replay/preflight \
  -H 'Content-Type: application/json' \
  -d '{"month":"2026-09","session_date":"2026-09-01","starting_balance":2000,"scenario":"baseline","validation_category":"RETROSPECTIVE"}'
```

The existing endpoint now returns `execution_evidence`; no new API endpoints or
dashboard redesign were added. The offline command freezes a fresh diagnostic
brain, not the production learned state; its readiness cannot authorize a
different running configuration.

The network acquisition workflow now requires explicit workflow dispatch.
Backend CI still runs all backend tests and lint, including this CLI, on PRs.
Unit tests clear developer Alpaca credentials; real historical tests use mock
transports and temporary caches.

## Verification results

- Backend: 278 passed, including 23 new historical-evidence cases. These cover
  condition rules, prefix/closed-bar visibility, duplicates/conflicts, resource
  bounds, equal-timestamp ambiguity, cached reconstruction, corruption,
  research/execution separation, untrusted quality flags, rejected HTTP/order
  attempts, sanitized exports and non-session dates. Existing monthly restart,
  isolation and risk tests also passed.
- Frontend: 8 unit tests and 2 Chrome Playwright desktop/mobile smoke tests
  passed. Lint/type checking and production build passed. Account/counter
  isolation, incomplete monthly reporting, paper controls and the locked live
  modes were checked through the running API/UI.
- Python Ruff passed; `pip check` found no broken dependencies. `pip-audit
  --skip-editable` reported no known vulnerabilities (the local editable package
  is not a registry advisory target). `npm audit --audit-level=low` found zero
  vulnerabilities. No new dependencies were added.
- Actual API September 1 preflight: `ready=false`,
  `execution_evidence.execution_verified=false`; the same missing capabilities
  were reported. Paper ended stopped with zero positions/trades and scheduling
  disabled. Live Manual and Live Auto remained unavailable.
- Original tape validated again; a repeated offline audit reused the derived
  feature artifact after checksum checks. No historical acquisition occurred.

Reproduce the checks:

```bash
PYTHONPATH=backend .venv/bin/pytest tests/backend -q
.venv/bin/ruff check --config backend/pyproject.toml backend/app tests/backend \
  scripts/monthly_historical.py scripts/historical_recovery.py \
  scripts/execution_archive.py scripts/historical_evidence.py
.venv/bin/python -m pip check
.venv/bin/python -m pip_audit --skip-editable
cd frontend
npm test
npm run lint
npm run typecheck
npm run build
npm audit --audit-level=low
NANCY_BROWSER_CHANNEL=chrome npm run test:e2e
```

The browser smoke requires running backend/frontend services. Its interactive
paper test only operates on an empty local account while the actual market is
closed; do not bypass that guard to force it to run.
