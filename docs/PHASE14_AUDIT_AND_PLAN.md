# Phase 14 Audit and Implementation Plan

Inspected base: `codex/historical-execution-evidence`,
`1ab54dd5a7efa7ccb2dc14b68a2069d7ef1a79d0` (PR #26). Working branch:
`codex/phase14-research-forward-validation`. The starting checkout was clean.
Reviewed PR #23-26 architecture in MONTHLY_HISTORICAL_REPLAY.md,
HISTORICAL_RECOVERY.md, HISTORICAL_RECOVERY_ROOT_CAUSES.md and
HISTORICAL_EXECUTION_EVIDENCE.md, and the actual implementation.

## Existing Integration Points

| Component | Working behavior / constraint |
| --- | --- |
| HistoricalRequestManager / DatasetIngestor | Shared throttling, checksum cache, paginated Parquet, resumable acquisition. Reuse; no new downloader. |
| Execution converter / indexed tape | Real cached immutable SQLite archive, bounded cursors. Does not establish original receipt/revisions. |
| TradeFeatureBuilder / research features | Tape-specific minute rules, bounded IDs, as-of volume prefixes, ambiguity flags, checksum sidecars. Research-only; reuse unchanged. |
| Evidence diagnostics | Explicit gaps and source candidates. Manifest booleans cannot enroll execution evidence. Preserve gates. |
| Monthly engine / broker / ledger / checkpoints | Frozen V4 scanner/risk/trader, latency/spread/liquidity/settlement simulation, isolated journals, exact-state recovery. Reuse offline primitives, not verified admission. |
| AutonomousSupervisor / PaperBroker | Existing explicit paper controls, schedules, reconciliation and risk authority. Recorder must not start or reset these. |
| Composite / Trend / Chart / V4 | Existing deterministic signals and transformations. Keep formulas, thresholds, weights and sizing unchanged. Capture boundaries, not rewritten strategy logic. |
| Journal / Performance Lab | Persistent production journals and metrics. New systems must use separate stores and never register their results as official validation. |
| API / frontend | FastAPI dependencies, Next.js responsive dashboard panels, local API proxy. New sensitive endpoints need local-only or bearer authorization. |

## Known Actual Data

September 1 SPY: 2,917,452 archive events including warmup; 390 bars,
2,363,981 quotes, 545,281 trades, 20 prior bar sessions. Derived minute OHLC
matches final REST; one volume mismatch and one order-ambiguous minute remain.
The frozen execution trade filter rejects CTA space conditions. SIP is not the
frozen IEX production feed. Snapshot volume, original universe/driver, complete
halt/LULD and corporate-action entitlement evidence are absent. QQQ benchmark
history is required by the V4 relative-strength path and is not in this archive.
No historical options/news/SEC/macro substitutes are permitted.

## Implementation Order

1. Add explicit retrospective research requests, a separately labeled feature
   adapter and tape-aware research print index. Reuse existing cached Parquet,
   calendar, V4, broker mechanics, ledger and checkpoint codec. Require explicit
   RTH-volume/final-warmup approximations; disclose feed and fixed-universe bias.
2. Run September 1 chronologically. Missing mandatory execution/reference
   evidence permits signal diagnostics only, never an invented P/L or valid
   zero-trade claim. Expand no data acquisition before a defensible one-day run.
3. Add authenticated append-only, rotating/compressible evidence logs with a
   bounded background writer, queue/disk faults, signed manifests and recovery
   gaps. Instrument provider ingress, universe, cache, scanner, risk, supervisor
   and order boundaries without changing their returned values.
4. Add offline decision-boundary replay using original received input results,
   frozen model/scanner state and recorded clocks. Compare recomputed signals
   and risk outcomes; report unsupported/concurrent boundaries and first
   divergence. Broker fills remain recorded outcomes, not independently proven.
5. Add Historical Research and Forward Validation panels using current styles
   and icons. Wire all controls to APIs; raw recordings never go to the browser.
6. Test isolation, no-look-ahead, costs/accounting, data faults, recovery,
   authentication, log integrity, recomputation/divergence and UI actions.
   Run the existing backend/frontend/browser/lint/build/audit suites. Separately
   label mock, real-cache and actual live-observation results.

## Safety and Expected Limits

Live stays locked. No paper auto-start or broker reset. Research is not a
verified replay and always has official_validation=INVALID. Observation-only
recording does not submit orders or authorize existing paper controls. A
recording fault makes completeness partial/missing; explicitly authorized paper
capture may block new entries while protective management remains available.
Original receipt completeness cannot be inferred from a quiet feed, and a
mid-session recording cannot certify a whole session. Recorder replay starts
from captured decision boundaries; full scheduler/queue and independent paper
fill reproduction require additional evidence and are not assumed.

Reports must identify acceptance criteria that remain blocked or untested.
