# Live Trading Safety

Live trading never activates automatically.

Required gates:

1. Valid live broker credentials
2. User authentication
3. Configured risk limits
4. System-health checks
5. Broker reconciliation
6. Explicit confirmation
7. Typed confirmation: `ENABLE LIVE TRADING`

AI cannot enable live trading. In the current development build, the live gate reports status but remains ineligible because live reconciliation and production authentication are not enabled.
