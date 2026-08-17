import asyncio
import json
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import websockets

from app.config import Settings
from app.domain.schemas import Bar


@dataclass(slots=True)
class LiveQuoteState:
    symbol: str
    bid: float = 0.0
    ask: float = 0.0
    last: float = 0.0
    timestamp: datetime | None = None


@dataclass(slots=True)
class TradeTick:
    timestamp: datetime
    price: float
    size: int


@dataclass(slots=True)
class SpikeEvent:
    symbol: str
    timestamp: datetime
    price: float
    price_move_pct: float
    relative_volume: float
    trigger: str


@dataclass(slots=True)
class SpikeBatch:
    bucket: int
    events: list[SpikeEvent] = field(default_factory=list)


class AlpacaLiveEventHub:
    """One real-time perception stream shared by all symbol workers.

    The hub does not place orders. It maintains point-in-time market state, detects both
    sub-minute trade bursts and completed/updated minute-bar spikes, and groups near-simultaneous
    events. Portfolio/risk arbitration remains centralized elsewhere.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.latest: dict[str, LiveQuoteState] = {}
        self.minute_bars: dict[str, deque[Bar]] = defaultdict(lambda: deque(maxlen=240))
        self.recent_trades: dict[str, deque[TradeTick]] = defaultdict(
            lambda: deque(maxlen=4_000)
        )
        self._pending_spikes: dict[int, dict[str, SpikeEvent]] = defaultdict(dict)
        self._symbols: set[str] = set()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._spike_signal = asyncio.Event()
        self.last_error: str | None = None
        self.connected = False

    @property
    def enabled(self) -> bool:
        return bool(
            self.settings.nancy_live_stream_enabled
            and self.settings.alpaca_paper_api_key
            and self.settings.alpaca_paper_secret_key
        )

    async def start(self, symbols: Iterable[str]) -> None:
        self._symbols.update(symbol for symbol in symbols if symbol)
        if not self.enabled or not self._symbols:
            return
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="nancy-alpaca-market-stream")

    async def stop(self) -> None:
        self._stop.set()
        self._spike_signal.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.connected = False

    def quote_state(self, symbol: str) -> LiveQuoteState | None:
        state = self.latest.get(symbol)
        if not state:
            return None
        return LiveQuoteState(
            symbol=state.symbol,
            bid=state.bid,
            ask=state.ask,
            last=state.last,
            timestamp=state.timestamp,
        )

    def latest_stream_bars(self, symbol: str) -> list[Bar]:
        return list(self.minute_bars.get(symbol, ()))

    def drain_spike_batches(self) -> list[SpikeBatch]:
        batches = [
            SpikeBatch(
                bucket=bucket,
                events=sorted(events.values(), key=lambda event: event.symbol),
            )
            for bucket, events in sorted(self._pending_spikes.items())
        ]
        self._pending_spikes.clear()
        self._spike_signal.clear()
        return batches

    async def wait_for_spikes(self, timeout_seconds: float) -> list[SpikeBatch]:
        """Wake on a spike burst after coalescing near-simultaneous WebSocket frames."""
        if not self.enabled:
            await asyncio.sleep(max(0.0, timeout_seconds))
            return []
        if not self._pending_spikes:
            try:
                await asyncio.wait_for(
                    self._spike_signal.wait(), timeout=max(0.01, timeout_seconds)
                )
            except TimeoutError:
                return []
        coalesce_seconds = max(
            0.0, self.settings.nancy_simultaneous_event_window_ms / 1000.0
        )
        if coalesce_seconds:
            await asyncio.sleep(coalesce_seconds)
        return self.drain_spike_batches()

    def ingest_messages(self, messages: list[dict]) -> None:
        """Parse Alpaca stream payloads. Public for deterministic unit tests."""
        for message in messages:
            message_type = message.get("T")
            if message_type == "q":
                self._ingest_quote(message)
            elif message_type == "t":
                self._ingest_trade(message)
            elif message_type in {"b", "u"}:
                self._ingest_bar(message)
            elif message_type == "error":
                self.last_error = str(message.get("msg") or message)

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._run_connection()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - stream failure falls back to REST provider
                self.connected = False
                self.last_error = f"{exc.__class__.__name__}: {exc}"
                if self._stop.is_set():
                    return
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)

    async def _run_connection(self) -> None:
        feed = self.settings.nancy_market_data_alpaca_feed
        url = f"wss://stream.data.alpaca.markets/v2/{feed}"
        key = self.settings.alpaca_paper_api_key
        secret = self.settings.alpaca_paper_secret_key
        if not key or not secret:
            return
        async with websockets.connect(url, open_timeout=10, close_timeout=5) as socket:
            await socket.send(
                json.dumps(
                    {
                        "action": "auth",
                        "key": key.get_secret_value(),
                        "secret": secret.get_secret_value(),
                    }
                )
            )
            auth = json.loads(await socket.recv())
            if not isinstance(auth, list) or not any(
                item.get("T") == "success" and item.get("msg") == "authenticated"
                for item in auth
            ):
                raise RuntimeError(f"Alpaca stream authentication failed: {auth}")
            symbols = sorted(self._symbols)
            await socket.send(
                json.dumps(
                    {
                        "action": "subscribe",
                        "trades": symbols,
                        "quotes": symbols,
                        "bars": symbols,
                        "updatedBars": symbols,
                    }
                )
            )
            self.connected = True
            async for raw in socket:
                if self._stop.is_set():
                    break
                payload = json.loads(raw)
                if isinstance(payload, list):
                    self.ingest_messages(payload)

    def _ingest_quote(self, item: dict) -> None:
        symbol = str(item.get("S") or "")
        if not symbol:
            return
        timestamp = self._timestamp(item.get("t"))
        state = self.latest.setdefault(symbol, LiveQuoteState(symbol=symbol))
        state.bid = float(item.get("bp") or state.bid or 0)
        state.ask = float(item.get("ap") or state.ask or 0)
        state.timestamp = timestamp or state.timestamp

    def _ingest_trade(self, item: dict) -> None:
        symbol = str(item.get("S") or "")
        timestamp = self._timestamp(item.get("t"))
        price = float(item.get("p") or 0)
        size = int(item.get("s") or 0)
        if not symbol or timestamp is None or price <= 0:
            return
        state = self.latest.setdefault(symbol, LiveQuoteState(symbol=symbol))
        state.last = price
        state.timestamp = timestamp
        trades = self.recent_trades[symbol]
        trades.append(TradeTick(timestamp=timestamp, price=price, size=max(0, size)))
        cutoff = timestamp - timedelta(seconds=self.settings.nancy_spike_trade_window_seconds)
        while trades and trades[0].timestamp < cutoff:
            trades.popleft()
        self._detect_trade_spike(symbol, timestamp)

    def _ingest_bar(self, item: dict) -> None:
        symbol = str(item.get("S") or "")
        timestamp = self._timestamp(item.get("t"))
        if not symbol or timestamp is None:
            return
        try:
            bar = Bar(
                symbol=symbol,
                timestamp=timestamp,
                open=float(item["o"]),
                high=float(item["h"]),
                low=float(item["l"]),
                close=float(item["c"]),
                volume=int(item["v"]),
            )
        except (KeyError, TypeError, ValueError):
            return
        bars = self.minute_bars[symbol]
        if bars and bars[-1].timestamp == bar.timestamp:
            bars[-1] = bar
        elif not bars or bar.timestamp > bars[-1].timestamp:
            bars.append(bar)
        state = self.latest.setdefault(symbol, LiveQuoteState(symbol=symbol))
        state.last = bar.close
        if state.timestamp is None or bar.timestamp > state.timestamp:
            state.timestamp = bar.timestamp
        self._detect_bar_spike(symbol, bar)

    def _detect_trade_spike(self, symbol: str, timestamp: datetime) -> None:
        trades = self.recent_trades[symbol]
        if len(trades) < 2:
            return
        first = trades[0]
        last = trades[-1]
        if first.price <= 0:
            return
        price_move = last.price / first.price - 1.0
        window_volume = sum(tick.size for tick in trades)
        recent_bars = list(self.minute_bars.get(symbol, ()))[:-1][-20:]
        average_minute_volume = (
            sum(bar.volume for bar in recent_bars) / len(recent_bars)
            if recent_bars
            else 0.0
        )
        expected_window_volume = (
            average_minute_volume
            * self.settings.nancy_spike_trade_window_seconds
            / 60.0
            if average_minute_volume > 0
            else 0.0
        )
        relative_volume = (
            window_volume / expected_window_volume
            if expected_window_volume > 0
            else 0.0
        )
        price_trigger = abs(price_move) >= self.settings.nancy_spike_price_move_pct
        volume_trigger = relative_volume >= self.settings.nancy_spike_relative_volume
        if not (price_trigger or volume_trigger):
            return
        self._record_spike(
            SpikeEvent(
                symbol=symbol,
                timestamp=timestamp,
                price=last.price,
                price_move_pct=price_move,
                relative_volume=relative_volume,
                trigger=(
                    "trade_price+volume"
                    if price_trigger and volume_trigger
                    else "trade_price"
                    if price_trigger
                    else "trade_volume"
                ),
            )
        )

    def _detect_bar_spike(self, symbol: str, bar: Bar) -> None:
        bars = self.minute_bars[symbol]
        if len(bars) < 4:
            return
        previous = list(bars)[:-1][-20:]
        previous_close = previous[-1].close if previous else bar.open
        if previous_close <= 0:
            return
        price_move = bar.close / previous_close - 1.0
        average_volume = sum(item.volume for item in previous) / max(1, len(previous))
        relative_volume = bar.volume / average_volume if average_volume > 0 else 0.0
        price_trigger = abs(price_move) >= self.settings.nancy_spike_price_move_pct
        volume_trigger = relative_volume >= self.settings.nancy_spike_relative_volume
        if not (price_trigger or volume_trigger):
            return
        self._record_spike(
            SpikeEvent(
                symbol=symbol,
                timestamp=bar.timestamp,
                price=bar.close,
                price_move_pct=price_move,
                relative_volume=relative_volume,
                trigger=(
                    "bar_price+volume"
                    if price_trigger and volume_trigger
                    else "bar_price"
                    if price_trigger
                    else "bar_volume"
                ),
            )
        )

    def _record_spike(self, event: SpikeEvent) -> None:
        bucket_ms = max(1, self.settings.nancy_simultaneous_event_window_ms)
        epoch_ms = int(event.timestamp.timestamp() * 1000)
        bucket = epoch_ms // bucket_ms
        existing = self._pending_spikes[bucket].get(event.symbol)
        if existing is None or abs(event.price_move_pct) >= abs(existing.price_move_pct):
            self._pending_spikes[bucket][event.symbol] = event
        self._spike_signal.set()

    @staticmethod
    def _timestamp(value: object) -> datetime | None:
        if not value:
            return None
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
