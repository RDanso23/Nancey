from datetime import UTC, datetime

import httpx
import pytest

from app.adapters.broker.alpaca import AlpacaBroker
from app.adapters.broker.alpaca_paper import AlpacaPaperBroker, BrokerStateUncertain
from app.adapters.market_data.alpaca import AlpacaBasicProvider, MarketDataUnavailable
from app.config import Settings
from app.domain.schemas import Order, Quote


def make_broker(handler):
    settings = Settings(
        _env_file=None,
        alpaca_paper_api_key="test-paper",
        alpaca_paper_secret_key="test-secret",
        nancy_alpaca_order_wait_seconds=0,
        nancy_alpaca_order_poll_seconds=0.05,
    )
    broker = AlpacaPaperBroker(settings, httpx.MockTransport(handler))
    broker.set_quote(
        Quote(
            symbol="MSFT",
            bid=99.99,
            ask=100.01,
            last=100,
            volume=1_000_000,
            avg_volume=500_000,
        )
    )
    return broker


class AlpacaExchange:
    def __init__(self, partial=False, lose_ack=False, reject=False, closed=False):
        self.order = None
        self.posts = 0
        self.partial = partial
        self.lose_ack = lose_ack
        self.reject = reject
        self.closed = closed

    def __call__(self, request):
        import json

        assert request.url.host == "paper-api.alpaca.markets"
        path = request.url.path
        if path == "/v2/account":
            return httpx.Response(
                200,
                json={
                    "id": "paper",
                    "status": "ACTIVE",
                    "equity": "2000",
                    "last_equity": "2000",
                    "cash": "2000",
                    "buying_power": "4000",
                },
            )
        if path == "/v2/assets/MSFT":
            return httpx.Response(200, json={"tradable": True, "status": "active"})
        if path == "/v2/clock":
            return httpx.Response(
                200,
                json={
                    "is_open": not self.closed,
                    "timestamp": datetime.now(UTC).isoformat(),
                },
            )
        if path == "/v2/orders:by_client_order_id":
            return (
                httpx.Response(200, json=self.order)
                if self.order
                else httpx.Response(404)
            )
        if path == "/v2/orders" and request.method == "POST":
            self.posts += 1
            payload = json.loads(request.content)
            if self.reject:
                return httpx.Response(422, json={"message": "Rejected"})
            self.order = {
                **payload,
                "id": "broker-order",
                "status": "partially_filled" if self.partial else "filled",
                "filled_qty": "1" if self.partial else payload["qty"],
                "filled_avg_price": "100.01",
            }
            if self.lose_ack:
                raise httpx.ReadTimeout("Acknowledgement lost", request=request)
            return httpx.Response(200, json=self.order)
        if path == "/v2/orders/broker-order" and request.method == "DELETE":
            self.order["status"] = "canceled"
            return httpx.Response(204)
        if path == "/v2/positions":
            positions = (
                []
                if self.order is None
                else [
                    {
                        "symbol": "MSFT",
                        "qty": self.order["filled_qty"],
                        "avg_entry_price": "100.01",
                        "current_price": "100",
                        "unrealized_pl": "-0.01",
                    }
                ]
            )
            return httpx.Response(200, json=positions)
        raise AssertionError((request.method, path))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "partial,lose_ack", [(False, False), (True, False), (False, True)]
)
async def test_actual_execution_confirmation_partial_cancel_and_timeout_no_duplicate(
    partial, lose_ack
):
    exchange = AlpacaExchange(partial=partial, lose_ack=lose_ack)
    broker = make_broker(exchange)
    order = Order(
        symbol="MSFT", side="buy", qty=2, order_type="limit", limit_price=100.01
    )
    result = await broker.submit_order(order)
    assert result.filled_qty == (1 if partial else 2)
    assert result.status.value == ("canceled" if partial else "filled")
    assert broker.positions["MSFT"].qty == result.filled_qty
    again = await broker.submit_order(order)
    assert again.id == result.id
    assert exchange.posts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reject,closed", [(True, False), (False, True)])
async def test_broker_rejection_and_closure_cannot_be_reported_as_fill(reject, closed):
    exchange = AlpacaExchange(reject=reject, closed=closed)
    broker = make_broker(exchange)
    result = await broker.submit_order(
        Order(symbol="MSFT", side="buy", qty=2, order_type="market")
    )
    assert result.status.value == "rejected"
    assert result.filled_qty == 0
    assert not broker.positions


@pytest.mark.asyncio
async def test_insufficient_buying_power_is_rejected_before_post():
    exchange = AlpacaExchange()
    broker = make_broker(exchange)
    result = await broker.submit_order(
        Order(symbol="MSFT", side="buy", qty=30, order_type="market")
    )
    assert result.status.value == "rejected"
    assert exchange.posts == 0


@pytest.mark.asyncio
async def test_blocked_account_fails_closed():
    broker = make_broker(
        lambda request: httpx.Response(
            200,
            json={
                "id": "paper",
                "status": "ACTIVE",
                "trading_blocked": True,
                "equity": "2000",
                "last_equity": "2000",
                "cash": "2000",
                "buying_power": "2000",
            },
        )
    )
    with pytest.raises(BrokerStateUncertain):
        await broker.get_account()


def test_live_host_and_legacy_live_adapter_are_inaccessible():
    with pytest.raises(ValueError):
        AlpacaBroker(Settings(_env_file=None, alpaca_paper_base_url="https://api.alpaca.markets"))
    with pytest.raises(ValueError):
        AlpacaPaperBroker(
            Settings(_env_file=None, alpaca_paper_base_url="https://api.alpaca.markets")
        )
    with pytest.raises(RuntimeError):
        AlpacaBroker(
            Settings(_env_file=None, nancy_live_trading_enabled=True), live=True
        )


@pytest.mark.asyncio
async def test_configured_market_data_failure_never_falls_back_to_demo(monkeypatch):
    provider = AlpacaBasicProvider(
        Settings(
            _env_file=None, alpaca_paper_api_key="test", alpaca_paper_secret_key="test"
        )
    )

    class FailedClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("Feed offline")

    monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs: FailedClient())
    with pytest.raises(MarketDataUnavailable):
        await provider.get_quote("MSFT")
    with pytest.raises(MarketDataUnavailable):
        await provider.get_bars("MSFT")
    with pytest.raises(MarketDataUnavailable):
        provider._parse_market_timestamp(None)
