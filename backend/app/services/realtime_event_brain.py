import asyncio
import itertools
import json
import time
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
    """Fast Reaction V5 event path.

    Market events update caches immediately, event symbols are analyzed independently in parallel,
    and only the final portfolio risk/approval/order-commit section is serialized with the normal
    broad-scan paper cycle. This keeps one central risk authority without turning analysis into a
    single-threaded bottleneck.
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
        self.queue: asyncio.PriorityQueue[tuple[int, int, dict[str, Any]]] = asyncio.PriorityQueue(
            maxsize=max(32, settings.nancy_realtime_event_queue_size)
        )
        self._stream_task: asyncio.Task[None] | None = None
        self._event_tasks: list[asyncio.Task[None]] = []
        self._running = False
        self._symbols: list[str] = []
        self._price_windows: dict[str, deque[tuple[datetime, float]]] = defaultdict(deque)
        self._last_trigger: dict[str, datetime] = {}
        self._tick_lock = asyncio.Lock()
        self._original_tick = paper_session.tick
        self._tick_wrapper_installed = False
        self._event_sequence = itertools.count()
        self._analysis_workers = max(2, min(settings.nancy_parallel_scan_workers, 8))
        self._debounce_seconds = min(
            0.5, max(0.25, float(settings.nancy_realtime_event_debounce_seconds))
        )
        self._fast_state: dict[str, dict[str, float]] = defaultdict(dict)
        self._latencies: deque[dict[str, Any]] = deque(maxlen=500)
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
        # V5 fallback cadence: events are primary, broad scan remains a roughly 1s safety net.
        self.paper_session.status.loop_interval_seconds = min(
            float(self.paper_session.status.loop_interval_seconds), 1.0
        )
        self._running = True
        self._stream_task = asyncio.create_task(self._stream_loop(), name="nancy-realtime-stream")
        self._event_tasks = [
            asyncio.create_task(self._event_loop(), name=f"nancy-realtime-events:{index}")
            for index in range(self._analysis_workers)
        ]
        logger.info(
            "nancy_realtime_brain_started",
            symbols=len(self._symbols),
            feed=self.settings.nancy_realtime_market_data_feed,
            debounce_seconds=self._debounce_seconds,
            fallback_scan_seconds=self.paper_session.status.loop_interval_seconds,
            analysis_workers=self._analysis_workers,
        )
        return True

    async def stop(self) -> None:
        self._running = False
        tasks = [task for task in [self._stream_task, *self._event_tasks] if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._stream_task = None
        self._event_tasks = []
        if self._tick_wrapper_installed:
            self.paper_session.tick = self._original_tick  # type: ignore[method-assign]
            self._tick_wrapper_installed = False

    def status(self) -> dict[str, Any]:
        recent = list(self._latencies)
        total_ms = [float(item["event_to_order_ms"]) for item in recent if item.get("event_to_order_ms") is not None]
        return {
            "enabled": self.settings.nancy_realtime_event_brain_enabled,
            "active": self.active,
            "feed": self.settings.nancy_realtime_market_data_feed,
            "symbols": list(self._symbols),
            "events_received": self.events_received,
            "triggers_emitted": self.triggers_emitted,
            "reconnects": self.reconnects,
            "last_event_at": self.last_event_at.isoformat() if self.last_event_at else None,
            "event_debounce_seconds": self._debounce_seconds,
            "fallback_scan_seconds": self.paper_session.status.loop_interval_seconds,
            "analysis_workers": self._analysis_workers,
            "fast_indicators": {symbol: dict(values) for symbol, values in self._fast_state.items()},
            "latency_samples": len(recent),
            "latency_event_to_order_avg_ms": round(sum(total_ms) / len(total_ms), 3) if total_ms else None,
            "latency_recent": recent[-20:],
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
                    for bar in bars[-20:]:
                        self._update_fast_bar(bar)
                except Exception as exc:  # noqa: BLE001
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
            except Exception as exc:  # noqa: BLE001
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
            self._update_fast_price(symbol, quote.last, timestamp)
            if self._price_spike(symbol, quote.last, timestamp):
                self._emit_trigger(symbol, "price_spike", timestamp)
            return

        if message_type == "t":
            price = float(message.get("p") or 0)
            size = int(message.get("s") or 0)
            self.market_data.update_realtime_trade(symbol, price, size, timestamp)
            self._update_fast_trade(symbol, price, size, timestamp)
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
            self._update_fast_bar(bar, volume_baseline=baseline)
            volume_surge = baseline > 0 and bar.volume >= (
                baseline * self.settings.nancy_realtime_bar_volume_multiplier
            )
            if volume_surge or self._price_spike(symbol, bar.close, timestamp):
                self._emit_trigger(symbol, "bar_momentum", timestamp)

    def _update_fast_price(self, symbol: str, price: float, timestamp: datetime) -> None:
        state = self._fast_state[symbol]
        previous = state.get("last_price", price)
        state["last_price"] = price
        state["momentum_pct"] = (price / previous - 1.0) if previous > 0 else 0.0
        state["updated_epoch"] = timestamp.timestamp()

    def _update_fast_trade(self, symbol: str, price: float, size: int, timestamp: datetime) -> None:
        if price <= 0 or size <= 0:
            return
        self._update_fast_price(symbol, price, timestamp)
        state = self._fast_state[symbol]
        pv = state.get("vwap_pv", 0.0) + price * size
        volume = state.get("vwap_volume", 0.0) + size
        state["vwap_pv"] = pv
        state["vwap_volume"] = volume
        state["vwap"] = pv / volume if volume > 0 else price

    def _update_fast_bar(self, bar: Bar, volume_baseline: float | None = None) -> None:
        state = self._fast_state[bar.symbol]
        previous_close = state.get("bar_close", bar.close)
        true_range = max(
            bar.high - bar.low,
            abs(bar.high - previous_close),
            abs(bar.low - previous_close),
        )
        previous_atr = state.get("atr", true_range)
        state["atr"] = ((previous_atr * 13.0) + true_range) / 14.0
        state["bar_close"] = bar.close
        baseline = volume_baseline if volume_baseline is not None else state.get("bar_volume_ema", float(bar.volume))
        state["volume_acceleration"] = (bar.volume / baseline) if baseline and baseline > 0 else 1.0
        state["bar_volume_ema"] = (baseline * 0.8) + (bar.volume * 0.2) if baseline else float(bar.volume)
        self._update_fast_price(bar.symbol, bar.close, bar.timestamp)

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

    @staticmethod
    def _event_priority(reason: str) -> int:
        if reason.startswith("public_news_catalyst") or reason.startswith("public_sec_filing"):
            return 0
        if reason in {"price_spike", "trade_spike"}:
            return 1
        if reason == "bar_momentum":
            return 2
        return 5

    def _emit_trigger(self, symbol: str, reason: str, timestamp: datetime) -> None:
        last = self._last_trigger.get(symbol)
        if last and (timestamp - last).total_seconds() < self._debounce_seconds:
            return
        self._last_trigger[symbol] = timestamp
        event = {
            "symbol": symbol,
            "reason": reason,
            "timestamp": timestamp.isoformat(),
            "received_monotonic": time.perf_counter(),
        }
        item = (self._event_priority(reason), next(self._event_sequence), event)
        try:
            self.queue.put_nowait(item)
            self.triggers_emitted += 1
        except asyncio.QueueFull:
            logger.warning("nancy_realtime_event_queue_full", symbol=symbol, reason=reason)

    async def _event_loop(self) -> None:
        while self._running:
            _priority, _sequence, event = await self.queue.get()
            try:
                await self._process_event(event)
            finally:
                self.queue.task_done()

    async def _process_event(self, event: dict[str, Any]) -> None:
        status = await self.paper_session.get_status()
        if status.state != PaperSessionState.RUNNING or not status.market_session.orders_allowed:
            return

        symbol = str(event.get("symbol") or "")
        if not symbol:
            return
        received = float(event.get("received_monotonic") or time.perf_counter())
        account = await self.paper_session.broker.get_account()
        positions = await self.paper_session.broker.get_positions()
        risk_meter = self.paper_session.risk.snapshot(
            account,
            positions,
            self.paper_session.status.trades_today,
        ).score

        logger.info("nancy_realtime_trigger", **{k: v for k, v in event.items() if k != "received_monotonic"})
        opportunities = await self.paper_session.scanner.scan_symbol(symbol, risk_meter)
        analysis_complete = time.perf_counter()
        if not opportunities:
            self._record_latency(event, received, analysis_complete, None, None, "no_qualified_opportunity")
            return
        opportunity = max(opportunities, key=lambda item: item.score)

        # Analysis is parallel. Everything below this lock is the single portfolio authority.
        async with self._tick_lock:
            status = await self.paper_session.get_status()
            if status.state != PaperSessionState.RUNNING or not status.market_session.orders_allowed:
                return
            if symbol in self.paper_session.positions:
                self._record_latency(event, received, analysis_complete, time.perf_counter(), None, "already_open")
                return
            if self.paper_session.status.trades_today >= self.settings.nancy_max_trades_per_day:
                self._record_latency(event, received, analysis_complete, time.perf_counter(), None, "daily_trade_cap")
                return

            account = await self.paper_session.broker.get_account()
            positions = await self.paper_session.broker.get_positions()
            stop_distance_pct = 0.035 if opportunity.high_conviction_candidate else 0.04
            self.paper_session.risk.approve_trade(
                account,
                positions,
                opportunity,
                stop_distance_pct,
                self.paper_session.status.trades_today,
                [],
            )
            risk_decision = time.perf_counter()
            result = await self.paper_session._consider_entry(opportunity)  # noqa: SLF001
            order_complete = time.perf_counter()

        self._record_latency(
            event,
            received,
            analysis_complete,
            risk_decision,
            order_complete,
            str(result.get("action") or "unknown"),
        )

    def _record_latency(
        self,
        event: dict[str, Any],
        received: float,
        analysis_complete: float,
        risk_decision: float | None,
        order_complete: float | None,
        outcome: str,
    ) -> None:
        sample = {
            "symbol": event.get("symbol"),
            "reason": event.get("reason"),
            "outcome": outcome,
            "event_to_analysis_ms": round((analysis_complete - received) * 1000.0, 3),
            "event_to_risk_ms": round((risk_decision - received) * 1000.0, 3) if risk_decision else None,
            "event_to_order_ms": round((order_complete - received) * 1000.0, 3) if order_complete else None,
            "analysis_to_risk_ms": round((risk_decision - analysis_complete) * 1000.0, 3) if risk_decision else None,
            "risk_to_order_ms": round((order_complete - risk_decision) * 1000.0, 3) if order_complete and risk_decision else None,
        }
        self._latencies.append(sample)
        logger.info("nancy_fast_reaction_latency", **sample)

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime:
        if not value:
            return datetime.now(tz=UTC)
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
