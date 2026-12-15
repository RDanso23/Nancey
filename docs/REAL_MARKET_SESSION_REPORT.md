# Nancey real market session report

Repository RDanso23/Nancey, branch `codex/real-market-experience`, draft [PR #29](https://github.com/RDanso23/Nancey/pull/29). Start main 15925c2; implementation `c711f259bbed86151d14a5f1c089c3771ff2eda3`. Main was not merged or changed. ECLIPSE files were not modified by this task.

## Outcome

The actual authenticated probe reached Alpaca but failed: both paper market-clock and market-data snapshots returned **HTTP 401**. Credentials existed in Actions, but Alpaca rejected them. **Zero authentic observations, zero fresh observations, zero new rows.** Nancey's paper engine was deliberately not started after the failed real-data preflight. No longer collection was launched; this report does not claim live experience or trading results.

[Failed real-source probe](https://github.com/RDanso23/Nancey/actions/runs/49634016701), [machine-readable observed result](real-market-probe-result.json), [passing Backend CI](https://github.com/RDanso23/Nancey/actions/runs/49634124174). Observation/diagnostic artifacts were uploaded by the failed probe. No secret values were retrieved or printed; GitHub's workflow used the configured secrets internally.

## Implemented work

- Optional strict real-source mode: refuses demo quote/bar fallback, invalid/missing source timestamps, failed/incomplete provider responses and synthetic cache priming.
- Latest actual bar window returned chronologically. Unknown quote/average volumes remain 0 rather than fabricated; observed trade sizes can contribute actual volume. A fresh trade cannot repaint stale bid/ask as fresh.
- Read-only authenticated snapshot/clock collector with strict price/OHLC/timestamp validation, source/feed/freshness metadata, deduplicated SQLite persistence and atomic JSON checkpoints.
- Existing paper workflow now accepts a bounded 1–120 minute window, validates genuine source observations before starting, restores prior same-branch successful observation archives, and saves raw observations/decisions/diagnostics.
- Trade/risk limits and the disabled real-money gate preserved. No real-money order path was added or enabled.

Modified files: `.env.example`, two Actions workflows, `.gitignore`, README, provider/config/real-time source, four tests (two new feed/collector suites plus corrected calibration/discovery fixtures), and real-market documentation. New collector: `scripts/collect_real_market_experience.py`. `alpha_realtime.py` has comment-only obsolete-noqa cleanup. Exact implementation inventory: `git show --stat c711f259bbed86151d14a5f1c089c3771ff2eda3`.

## Validation

- **228 backend tests passed** locally after the same database initialization used by CI; Backend CI also passed on Python 3.11.
- Ruff passed using the CI working directory and command; dependency checks, Python compilation, workflow YAML/paper-mode checks and whitespace checks passed.
- Two inherited calibration/discovery failures were reproduced on clean main. Tests were corrected to require real executed evidence rather than shadow-only promotion/unproven rewards. Production calibration, sizing and risk thresholds were not changed.
- The real network probe FAILED with authentication errors; mocked provider tests do not override that result.

No strategy win rate, return, execution quality or profitable learning was measured. The collector cannot infer improvement from collecting quotes alone.

## Remaining access and limitations

Update **ALPACA_PAPER_API_KEY** and **ALPACA_PAPER_SECRET_KEY** using valid Alpaca paper-account credentials in [repository Actions secrets](https://github.com/RDanso23/Nancey/settings/secrets/actions). Keep values out of chat/Git. Once updated, rerun the two-minute probe on this branch; only after valid current observations should a longer session start.

IEX is a single-exchange feed, not full consolidated-market/options coverage. Quote average-volume can remain unknown, so unchanged liquidity rules may reject paper entries. Paper fills/P&L are simulations. Raw observations and completed journals are archived; pending shadow and after-hours learning remain RAM-only. Trading account state is not automatically restored into a new isolated run. Artifact retention is 30 days, so durable long-term hosting/storage remains a deployment task.

Next priority: credential repair, successful authenticated probe with actual timestamps/freshness counts, then a bounded live-source paper collection. Do not call the bot running on real data until that evidence exists.
