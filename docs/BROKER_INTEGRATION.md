# Broker Integration

The backend uses `BrokerAdapter`.

Interface:

- `get_account()`
- `get_positions()`
- `get_orders()`
- `get_buying_power()`
- `get_market_clock()`
- `submit_order()`
- `replace_order()`
- `cancel_order()`
- `cancel_all_orders()`
- `close_position()`
- `close_all_positions()`
- `stream_trade_updates()`

Implemented adapters:

- `PaperBroker`
- `AlpacaBroker`

Strategies never depend on Alpaca-specific code.
