# Historical Data and Provenance Recovery

See [the pre-implementation root-cause report](HISTORICAL_RECOVERY_ROOT_CAUSES.md).
Work is isolated on `codex/historical-data-provenance-recovery`, stacked on
monthly replay PR #23. Live remains disabled; acquisition constructs no broker.
Production strategy, scoring and portfolio-risk rules are unchanged.

## Request Coordination

Both historical providers use `HistoricalRequestManager`. It supplies a FIFO
queue per manager, process-local request deduplication, cross-process file-locked
deduplication and a checksum-verified compressed SQLite page cache. The shared
SQLite budget and network-dispatch lock coordinate every historical process
using the same cache directory. Tokens have capacity one; completion updates
prevent reserved requests from arriving in a delayed burst.
Relative cache and raw-dataset paths resolve against the application/repository
root rather than the shell's launch directory. Explicit absolute paths remain
supported; all cooperating processes must use the same configured cache.

The defaults are 120 market-data requests/minute and 60 per endpoint. Provider
headers can lower those limits, not increase configured limits. Retry-After
(seconds or HTTP date), reset/remaining headers and bounded exponential backoff
with jitter are honored. Authentication/entitlement errors are not retried.
An excessive provider wait fails explicitly rather than retrying early. Market
data and trading have independent reservation namespaces; this manager only
transmits allowlisted historical **market-data GETs**, never Trading API calls.
Real-time production clients are unchanged and may consume additional provider
quota; this cannot guarantee that Alpaca will never issue another 429.

GitHub historical workflows share `alpaca-historical-network` with cancellation
disabled. Long research is workflow-dispatch only, not automatic on every PR.
Separate GitHub runners cannot share local SQLite, so remote network workflows
are serialized. GitHub concurrency has one running and one pending slot; newer
pending runs can replace older pending runs. It is not a durable job queue.
Historical caches are restored only in private repositories; the recovery PR
check never restores licensed raw caches. Public artifacts contain metadata only.

## Resumable Acquisition

`HistoricalDatasetIngestor` writes one zstd-compressed Parquet part per API page
and atomically advances a dataset manifest after that part is durable. Restart
validates part checksums/counts and resumes the saved token. Repeated tokens,
corrupt caches, malformed rows and naive/out-of-range timestamps fail closed.
Successful HTTP page caching also allows older research loaders to replay their
pagination without requesting already downloaded pages again.

Metadata records provider/feed, exact symbol, interval, adjustment/symbol-mapping
policy, counts, page tokens, download times and checksums. Raw event timestamps
retain nanosecond precision. Conversion to Python's microsecond decision clock
rounds availability **up**, never earlier than the source event.

Supported acquisitions: raw one-minute bars, SIP/IEX trades and quotes, corporate
action reference records, and news when required. `asof=-` prevents present-day
ticker remapping in new raw acquisition. Legacy research now uses its historical
date for mapping but retains its existing adjusted-bar assumptions; it is not
promoted to the stricter monthly execution dataset.

Corporate records preserve supplied identifiers, but are not a complete historic
security master, halt tape or entitlement engine. News keeps raw creation/update
metadata: revised contents are never assumed available at initial publication.
Historical universe membership cannot be reconstructed from today's screener.
Calendar intervals come from XNYS in America/New_York, including holidays/early
closes. September uses 21 sessions plus 20 warmup sessions, August 4-31.

Commands, from the repository root:
```bash
# Exact coverage and model-source audit; works without credentials.
PYTHONPATH=backend .venv/bin/python scripts/historical_recovery.py
# Actual source check and a bounded full-bar download, not a profitability test.
PYTHONPATH=backend .venv/bin/python scripts/historical_recovery.py \
  --symbols SPY --kinds bars --download --probe
# Full paginated tape acquisition for supplied candidates. May be very large.
PYTHONPATH=backend .venv/bin/python scripts/historical_recovery.py \
  --symbols SPY,QQQ,AAPL --kinds bars,quotes,trades,corporate_actions --download
# Only request news when needed by the frozen strategy.
PYTHONPATH=backend .venv/bin/python scripts/historical_recovery.py \
  --symbols AAPL --kinds news --download
```
Configure existing Alpaca paper credentials locally through the secret manager
or untracked environment file. Do not paste keys into chat or commit them.
The Parquet dataset directory is raw acquisition, **not an executable monthly
manifest**. Normalization, as-of candle revisions/snapshot inputs, halt coverage,
universe proof and execution provenance are still required. The old JSONL
acquisition command remains compatible but buffers whole datasets; prefer the
new page-partitioned pipeline for substantial downloads.

## Model Categories

The request and monthly UI now expose:
- **HISTORICAL_AS_OF** (default): requires authentic matching pre-period model
  evidence, source/version, transforms, weights, risk and training provenance.
- **RETROSPECTIVE**: explicitly freezes today's current runtime model, which
  may include later training. It is never historically out-of-sample.

`verify_model_bundle` verifies artifact/evidence checksums, aware timestamps,
training dataset identity/cutoff, source/version, feature transforms, weights,
risk metadata and an independently retrieved artifact/manifest anchor. A bundle
cannot certify its own anchor. No authentic matching pre-September artifact
was recovered in the inspected Git/PR-artifact/local-file scope. No trusted model
catalog is enrolled in the runtime, so Historical-As-Of remains blocked; the
audit verifier does not automatically activate a supplied bundle.

Retrospective removes only the unsupported historical-model claim. It does not
remove market-data freshness, availability, candle, universe, risk, reconciliation
or account-isolation checks. Both modes freeze learning. Post-period trained
weights are explicitly disclosed; future market observations are still forbidden.
Neither category counts as official validation automatically.

In Practice -> Monthly Historical Replay select September 2026, $2,000, scenario
and **Retrospective**, then Start Monthly Replay. If data remains unavailable,
the report is INCOMPLETE with null P/L/drawdown, not a successful zero-trade month.

New optional API input: `validation_category` on the existing monthly
preflight/start endpoints. No new application tables or schema migration are
needed: requests/reports are persisted in the existing independent JSON record.
The separate historical-cache SQLite schema is managed by its module.

## Verification and Limits

Local checks: 231 backend tests, including 26 new recovery cases; 8 frontend
unit tests. Ruff, frontend type check/build, pip check and both dependency audits
passed. Frontend lint is the repository's TypeScript check, not ESLint. Browser:
monthly desktop/mobile passed; the Paper-control smoke safely skipped during
the real open market. Screenshots are `monthly-desktop.png` / `monthly-mobile.png`.
After the real market closed, the final browser rerun passed **both tests**,
including Paper start/pause/resume/halt/stop and monthly account isolation.
Final implementation SHA `6ee964fc368c06555f72d0cd0f52e1a328b89a70` passed
backend, historical-data-only and read-only-recovery GitHub checks.

Stress tests use mock HTTP, not a load test against Alpaca: four managers share
80 requests under a 20/minute budget; four spawned processes send 32 requests
under a 1,200/minute test budget with enforced dispatch spacing. Tests also cover
429/reset/Retry-After recovery, bounded retries, cache corruption/deduplication,
pagination interruption/resume, nanoseconds, missing coverage and model anchors.
The existing deterministic replay, capital-continuity and account-isolation
tests remain intact.

The clone also clears inherited present-day catalyst headlines/event IDs: the
production scorer's age clamp otherwise treats a future event as fresh. The
original live/paper brain is untouched, and an extended regression test proves
both historical cache clearing and production-state preservation.

## Actual Remote Coverage

At implementation SHA `11075912d77d2adff515c554d9ac5215a0ecc65e`, all three
PR checks passed: backend, September availability and read-only recovery.
The recovery Actions run `38293169870` acquired **41 complete paginated SPY
SIP bar datasets**, including 20 warmup sessions, with **16,031 raw records**.
The inclusive API end includes close-boundary bars; this count is not a claim
that every row is a tradable regular-session minute or point-in-time revision.
Each September session also returned quote/trade/bar samples: **21 of each**.
The manager reported **104 requests, 0 retries** in that acquisition/probe.
This verifies real remote access and bounded raw acquisition, not full tape.

The 30-candidate matrix contains **41 covered / 3,690 requested datasets**,
leaving **3,649 absent from that cache**. They are not declared inaccessible at
Alpaca; they have not been downloaded or verified. Local credentials are absent,
so the local matrix still has zero covered datasets. Public CI intentionally
uploads metadata only; raw Parquet from that ephemeral runner is not delivered
to this computer. A local authenticated download or authorized persistent
private cache is needed for reusable raw data.

The actual metadata artifact `11767388244` was downloaded and checked against
GitHub's ZIP SHA-256 `338f51b94ebca0fc1482f5752d942df59cb742d50042f99e5ab76ee135727ccf`.
Its unmodified files are in `historical-recovery/remote-1107591/`, including
the exact date/symbol/type coverage matrix and model-source audit.

No authentic model bundle was recovered. Historical-As-Of remains unavailable.
Retrospective is offered with explicit post-period-model disclosure, but the
attempted September run still fails data preflight. Starting capital is $2,000;
ending capital, P/L and max drawdown are null for all three execution scenarios.
No executed-trade journal or profitable result is invented. The frozen attempted
run export is `historical-recovery/september-attempt.json`.

Remaining: complete universe quote/trade tape, real as-of revisions/snapshot
volumes and halt/identity data; historical model enrollment; raw-Parquet to
verified execution-archive promotion; full SIP-month streaming replay scaling;
exact transient restart restoration. Old adjusted-bar research remains modeled
research, not credible exact historical execution. Unknown P/L is never invented.

Provider references: [market-data budgets](https://docs.alpaca.markets/us/docs/about-market-data-api),
[symbol mapping/adjustments](https://docs.alpaca.markets/us/v1.1/reference/stockbars),
[corporate actions](https://docs.alpaca.markets/us/v1.1/reference/corporateactions-1).
