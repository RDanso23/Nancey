# Monthly Historical Replay

## September Result

**INCOMPLETE. Nancy's September 1-30, 2026 profit/loss cannot be estimated credibly yet.**
Starting capital is $2,000 USD; ending capital, return and profit/loss are **null**
for baseline, adverse and favorable. This is not a successful zero-trade month.
No actual paper or live brokerage orders are transmitted by the monthly subsystem.

The XNYS calendar supplies 21 September exchange sessions, excluding September 7
(Labor Day). All clocks are America/New_York with UTC-aware event timestamps.
The actual exchange close determines end-of-day handling, including early closes.
Production entry/exit buffers are preserved rather than tuned to trade longer.

## Frozen Intelligence

The current working Nancy version includes Phase 10 on PR #22, source commit
`0792baadf1214624357eb29eedee3f2bb1fff1d3`. GitHub main at inspection was
`15925c2d58ca37303752fff8425deadf1d4473a3`. This change is stacked on Phase 10
so it preserves the currently running application instead of dropping its safeguards.
Each actual request records the current full Git SHA, full secret-free settings
snapshot/hash, backend module checksums/source hash, learner evidence/hash,
profile, universe selection rule and persisted strategy disable/schedule controls.
No thresholds, weights, strategies, production position sizes or exit parameters
were optimized against September. Learning is frozen for all monthly scenarios.

Production reuse is explicit: `build_v4_alpha_scanner`, `AlphaProfitV4RiskManager`,
and `AlphaProfitV4PaperTrader`, not the older Basic/Replay trader. Shared trader
time reads now use the broker's injected clock; normal paper retains its UTC clock.
Browser smoke testing exposed an existing bootstrap scanner call to a missing
Basic-provider `current_time` method. It now uses the established scanner clock
fallback and America/New_York date for its daily authorization counter. This
operational clock fix is disclosed; no September threshold optimization was performed.
The monthly trader has no paper background task, external execution lease or
external broker. Its dedicated controller ticks the frozen production cadence.
Each scenario clears today's transient feature/assessment caches and rebuilds
them from historical warmup; only provenance-checked trained evidence is preserved.
The inspected credential-free Basic runtime uses the curated fallback universe.
Credential-enabled dynamic-universe/realtime-event configurations remain blocked
until intraday historical membership/event scheduling parity is implemented.
They cannot be silently replaced by a fixed daily universe.

Differences are recorded before execution:
- Historical event clock replaces wall time.
- Quote/print execution replaces current broker execution.
- Trade, shadow and offline learning are frozen as requested.
- Settled cash restricts buying power; no leverage or short sales.
- True continuous week/month account baselines replace local PaperBroker's daily P/L aliases.
- The existing scanner's daily/weekly intraday-window approximations remain unchanged.
- Production dynamic universe history and learner provenance must be supplied.
- Historical contract options execution is unsupported; stock technical
  options-family signals are not option contract trades or option P/L.
- News is not substituted. If the frozen production provider uses news, the
  run remains blocked until a matching point-in-time adapter exists.

The inspected runtime contained post-September/demo offline and shadow research.
Copying that into September would be future-trained model leakage. Silently
discarding it would no longer be today's exact model. Preflight therefore requires
a matching evidence digest with documented availability before the first session;
this integrity conflict is reported, not hidden with a cold-start model.

## Missing Data

Currently missing for the requested complete run:
- Full real, timestamped quotes, trades, minute bars and 20 previous-session warmup
  for every frozen historical universe symbol and session.
- Historical quote-size normalization with supplier metadata; no guessed share sizes.
- As-of bar revisions and availability timestamps. Alpaca final historical bars
  alone do not establish what a completed candle contained at that historical instant.
- As-of production daily and previous-session snapshot volumes. Today's Basic
  provider uses previous-session volume, not a 20-day rvol denominator. Historical
  quote features preserve its NBBO midpoint indicator and exact snapshot-volume
  semantics; they never replace these with a new strategy input or fill at midpoint.
- Historical halts/resumptions and corporate-action coverage.
- Past-only production universe membership/selection snapshots.
- Matching pre-period frozen Alpha model evidence.

The separate CI availability probe requests one SIP bar/quote/trade sample for SPY
for each of the 21 sessions. It uses GETs only at `data.alpaca.markets`, no order
endpoints, and never prints secrets. **Samples do not establish full-symbol coverage,
complete tape continuity or a valid profitability run.** Missing data remains explicit.

The actual GitHub probe completed successfully at commit `6612030` (Actions run
`38198230418`). All 21 SPY sessions returned a SIP bar, quote and trade sample,
from September 1 through September 30. Its full secret-free availability artifact
is retained in `docs/september-2026-availability/availability.json`. This confirms
accessibility, not a complete tape or a profit estimate. No other symbols were
probed, and no full strategy simulation was performed on these samples.

## Archive Contract

Set `NANCY_MONTHLY_ARCHIVE_DIR` (default `historical-archives`). Each month uses
`<directory>/YYYY-MM/manifest.json` plus checksum-verified JSONL event files.
Archives are git-ignored; licensed data is not committed to GitHub.
Each event requires `kind`, `symbol`, aware `timestamp`, aware `available_at`,
and a payload. Availability must not precede the event. Minute bars become visible
only after interval completion, with actual revision availability; later revisions
replace the same interval and cannot inflate volume. Quotes/trades require real
prices, normalized sizes and conditions. Only firm quotes and regular prints
participate in this conservative execution model.

The manifest declares `month`, `source`, `real_data`, `feed`, `files` with SHA-256,
`quality`, `universe_rule`, past-only daily `universe` membership and
`model_evidence` with the frozen SHA-256/availability. Quality requires
`raw_unadjusted`, `point_in_time_bars`, `historical_halts_complete`, and
`corporate_actions_complete`. These are supplier/operator provenance assertions,
not proof obtainable by flipping a UI setting. Preflight also verifies candle
completion, revision proof, session coverage, quote/trade continuity, warmup,
normalized quote sizes, matching model and universe rules. Missing sources fail closed.

Relevant corporate actions currently block a run because entitlement/adjustment
handling is not implemented. Non-Alpaca licensed archives require a production
provenance adapter; they are not relabeled Alpaca to bypass the existing entry gate.

Read-only acquisition commands (from repository root):
```bash
PYTHONPATH=backend .venv/bin/python scripts/monthly_historical.py \
  --probe --month 2026-09 --symbols SPY
PYTHONPATH=backend .venv/bin/python scripts/monthly_historical.py \
  --month 2026-09 --universe /absolute/path/past-only-universe.json \
  --output historical-archives/2026-09
```
Full acquisition follows all API pages with raw adjustments. Its manifest is
intentionally incomplete: API final bars cannot manufacture bar revision history,
halt records, warmup, historical quote-size units or model provenance.

## Execution Assumptions

| Scenario | Latency | Extra slippage | Spread multiplier | Volume participation | Queue ahead |
| --- | --- | --- | --- | --- | --- |
| Baseline | 250 ms | 2 bps | 1.0 | 5% | 1x displayed size |
| Adverse | 1,000 ms | 8 bps | 1.5 | 1% | 2x displayed size |
| Favorable | 100 ms | 0.5 bps | 1.0 | 10% | 0.5x displayed size |

No financial randomness is used; audit UUIDs do not influence decisions or fills.
Market orders need actual subsequent quotes, cross the spread and obey latency.
Limits never fill outside their bounds. Passive limits require qualifying prints
and conservative queue depletion; candle-touch and midpoint fills are forbidden.
Stops trigger from historical quotes and gap fills use actual executable sides.
Stop-limits can remain unfilled. Observed liquidity is allocated once per event.
Orders may be rejected, pending, partially filled or canceled. The production
trader's remainder-cancellation behavior is preserved. Estimated costs are
$0.001/share plus 0.2 bps of sell notional; these are assumptions, not regulatory
fee quotations. Slippage is already embedded in fill P/L, never deducted twice.

T+1 unsettled sale proceeds cannot fund purchases. The next exchange session
unlocks them. No settled-cash resets occur between days. There is one broker per
scenario for the entire month; only daily trade counts and daily baselines reset.
Actual strategy/risk halts remain latched, even across sessions. A halted or
interrupted month is incomplete, not a complete-month profit estimate.

## Reports and UI

Choose **Practice -> Monthly Historical Replay**, September 2026, $2,000,
1x/5x/20x/Instant, and one scenario or all three. Press **Start Monthly Replay**.
Preflight warnings appear when sources/provenance are missing. No profit is
invented, no demo fallback occurs, and current paper balances/counts are untouched.
Qualified runs show a historical clock, progress, account/equity/daily P&L,
settled buying power, positions/stops/targets/management, risk meter, daily cap,
closed-bar chart, equity curve, composite score explanations and order fills.
Pause freezes the historical clock; Step processes one frozen production tick;
Resume continues; Stop/Halt invalidate completion. Halt cannot resume silently.
JSON exports contain the full freeze, decisions/raw signals, broker checkpoint,
canonical fills, completed-trade ledger, costs, symbol/strategy results, daily/weekly
P&L, best/worst days/strategies, duration, loss streaks, drawdown and limitations.
CSV exports contain fill cash flows. Dashboard polling is bounded; exports are complete.

Metrics come from one actual fill ledger, including partial exits and pyramids.
Cash = start + buy/sell cash flows - fees; equity = cash + marked open shares;
realized + unrealized = ending - starting; closed trade sums equal account net
when flat. Weighted winners/losers equal expectancy. Undefined win-rate/profit
factor/expectancy statistics are null, not fake 99 or zero. Regime attribution uses
the stored entry-time production trend label, or is explicitly unavailable where
that label is absent. No future EOD regime classification is allowed into decisions.
One month is research, not an
official blind holdout or profitability guarantee.

New API endpoints:
- `GET /api/monthly-replay/status`
- `POST /api/monthly-replay/preflight`
- `POST /api/monthly-replay/start`
- `POST /api/monthly-replay/tick`
- `POST /api/monthly-replay/control/{pause|resume|stop|halt}`
- `GET /api/monthly-replay/export?format=json|csv`

Migration `006_monthly_historical_replay.sql` creates only `monthly_replay_runs`.
The local application creates registered tables on startup; deployments managing
schemas externally should apply the migration using their normal database process.
No paper/live/replay counters, balances, positions, journals or performance tables
are used for monthly results. Checkpoints survive crashes, but uncertain transient
scanner/model state invalidates restart rather than silently resuming. Exact
mid-run restart recovery is a remaining limitation.
Large consolidated SIP month tapes also need a disk-partitioned/streaming archive
adapter before operational deployment: the current archive loader keeps events in
memory. Quote/print lookup is time-indexed and bar revisions cached, but memory
and checkpoint/export size have not been validated on a complete 30-symbol SIP month.
This is replay infrastructure, not a claim of completed ultra-realistic validation.

## Launch and Verification

From this repository:
```bash
cd "/Users/ronalddanso/Documents/ChatGPT/Nancey-phase10.lyxgrp"
.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
# In a second terminal:
cd "/Users/ronalddanso/Documents/ChatGPT/Nancey-phase10.lyxgrp/frontend"
npm run build
npm run start -- -p 3000
```
Open `http://localhost:3000` on this computer. For a phone, use the existing PWA
deployment or, on the same trusted Wi-Fi network, run `ipconfig getifaddr en0`
on the Mac and open `http://<that-address>:3000/#monthly-practice` on the phone.
HTTPS is required for full PWA/service-worker support. Do not expose the unauthenticated
development API publicly. Monthly controls never enable Paper/Live brokerage orders.

Verification commands:
```bash
.venv/bin/pytest -q tests/backend
.venv/bin/ruff check --config backend/pyproject.toml backend/app tests/backend scripts/monthly_historical.py
.venv/bin/pip check
.venv/bin/pip-audit --local --skip-editable
cd frontend
npm test
npm run lint
npm run typecheck
npm run build
npm audit --audit-level=low
NANCY_BROWSER_CHANNEL=chrome npm run test:e2e
```

New implementation files: `domain/monthly.py`, `domain/monthly_performance.py`,
`adapters/{market_data,broker}/monthly.py`, `persistence/monthly.py`,
`services/monthly_{data,replay}.py`, `api/monthly.py`, migration 006, acquisition
script, read-only CI workflow, `MonthlyReplayPanel.tsx`, frontend contracts/tests
and backend/browser tests. Existing config, schemas (order fees), persistence
models, app lifespan, production clock reads, dashboard/CSS, README and ignore
rules are extended. Production strategy/risk/scoring thresholds are unchanged.

## Verified Results

Final local results:
- Backend: **205 passed**. This includes **40 new monthly/API/clock tests**.
  The affected API subset also passed three consecutive runs (10 tests each).
- Frontend units: **7 passed**, including 3 new monthly-contract tests.
- Browser: **2 passed** during the closed-market smoke run. The final October 12
  rerun had **1 passed, 1 skipped**: monthly desktop/mobile replay passed; the
  existing Paper-control smoke correctly skipped during the real open market.
  Its safety guard requires an empty local account while the real market is closed.
- Ruff: passed for the entire backend, backend tests and acquisition script.
- Frontend lint/typecheck: both passed (`tsc --noEmit`, not a separate ESLint scan).
- Production Next.js build: passed.
- `pip check`: no broken requirements.
- `pip-audit --local --skip-editable`: no known dependency vulnerabilities;
  editable application code is excluded from this dependency audit.
- `npm audit --audit-level=low`: zero vulnerabilities.
- Runtime: API and frontend started successfully on ports 8000/3000.

The new backend tests cover strict past-only bars/quotes/trades/news/universe,
candle completion/revisions, stale/missing data, archived checksums, future model
rejection, frozen configuration and learning, deterministic fills, latency,
marketable/passive limits and queue depletion, partial fills, duplicate protection,
stop gaps and unfilled stop-limits, settled cash and week/month continuity,
weekends/holidays/early closes, multiple positions, four-trade final admission,
zero-trade days/daily counter resets, private journals/accounts, pause/step/halt,
restart fail-closed state, API persistence/exports/live-lock separation, standalone
probe regression, database connection replacement and production snapshot feature parity. A three-trade accounting
test proves +$16.20 / -$13.75 / -$13.75 must reconcile to **-$11.30**, not -$0.91.
Those are test fixtures, not September results.

Screenshots: [desktop](monthly-desktop.png), [phone](monthly-mobile.png).
Frozen local preflight export: [JSON](september-2026-preflight.json).
Actual remote sample availability: [JSON](september-2026-availability/availability.json).

At implementation commit `9cc78add55700670a456da0c983c9897238e0806`, backend,
historical-data-only, frozen-holdout and frozen-walk-forward CI jobs passed.
The legacy alpha-real-replay job failed with Alpaca HTTP 429 on historical IEX
bars. This external rate-limit failure is not reported as a passing historical run.
The final artifact-only push also exposed an API-test teardown race: cancellation
could replace SQLite's single in-memory connection and lose its schema. The API
fixture now uses a private temporary database file, awaits replay task cleanup and
always disposes its engine; a connection-invalidation regression test covers the
failure. Production trading code and risk rules were not changed by this fix.
The standalone September probe had a missing context-field regression after
metadata enrichment; it was fixed and covered by an automated test. The original
successful 21-session SIP artifact is retained; later probes also report any
rate-limit failures explicitly. No provider failure is converted into demo data.

## Source References

Historical quote/trade endpoints and fields: [Alpaca historical quotes](https://docs.alpaca.markets/us/reference/stockquotes-1),
[Alpaca stock-data events](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data).
Minute-bar semantics and historical SIP access: [Alpaca market-data FAQ](https://docs.alpaca.markets/us/v1.1/docs/market-data-faq).
Cash-account settlement context: [FINRA intraday trading guidance](https://syndication.finra.org/content/frequent-intraday-trading-understanding-basics).
These describe data and account constraints, not evidence of Nancy profitability.
