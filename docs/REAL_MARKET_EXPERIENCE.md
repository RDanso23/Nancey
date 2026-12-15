# Real market experience collection

Nancey can collect authenticated Alpaca IEX observations while running its existing paper engine. The opt-in real-only mode refuses synthetic quote/bar fallback and preserves provider timestamps. It does not enable real-money orders or change strategy/risk thresholds.

## Start an authenticated collection

Configure repository secrets ALPACA_PAPER_API_KEY and ALPACA_PAPER_SECRET_KEY securely in GitHub Actions. Never paste keys into chat or commit them. The existing Nancy Today Paper Trading workflow accepts duration_minutes from 1–120 and can run against this feature branch. It first verifies an actual timestamped authenticated response, starts the strict real-source paper engine, records observations, stops the session and uploads results.

Artifacts:

- nancy-real-market-experience contains real-market-experience.sqlite3 and its JSON summary. The next successful run on the same branch restores this observation database, so repeated snapshots are deduplicated rather than counted as new experience.
- nancy-paper-session-results contains the collection, decisions/journal, statuses, paper equity/report, diagnostics and a consistent SQLite backup. The trading database is evidence, not automatically restored as a wallet into a new run.

Each run uses an isolated paper session. Existing hosted sessions and balances are not reset. Current paper gates may reject trades when actual volume/average-volume evidence is unavailable. Collector observations are real source data; paper fills/P&L remain simulations, and raw collection alone does not prove profitable learning.

## Data contract

Only read-only authenticated Alpaca data snapshots and paper market-clock requests are used by the collector. It has no orders endpoint. Ten default symbols match Nancey's scanner: AAPL, AMD, AVGO, META, MSFT, NVDA, QQQ, SMCI, SPY and TSLA. IEX is one exchange's feed, not consolidated full-market or options coverage.

Every admitted observation requires a valid timezone-aware source timestamp and is labeled with feed, source type, receive time and actual freshness. The database stores the source payload and a deduplication ID. Missing, malformed or future timestamps do not become timestamp-now records. Closed-market/stale/historical/unknown-clock records are not labeled fresh. A run with only prior database rows and no new authenticated observations fails. A duplicate-only authenticated response can succeed without inflating row count.

The strict provider is enabled with NANCY_REQUIRE_REAL_MARKET_DATA=true. Missing credentials, REST failures, incomplete quotes/empty bars and invalid data raise RealMarketDataUnavailable. Real quote volume and average-volume are 0/unknown when not supplied by the endpoint; observed stream trade sizes can contribute real volume, but no invented liquidity baseline is used. Existing risk/liquidity rules remain authoritative. Historical bar requests fetch the latest window and return chronological bars.

## Local command

Install backend dependencies, securely configure paper credentials in the process environment, then run:

```sh
python scripts/collect_real_market_experience.py --duration-seconds 120 --interval-seconds 15 --output-dir paper-artifacts
```

The summary reports provider/feed, market_open, run_observation_count, new_count, fresh_count, stale_count, source timestamp range, unknown symbols, errors and lifetime database counts. Those counts are evidence of received data, not trades or returns. API secrets are excluded from artifacts.

## Experience limits

Executed paper decisions/outcomes persist in journals. Raw observations persist in the collector database. Pending shadow observations and after-hours statistics are currently memory-only; this patch does not claim to persist or retrain all internal models. The collection workflow disables unrelated after-hours demo research and leaves the real-money gate disabled. Longer validation, outcome analysis and sufficiently large samples are required before drawing performance conclusions.

The session report records actual dispatches, results, failures, test counts and remaining access requirements.
