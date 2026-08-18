# Alpha Profit V4

Alpha Profit V4 is Nancy's profit-focused research and paper-trading layer. It is intentionally aggressive when statistically supported edge exists, but the weekly $250 and monthly $1,000+ values are stretch objectives rather than guaranteed income floors.

## What V4 changes

- Adds setup-specific entry quality using momentum, volume acceleration, benchmark-relative strength, VWAP distance, support/resistance structure, signal confirmation depth and public catalyst alignment.
- Expands public catalyst language for earnings, guidance, contracts, analyst actions, dilution, accounting issues, cyber incidents and other material events.
- Keeps V3 champion/challenger/disabled setup mining and MFE/MAE exit learning.
- Allows larger evidence-based sizing for mature champions while the existing portfolio exposure, concentration, sector/correlation, drawdown and hard-loss controls remain authoritative.
- Adds an adaptive trade-frequency path. Nancy keeps the normal four-trade budget. Trades beyond that budget, up to the V4 configured cap of eight, require a proven champion setup with executed-trade depth, positive after-cost expectancy, profit factor, modeled EV, win-probability and risk-meter thresholds.
- Keeps the existing exceptional High-Conviction gate separate.

## After-hours Alpha Lab

When orders are not allowed, Nancy continues working instead of idling. The lab:

1. reloads newly completed journal outcomes into the learning brain;
2. settles any live shadow observations whose forward horizon has completed;
3. downloads completed bars for the current research universe;
4. mines counterfactual breakout, pullback/reclaim and momentum samples from completed data;
5. records after-cost outcome R, MFE and MAE as **offline research evidence**;
6. ranks a research-only next-session watchlist;
7. refreshes champion/challenger/disabled strategy evolution status.

The lab never calls broker order methods. Offline samples have a small advisory weight and are stored separately from paper/live executions. Offline evidence can suppress obviously poor exploration and modestly adjust ranking, but **cannot independently promote a setup to champion, satisfy executed-trade promotion requirements, or enable live trading**.

## Profit policy

Nancy should make as much qualified profit as the validated edge allows. There is no artificial upside cap. However:

- $250/week and $1,000+/month are goals, not promises;
- being behind target never lowers entry standards or raises hard risk;
- more than four daily trades require proven champion evidence;
- live trading remains controlled by Nancy's separate live-trading gate;
- paper/replay/offline research results never count as guaranteed future returns.

## Runtime endpoints

- `GET /api/alpha/status` — V4 alpha, strategy evolution and objective status.
- `GET /api/realtime/status` — real-time event/news/SEC brain status.
- `GET /api/after-hours/status` — closed-market lab status, observations and research watchlist.
- `POST /api/after-hours/run` — run one research cycle when orders are not allowed. It refuses to run as an after-hours cycle while orders are permitted.

## Promotion philosophy

A strategy becomes more aggressive only as evidence improves. Executed paper trades remain the strongest proof. Shadow observations remain lower-weighted. After-hours completed-bar research is weaker still and cannot create a champion by itself. This hierarchy is deliberate to reduce overfitting and prevent Nancy from mistaking simulated opportunity for realized edge.
