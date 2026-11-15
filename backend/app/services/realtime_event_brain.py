import asyncio
import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
import websockets

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.enums import PaperSessionState
from app.domain.schemas import Bar, Quote
from app.services.paper_session import AutonomousPaperTrader

logger = structlog.get_logger()


class RealtimeEventBrain:
    """Push Alpaca WebSocket events into Nancy's existing scanner/risk/trader stack.

    The stream updates market-data caches immediately. Only meaningful moves wake the trading
    cycle, which prevents every quote tick from becoming a trade decision. Scheduled and event
    driven ticks share one lock so portfolio approval cannot race with itself.
    """

    def __init__(
        self,
        settings: Settings,
        market_data: AlpacaBasicProvider,
        paper_session: AutonomousPaperTrader,
    ) -> None:
        self.settings = settings
        self.market_data = market_data
        self.paper_session = paper_session
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=max(32, settings.nancy_realtime_event_queue_size)
        )
        self._stream_task: asyncio.Task[None] | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._running = False
        self._symbols: list[str] = []
        self._price_windows: dict[str, deque[tuple[datetime, float]]] = defaultdict(deque)
        self._last_trigger: dict[str, datetime] = {}
        self._tick_lock = asyncio.Lock()
        self._original_tick = paper_session.tick
        self._tick_wrapper_installed = False
        self.events_received = 0
        self.triggers_emitted = 0
        self.reconnects = 0
        self.last_event_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self._running and self._stream_task is not None and not self._stream_task.done()

    async def start(self) -> bool:
        if self._running:
            return True
        if not self.settings.nancy_realtime_event_brain_enabled:
            return False
        if not self.settings.is_paper_configured:
            logger.info("nancy_realtime_brain_inactive", reason="alpaca_paper_credentials_missing")
            return False

        symbols = await self.market_data.list_tradable_symbols()
        self._symbols = symbols[: max(1, min(self.settings.nancy_realtime_symbol_limit, 30))]
        if not self._symbols:
            return False

        await self._prime_bar_cache()
        self._install_serialized_tick()
        self._running = True
        self._stream_task = asyncio.create_task(self._stream_loop(), name="nancy-realtime-stream")
        self._event_task = asyncio.create_task(self._event_loop(), name="nancy-realtime-events")
        logger.info(
            "nancy_realtime_brain_started",
            symbols=len(self._symbols),
            feed=self.settings.nancy_realtime_market_data_feed,
        )
        return True

    async def stop(self) -> None:
        self._running = False
        stream_task, self._stream_task = self._stream_task, None
        if stream_task is not None:
            stream_task.cancel()
            await asyncio.gather(stream_task, return_exceptions=True)
        # A decision can be between its in-memory broker fill and journal write.
        # Let that mutation finish before cancelling the evaluator or unwrapping ticks.
        # Scheduled paper ticks share this gate and must not be cancelled here.
        async with self._tick_lock:
            event_task, self._event_task = self._event_task, None
            if event_task is not None:
                event_task.cancel()
                await asyncio.gather(event_task, return_exceptions=True)
            if self._tick_wrapper_installed:
                self.paper_session.tick = self._original_tick  # type: ignore[method-assign]
                self._tick_wrapper_installed = False

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.nancy_realtime_event_brain_enabled,
            "active": self.active,
            "feed": self.settings.nancy_realtime_market_data_feed,
            "symbols": list(self._symbols),
            "events_received": self.events_received,
            "triggers_emitted": self.triggers_emitted,
            "reconnects": self.reconnects,
            "last_event_at": self.last_event_at.isoformat() if self.last_event_at else None,
        }

    def _install_serialized_tick(self) -> None:
        if self._tick_wrapper_installed:
            return

        async def serialized_tick() -> dict[str, object]:
            async with self._tick_lock:
                return await self._original_tick()

        self.paper_session.tick = serialized_tick  # type: ignore[method-assign]
        self._tick_wrapper_installed = True

    async def _prime_bar_cache(self) -> None:
        semaphore = asyncio.Semaphore(max(1, self.settings.nancy_parallel_scan_workers))

        async def prime(symbol: str) -> None:
            async with semaphore:
                try:
                    bars = await self.market_data.get_bars(symbol, limit=60)
                    self.market_data.seed_realtime_bars(symbol, bars)
                except Exception as exc:  # noqa: BLE001 - stream can still operate without one symbol
                    logger.warning(
                        "nancy_realtime_prime_failed",
                        symbol=symbol,
                        error=exc.__class__.__name__,
                    )

        async with asyncio.TaskGroup() as task_group:
            for symbol in self._symbols:
                task_group.create_task(prime(symbol))

    async def _stream_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                async with websockets.connect(
                    self.market_data.realtime_stream_url,
                    ping_interval=20,
                    ping_timeout=20,
                    max_queue=2048,
                    close_timeout=5,
                ) as socket:
                    await self._authenticate(socket)
                    await socket.send(
                        json.dumps(
                            {
                                "action": "subscribe",
                                "trades": self._symbols,
                                "quotes": self._symbols,
                                "bars": self._symbols,
                            }
                        )
                    )
                    backoff = 1.0
                    async for raw in socket:
                        messages = json.loads(raw)
                        if not isinstance(messages, list):
                            messages = [messages]
                        for message in messages:
                            if isinstance(message, dict):
                                await self._handle_message(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect with bounded backoff
                if not self._running:
                    return
                self.reconnects += 1
                logger.warning(
                    "nancy_realtime_stream_reconnect",
                    error=exc.__class__.__name__,
                    backoff_seconds=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, self.settings.nancy_realtime_reconnect_max_seconds)

    async def _authenticate(self, socket: Any) -> None:
        connected = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
        if not self._has_success(connected, "connected"):
            raise RuntimeError("Alpaca WebSocket did not acknowledge connection")
        await socket.send(
            json.dumps(
                {
                    "action": "auth",
                    "key": self.settings.alpaca_paper_api_key.get_secret_value(),
                    "secret": self.settings.alpaca_paper_secret_key.get_secret_value(),
                }
            )
        )
        authenticated = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
        if not self._has_success(authenticated, "authenticated"):
            raise RuntimeError("Alpaca WebSocket authentication failed")

    @staticmethod
    def _has_success(payload: Any, expected: str) -> bool:
        messages = payload if isinstance(payload, list) else [payload]
        return any(
            isinstance(message, dict)
            and message.get("T") == "success"
            and message.get("msg") == expected
            for message in messages
        )

    async def _handle_message(self, message: dict[str, Any]) -> None:
        message_type = str(message.get("T") or "")
        symbol = str(message.get("S") or "")
        if not symbol:
            return
        timestamp = self._parse_timestamp(message.get("t"))
        self.events_received += 1
        self.last_event_at = timestamp

        if message_type == "q":
            bid = float(message.get("bp") or 0)
            ask = float(message.get("ap") or 0)
            if bid <= 0 or ask <= 0:
                return
            previous = self.market_data.realtime_quote_snapshot(symbol)
            quote = Quote(
                symbol=symbol,
                bid=bid,
                ask=ask,
                last=round((bid + ask) / 2, 4),
                volume=previous.volume if previous else 250_000,
                avg_volume=previous.avg_volume if previous else 500_000,
                timestamp=timestamp,
            )
            self.market_data.update_realtime_quote(quote)
            if self._price_spike(symbol, quote.last, timestamp):
                self._emit_trigger(symbol, "price_spike", timestamp)
            return

        if message_type == "t":
            price = float(message.get("p") or 0)
            size = int(message.get("s") or 0)
            self.market_data.update_realtime_trade(symbol, price, size, timestamp)
            if price > 0 and self._price_spike(symbol, price, timestamp):
                self._emit_trigger(symbol, "trade_spike", timestamp)
            return

        if message_type == "b":
            bar = Bar(
                symbol=symbol,
                timestamp=timestamp,
                open=float(message.get("o") or 0),
                high=float(message.get("h") or 0),
                low=float(message.get("l") or 0),
                close=float(message.get("c") or 0),
                volume=int(message.get("v") or 0),
            )
            previous_bars = self.market_data.realtime_bars_snapshot(symbol)
            baseline = (
                sum(item.volume for item in previous_bars[-20:]) / len(previous_bars[-20:])
                if previous_bars[-20:]
                else 0
            )
            self.market_data.append_realtime_bar(bar)
            volume_surge = baseline > 0 and bar.volume >= (
                baseline * self.settings.nancy_realtime_bar_volume_multiplier
            )
            if volume_surge or self._price_spike(symbol, bar.close, timestamp):
                self._emit_trigger(symbol, "bar_momentum", timestamp)

    def _price_spike(self, symbol: str, price: float, timestamp: datetime) -> bool:
        if price <= 0:
            return False
        window = self._price_windows[symbol]
        cutoff = timestamp - timedelta(seconds=self.settings.nancy_realtime_spike_window_seconds)
        while window and window[0][0] < cutoff:
            window.popleft()
        window.append((timestamp, price))
        if len(window) < 2:
            return False
        reference = window[0][1]
        return reference > 0 and abs(price / reference - 1) >= self.settings.nancy_realtime_spike_move_pct

    def _emit_trigger(self, symbol: str, reason: str, timestamp: datetime) -> None:
        last = self._last_trigger.get(symbol)
        if last and (
            timestamp - last
        ).total_seconds() < self.settings.nancy_realtime_event_debounce_seconds:
            return
        self._last_trigger[symbol] = timestamp
        event = {"symbol": symbol, "reason": reason, "timestamp": timestamp.isoformat()}
        try:
            self.queue.put_nowait(event)
            self.triggers_emitted += 1
        except asyncio.QueueFull:
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except asyncio.QueueEmpty:
                pass
            try:
                self.queue.put_nowait(event)
                self.triggers_emitted += 1
            except asyncio.QueueFull:
                pass

    async def _event_loop(self) -> None:
        while self._running:
            event = await self.queue.get()
            try:
                async with self._tick_lock:
                    if not self._running:
                        continue
                    status = await self.paper_session.get_status()
                    if status.state == PaperSessionState.RUNNING and status.market_session.orders_allowed:
                        logger.info("nancy_realtime_trigger", **event)
                        await self._original_tick()
            finally:
                self.queue.task_done()

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime:
        if not value:
            return datetime.now(tz=UTC)
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
