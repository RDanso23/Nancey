# Nancy Alpha Discovery V3

Alpha Discovery V3 is Nancy's profitability-research layer for finding and scaling repeatable trading edge while preserving the existing portfolio Risk Manager and live-trading lock.

## Profit objective policy

Nancy tracks **$250/week** and **$1,000/month** as aggressive stretch objectives. There is no programmed upside cap: if qualified positive-edge opportunities produce more, Nancy may keep earning. These numbers are not guaranteed minimum income and are never used to force trades, increase hard drawdown limits, bypass concentration controls, or chase losses.

The operating rule is: **maximize qualified after-cost expected value, not trade count**.

## Setup miner and champion/challenger registry

Every matured executed or shadow setup is fingerprinted and scored by after-cost R outcome. Executed fills carry more evidence weight than shadow observations, while their raw counts remain separate so simulated research can never masquerade as realized trading performance.

Setup families move through four states:

- **champion** — deeper sample, positive expectancy, healthy profit factor, conservative win-probability support, useful favorable excursion, and limited dependency on one giant winner;
- **challenger** — promising but less-established positive evidence;
- **watch** — insufficient evidence; only unusually strong setups may be explored;
- **disabled** — sufficiently sampled negative expectancy/profit factor.

Nancy ranks champion opportunities ahead of weaker setup families instead of simply ranking by raw Opportunity Score.

## Probability and expected-value ranking

V3 starts with Nancy's calibrated V2 probability estimate, then blends only past evidence from the setup/strategy miner, true SPY/QQQ relative strength, volume acceleration, catalyst context, transaction costs and market structure.

The final decision still must pass the existing Turbo quality gate and calibrated EV gate. V3 then applies a stricter state-specific probability/EV requirement. Unknown/watch setups require the strongest evidence. A historically negative setup can be disabled even when its raw score looks attractive.

## MFE/MAE exit intelligence

V3 records maximum favorable excursion (MFE), maximum adverse excursion (MAE) and holding-time behavior. Mature setup statistics are used to learn bounded:

- partial-profit R levels;
- runner targets;
- stop tightening fractions;
- low-follow-through time stops.

Learned exits may tighten or improve trade management but do not expand the original hard risk budget.

## Aggressive smart sizing

V3 uses the setup state as an additional size cap:

- watch: small exploration size;
- challenger: moderate size;
- champion: larger size;
- elite high-conviction champion: may request a larger allocation.

Every request is still bounded by Nancy's pre-existing buying power, total portfolio exposure, position concentration, sector/correlation, drawdown, daily-loss and High-Conviction limits. Discovery sizing can reduce the Risk Manager's position; it cannot expand a hard limit.

Pyramiding is restricted to already-protected winners whose learned strategy is a positive champion.

## Broader opportunity universe

On live/basic Alpaca data, Nancy refreshes a liquid opportunity universe from Alpaca most-active and mover screeners when available, then keeps SPY/QQQ for benchmark context. The real-time set is capped at the configured equity WebSocket symbol entitlement. If screeners are unavailable, Nancy falls back to a curated liquid universe rather than lowering data-quality standards.

Historical V3 replay expands the stock universe beyond the original ten symbols.

## Historical catalyst intelligence

When Alpaca historical news is available, V3 loads public news for replay dates and exposes an article to the scanner only after the simulated clock reaches the article timestamp. If news is unavailable, no synthetic catalyst is invented.

Real-time public news and SEC/EDGAR infrastructure from Alpha V2 remain active in paper runtime.

## Frozen walk-forward validation

The V3 validator supports a train-then-freeze workflow:

1. learn only from an earlier chronological training period;
2. freeze executed-trade, shadow, promotion and exit learning;
3. run a later untouched holdout;
4. require real historical data, reconciled metrics and zero future-data leakage.

This prevents Nancy from improving her score by learning from the same holdout used to judge her.

## Promotion gate

Paper edge is not considered validated until all configured conditions pass, including:

- at least 100 actual executed trades;
- after-cost expectancy of at least +0.08R;
- profit factor of at least 1.25;
- no excessive dependency on one winner;
- at least two champion setup families;
- substantial shadow-research depth.

Passing this gate still **does not automatically enable live trading**. Nancy's separate live-trading gate remains authoritative.

## Interpretation

Alpha Discovery V3 is designed to make Nancy more aggressive where evidence supports an edge and more defensive where it does not. It cannot guarantee $1,000 per month or any other return. A $1,000 gain on a $2,000 account would represent a 50% monthly return, so the objective is intentionally very aggressive and should never be treated as a guaranteed floor.
