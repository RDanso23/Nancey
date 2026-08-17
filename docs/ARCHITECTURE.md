# Architecture

Full Nancy is split into device dashboard, secure API, cloud backend, engines, adapters, and storage.

```mermaid
flowchart TD
  UI["Nancy UI / PWA"] --> API["Secure FastAPI API"]
  API --> Runtime["Nancy Runtime"]
  Runtime --> Scanner["Market Scanner"]
  Runtime --> Risk["Risk Engine"]
  Runtime --> Exec["Execution Intelligence"]
  Runtime --> Broker["Broker Adapter"]
  Runtime --> Data["MarketDataProvider"]
  Runtime --> DB["PostgreSQL / SQLite dev"]
  Runtime --> Redis["Redis"]
  Scanner --> Trend["Trend Intelligence"]
  Scanner --> Chart["Chart Intelligence"]
  Scanner --> Strategies["Strategy Registry"]
  Strategies --> Scores["Opportunity Score"]
  Broker --> Alpaca["Alpaca / PaperBroker"]
  Data --> AlpacaData["Alpaca Basic / Full Market"]
```

The backend is the source of truth. Mobile and desktop clients are control surfaces only.

The authority hierarchy is implemented by routing all order decisions through provenance, risk, execution, and broker gates before any order adapter is called.
