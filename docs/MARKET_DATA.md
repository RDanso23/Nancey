# Market Data

The backend uses a `MarketDataProvider` abstraction.

Implemented providers:

- `AlpacaBasicProvider`
- `AlpacaFullMarketProvider`
- `FutureDataProvider`

Basic mode is functional with limited visibility. If Alpaca credentials are missing, the provider uses deterministic demo data so the rest of Nancy remains runnable and testable.

Full-market mode can be activated later through the API/dashboard. Nancy runs an entitlement test and only enables full-market flags after provider capability checks pass.
