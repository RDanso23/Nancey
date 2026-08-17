# Options Engine

The options architecture supports:

- long calls
- long puts
- debit call spreads
- debit put spreads

`OptionsIntelligenceEngine` ranks contracts by liquidity, spread, delta quality, open interest, and volume. `ExpectedMoveEngine` compares implied expected movement with actual movement.

Live 0DTE remains off by default. Historical options replay should use real historical contract bid/ask and Greeks where available; Nancy must not fake options P&L from underlying stock movement.
