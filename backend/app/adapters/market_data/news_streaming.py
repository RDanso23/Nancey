import asyncio
import json
from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import websockets

from app.config import Settings


class AlpacaLiveNewsHub:
    """Single real-time news connection shared by Nancy's symbol workers."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._watched_symbols: set[str] = set()
        self._items: dict[str, deque[dict]] = defaultdict(lambda: deque(maxlen=200))
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self.connected = False
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(
            self.settings.nancy_live_news_stream_enabled
            and self.settings.alpaca_paper_api_key
            and self.settings.alpaca_paper_secret_key
        )

    async def start(self, symbols: Iterable[str]) -> None:
        self._watched_symbols.update(str(symbol).upper() for symbol in symbols if symbol)
        if not self.enabled:
            return
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="nancy-alpaca-news-stream")

    async def stop(self) -> None:
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.connected = False

    def items_for(
        self, symbol: str, *, as_of: datetime, lookback_minutes: int
    ) -> list[dict]:
        start = as_of - timedelta(minutes=max(1, lookback_minutes))
        return [
            item
            for item in self._items.get(symbol.upper(), ())
            if start <= self._timestamp(item) <= as_of
        ]

    def ingest_messages(self, messages: list[dict]) -> None:
        for item in messages:
            if item.get("T") == "n":
                symbols = {str(value).upper() for value in item.get("symbols", [])}
                for symbol in symbols & self._watched_symbols:
                    self._items[symbol].append(dict(item))
            elif item.get("T") == "error":
                self.last_error = str(item.get("msg") or item)

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._run_connection()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - REST evidence remains the fallback
                self.connected = False
                self.last_error = f"{exc.__class__.__name__}: {exc}"
                if self._stop.is_set():
                    return
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)

    async def _run_connection(self) -> None:
        key = self.settings.alpaca_paper_api_key
        secret = self.settings.alpaca_paper_secret_key
        if not key or not secret:
            return
        url = "wss://stream.data.alpaca.markets/v1beta1/news"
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
                raise RuntimeError(f"Alpaca news authentication failed: {auth}")
            await socket.send(json.dumps({"action": "subscribe", "news": ["*"]}))
            self.connected = True
            async for raw in socket:
                if self._stop.is_set():
                    break
                payload = json.loads(raw)
                if isinstance(payload, list):
                    self.ingest_messages(payload)

    @staticmethod
    def _timestamp(item: dict) -> datetime:
        value = item.get("updated_at") or item.get("created_at") or item.get("timestamp")
        parsed = datetime.fromisoformat(str(value))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
