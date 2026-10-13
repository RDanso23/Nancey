# Historical Execution Archive Pipeline

## What Was Implemented

- Reuses the existing shared request manager, verified Parquet downloader and cache. No new networking stack or Trading API calls.
- Converts checksummed page batches into an immutable, content-addressed SQLite execution archive. Raw nanoseconds are retained; Python timestamps round UP to microseconds. Pages, identities, timestamps, price/size validity, minute alignment and OHLC are checked. Inclusive API close-boundary records are excluded from regular-session entries.
- Quotes retain raw sizes. Alpaca's documented post-2025-11-03 share units are normalized without multiplying by guessed round lots. Earlier history remains without executable size provenance.
- Indexed lookups, session-bounded preflight and cursor/heap execution replace month-sized quote/trade arrays. Closed bars cannot be read before their availability boundary. No synthetic or IEX substitution.
- Versioned disk journals hold complete historical decisions, including raw signals; only 30 recent decisions appear in the polling/export preview. Composite accounting is incrementally derived from canonical latest decisions, including approval-to-rejection changes. Full audit stores are at `historical-archives/run-audits/<run>-<scenario>.sqlite3`, separate from Paper/Live journals.
- Equity curves retain the last point per minute; risk and position management still run at the unchanged production interval. Drawdown is tracked by the broker independently of curve downsampling.
- Restricted JSON checkpoints retain frozen brain state, scanner/shadow/bootstrap state, managed positions, journal revision, broker fills/pending orders/latency, quotes, settlement, risk baselines, counters, session/scenario and the POST-ADVANCE clock. No pickle or arbitrary deserialization imports.
- Restart requires unchanged source/settings/archive checksums, journal checksum-chain validation, quantity/ledger reconciliation and unlatched risk state. Uncheckpointed journal versions are discarded. Recovery restores PAUSED and requires explicit Resume. Legacy or uncertain checkpoints fail closed. Use one backend worker per replay; concurrent writers are not a supported deployment.
- Production strategy, scoring, risk settings and live gates are unchanged. Historical brokers have no HTTP client and reject foreign-account checkpoints.

No application database migration was needed: migration 006's private monthly payload already stores versioned checkpoints. The new event/audit SQLite files are historical artifacts, not Paper/Live account databases.

## Actual Real-Data Attempt

Read-only Actions run [38333762206](https://github.com/RDanso23/Nancey/actions/runs/38333762206), code `6a38417fbe253979cf309e38f99f1819319ee99a`, acquired and converted SPY SIP for September 1, 2026:

| Input | Regular-session records | Maximum raw timestamp gap |
| --- | ---: | ---: |
| Quotes | 2,363,981 | 1.987305628 seconds |
| Trades | 545,281 | 2.753227804 seconds |
| Minute bars | 390 | 60 seconds |

651 zero/crossed quote records were retained as raw audit data, not assumed executable. A close-boundary bar was excluded. These gap statistics cover raw observations, not a claim that every observation satisfies execution-condition filters.

The first acquisition contained **19** previous sessions, August 5-31, due to a planner off-by-one. The planner is corrected and tested to request exactly **20**, August 4-31. The original report is intentionally unmodified; the full quote/trade download was not repeated just to recover one warmup day on an ephemeral public runner.

2,917,062 events were converted with SQLite integrity/checksum validation; 312 market-data GETs, zero retries. Archive SHA-256: `c41a3f05197ab622c4f0f131d6d757b36654725c4c81b429400669b618bdc1e8`.

The preserved report is [session-verification.json](historical-recovery/spy-session-6a38417/session-verification.json). Artifact ZIP ID `11784003090` had verified SHA-256 `6857bb21efc34d4457de677c432058f6a94395d56fae4ea1331a3eaa2e9034c8`. Metadata only was returned locally; licensed raw Parquet/SQLite was NOT published or downloaded here. Public CI is ephemeral; local caching is the recommended way to retain and reuse the data.

**Result: CONVERTED_NOT_EXECUTABLE. Ready=false. Real simulation passed=false. Official validation=INVALID. P/L=null.** The acquisition job succeeded; a strategy replay did not run. No forced diagnostic trades bypassed the approval gate.

## Missing Inputs

- Initial bar publication plus revision history; historical final REST bars may have later corrections. Delaying them by a guessed number of seconds is not proof.
- Trade corrections/cancellations and actual reception/availability timestamps for stricter point-in-time execution claims.
- Production as-of daily and previous-session snapshot volumes. Closed regular-session minutes cannot silently replace the snapshot feature definitions.
- Point-in-time production universe/screener membership, historical security identifiers, delisted/name-changed symbols and actual intraday membership/event scheduling. SPY-only is a data subset, not the Full Nancy universe.
- Historical halt/LULD coverage, complete relevant corporate actions, and supported split/dividend/entitlement handling. No records found is not proof of complete coverage.
- Timestamped news/SEC/macro inputs where the frozen production pipeline uses them; unavailable sources are not fabricated or dropped to improve results.
- Authentic independently anchored pre-period model artifacts for Historical-As-Of. Retrospective research still needs all data/driver gates.
- Actual historical options contracts; no calls/puts/spread returns inferred from SPY.

**Nancey cannot yet produce a credible full September P/L report.** Downloading all September SPY ticks alone does not fix these missing inputs, and no full-month strategy replay is claimed.

## Local Steps

From your repository root, select this PR branch and install the existing environment:

```bash
git fetch origin
git switch codex/spy-execution-streaming-recovery
python3 -m venv .venv
.venv/bin/pip install -e 'backend[dev]'
cd frontend
npm ci
cd ..
```

In your ignored `.env`, set only your market-data/paper key pair: `ALPACA_PAPER_API_KEY` and `ALPACA_PAPER_SECRET_KEY`. Keep `NANCY_LIVE_TRADING_ENABLED=false`, `NANCY_PAPER_BROKER=local` and automatic paper start/scheduling disabled. Never put keys in Git or chat. Do not overwrite existing risk/strategy settings.

Acquire one complete SPY session plus 20 prior bar sessions, using the shared local cache:

```bash
PYTHONPATH=backend .venv/bin/python scripts/execution_archive.py \
  --session-date 2026-09-01 --download \
  --report reports/execution-archive/spy-session.json
```

Repeat WITHOUT `--download` to inspect/convert the cache with zero Alpaca requests. Once ready to acquire the broader tape, remove `--session-date`; `--month 2026-09` requests all 21 regular September sessions plus the 20 warmup bar sessions. `--symbols SPY,QQQ,...` chooses a download subset only; it does NOT certify historical universe membership. Plan substantial disk space before multi-symbol tick acquisition. Interrupted downloads resume from verified existing page tokens.

The converter never sets unknown quality fields to true or manufactures a tradable universe. The current command therefore produces an honest blocked preflight, not a profit estimate. Additional point-in-time ingestion/verification adapters are still needed before execution can start.

Run the existing app in two terminals:

```bash
.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

```bash
cd frontend
npm run dev -- -p 3000
```

Open `http://localhost:3000/#monthly-practice`. Existing controls remain; data blockers are shown and balances/counters remain isolated. Do not select Basic demo Replay as a substitute for this historical validation pipeline.

Existing `/api/monthly-replay/preflight` and `/start` accept optional `session_date`:

```bash
curl -X POST http://127.0.0.1:8000/api/monthly-replay/preflight \
  -H 'Content-Type: application/json' \
  -d '{"month":"2026-09","session_date":"2026-09-01","validation_category":"RETROSPECTIVE"}'
```

Holidays/non-session dates are rejected. A verified resumed run uses the existing `/api/monthly-replay/control/resume`; emergency halts never silently resume. Full journal data is in the scenario's `audit_store`, not the 30-row JSON preview. The authoritative latest rows can be read locally with `SELECT payload FROM current_entries ORDER BY timestamp` using SQLite; do not expose licensed raw/audit files publicly.

## Alpaca Subscription

The tested repository credentials successfully accessed complete historical SIP quotes/trades/bars; no extra subscription was required for that attempt. Alpaca lists Basic historical data with a latest-15-minute restriction and 200 requests/minute; Plus raises limits and real-time coverage. September is older than that restriction. Confirm actual entitlement with your own key pair; a 403 is reported, never replaced with IEX/demo data. Plus does not supply the missing historical snapshot/universe/model evidence automatically.

Primary references: [Alpaca plans](https://docs.alpaca.markets/us/docs/about-market-data-api), [bar updates](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data), [supplier size convention](https://github.com/alpacahq/alpaca-skills/blob/main/skills/broker-api/market-data/SKILL.md).

## Verification

Final local results: **255 backend tests passed in 32.20 seconds**, including 24 new cases (23 archive/streaming/checkpoint/journal/planner cases plus one single-session API case). Ruff and `git diff --check` passed. **8 frontend unit tests passed**, frontend lint/typecheck and production build passed; **2 desktop/mobile Playwright tests passed** using installed Chrome. `pip check` found no broken requirements; `pip-audit --skip-editable` and `npm audit` found no known dependency vulnerabilities. The editable application itself is not dependency-audited by pip-audit. These results do not constitute an application security certification.

Backend GitHub CI also passed for implementation commit `32f35d6d75d5469939f194d13a77a196d1744727` ([run 38335299217](https://github.com/RDanso23/Nancey/actions/runs/38335299217)). After restarting the local backend on that code, both browser tests passed again in 3.1 seconds. The local frontend returned HTTP 200 and the supervisor reported local broker, disabled schedule and unavailable Live Manual/Live Auto. Screenshot refreshes are verification artifacts, not a dashboard redesign.

The tests cover nanosecond visibility/closed bars, invalid/corrupt/incomplete Parquet, close-boundary exclusions, bounded tick conversion/read memory, exact restore including open positions and partial/pending orders, duplicate protection, cancelled remainders, uncertain recovery, isolated account rejection, durable audit rollback/corruption and canonical composite counters. A 30,000-quote fixture conversion/read stays below the test's 20 MB Python-allocation budget; no full-month memory/performance benchmark or real-strategy September run is claimed. Unit tapes and mock API tests are synthetic fixtures, not evidence of historical profitability.

```bash
.venv/bin/ruff check --config backend/pyproject.toml backend tests/backend \
  scripts/execution_archive.py scripts/historical_recovery.py scripts/monthly_historical.py
.venv/bin/pytest tests/backend -q
.venv/bin/pip check
.venv/bin/pip-audit --skip-editable
cd frontend
npm test
npm run lint
npm run typecheck
npm run build
npm audit --audit-level=low
NANCY_BROWSER_CHANNEL=chrome npm run test:e2e
```

Browser tests require the backend/frontend running and a closed real market; they refuse unsafe Paper account preconditions. This machine uses installed Chrome because the Playwright bundled Chromium binary is absent. Live trading remains disabled.
