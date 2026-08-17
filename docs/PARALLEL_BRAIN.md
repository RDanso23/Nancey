# Nancy Parallel Brain

## Purpose

Parallel Brain lets Nancy analyze multiple symbols at the same time without allowing multiple analysis workers to independently spend the same portfolio buying power.

The design deliberately separates two concerns:

1. **Parallel market analysis** — many symbol brains may work concurrently.
2. **Serialized capital admission** — the portfolio/broker brain remains the final authority over capital.

This avoids the unsafe pattern where independent workers each see the same pre-trade buying power and all assume it is available to them.

## Concurrent symbol analysis

`MarketScanner.scan_raw()` fans each symbol into its own asyncio task. A semaphore limits how many symbol analyses may be active simultaneously, while a per-symbol timeout prevents a slow feed response from holding the whole scan indefinitely.

A failure or timeout for one symbol is isolated to that symbol. Other symbol brains continue and their results can still be aggregated.

The default configuration is:

- `NANCY_PARALLEL_SCAN_WORKERS=8`
- `NANCY_SYMBOL_ANALYSIS_TIMEOUT_SECONDS=6`

For Alpaca, Nancy first uses the multi-symbol latest-quotes endpoint to get one common quote snapshot for the scan. The independent workers then fetch/analyze each symbol's bars concurrently. With the default 10-symbol Basic universe this reduces the normal scan from roughly 20 REST requests to 11 while preserving independent symbol work.

The current market-data adapter is still REST/poll based. Parallel Brain therefore means symbols in the same scan are analyzed concurrently; it does **not** claim tick-by-tick WebSocket ingestion. Alpaca's real-time stock WebSocket/multi-symbol stream is the preferred future ingestion layer for sub-second event-driven spike detection.

## Exact-time/co-occurring opportunities

When NVDA, AMD, TSLA, or other symbols are present in the same scan, their bar retrieval and intelligence work can run independently instead of waiting for the previous symbol to finish. The scanner schedules the full symbol set immediately and bounded workers continue consuming it while other symbols are still being analyzed. The shared bulk quote snapshot also keeps the price observations for a scan closer together in time.

This prevents the former serial pattern:

`NVDA -> finish -> AMD -> finish -> TSLA`

and replaces it with concurrent work:

`NVDA brain || AMD brain || TSLA brain || ...`

The composite engine still aggregates completed evidence into a ranked opportunity set after the concurrent scan pass.

## Atomic capital safety

Analysis is parallel; spending is not.

`PaperBroker.submit_order()` uses a single `asyncio.Lock` around the complete order-admission critical section: preflight, buying-power calculation, fill, cash mutation, position mutation, and final account refresh. If two workers ever attempt orders concurrently, the second cannot calculate an affordable fill until the first has finished mutating shared cash/positions.

The paper/replay traders also keep final opportunity entry consideration serialized. Parallel brains generate candidates, while the central portfolio/risk brain decides which candidate gets capital next.

This mirrors broker behavior where open orders consume buying power and should not be treated as reusable capital.

## Four normal trades + exceptional extension

Nancy now has two distinct limits:

- `NANCY_NORMAL_TRADES_PER_DAY=4` — ordinary daily trade budget.
- `NANCY_MAX_TRADES_PER_DAY=6` — absolute hard ceiling.

Trade 5 or 6 is **not automatically available**. It can pass only if the exceptional extension is enabled and the opportunity passes every exceptional gate:

- High-Conviction candidate.
- Opportunity Score at least 98.
- At least 4 independent confirmations.
- No conflicting signals.
- Trend Score at least 95.
- Chart Score at least 85.
- Catalyst Score at least 60.
- Execution Score at least 90.
- Opportunity risk meter at most 20.
- No possible MNPI.
- Existing drawdown, exposure, sector/correlation, concentration, position-count, buying-power, and hard-loss limits still pass.
- The sized position's modeled target profit is at least `$500` after modeled round-trip paper slippage.

The `$500` value is a **modeled target-profit threshold**, not a promise or certainty that a trade will make $500. Nancy cannot know a future trade will profit.

The expected-profit calculation currently follows the existing paper/replay target model: target move = `2 x stop distance`, less modeled round-trip slippage, multiplied by the finally allowed position value.

## Why the normal trade budget is not part of market risk

The Risk Meter measures portfolio/market danger. The four-trade budget is an admission policy. Nancy therefore does not inflate the market Risk Meter merely because four trades have already occurred. The final approval gate applies the normal budget and may bypass it only after the exceptional precheck passes.

The absolute six-trade ceiling remains part of the risk snapshot and cannot be bypassed.

## Tests

`tests/backend/test_parallel_brain.py` covers:

- Two or more symbols actually being analyzed concurrently.
- One bulk quote snapshot being used instead of per-symbol quote calls when the provider supports it.
- Concurrent paper orders never overspending shared cash.
- Trade 5 failing when modeled target profit is below $500.
- Trade 5 passing only when the full exceptional gate and modeled $500 threshold pass.
- The six-trade absolute ceiling remaining non-bypassable.

## Production data path

For production-grade event timing, the next market-data layer should consume Alpaca's real-time multi-symbol WebSocket feed and push quote/trade/bar events into a bounded queue feeding the same symbol-analysis workers. The concurrency and atomic capital architecture in this change is compatible with that migration.
