from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog
import websockets

from app.domain.enums import PaperSessionState
from app.services.alpha_brain import AlphaIntelligenceBrain
from app.services.realtime_event_brain import RealtimeEventBrain

logger = structlog.get_logger()


class AlphaRealtimeEventBrain(RealtimeEventBrain):
    """Add public catalyst streams and symbol-first decisions to the stock event brain."""

    NEWS_URL = "wss://stream.data.alpaca.markets/v1beta1/news"
    TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
    SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"

    def __init__(self, *args, alpha: AlphaIntelligenceBrain, **kwargs) -> None:
        self.alpha = alpha
        super().__init__(*args, **kwargs)
        self._news_task: asyncio.Task[None] | None = None
        self._sec_task: asyncio.Task[None] | None = None
        self.news_events_received = 0
        self.news_reconnects = 0
        self.sec_filings_received = 0
        self.sec_errors = 0
        self._sec_last_accession: dict[str, str] = {}
        self._sec_ciks: dict[str, str] = {}

    async def start(self) -> bool:
        started = await super().start()
        if not started:
            return False
        if bool(getattr(self.settings, "nancy_alpha_news_enabled", True)):
            self._news_task = asyncio.create_task(self._news_loop(), name="nancy-alpha-news")
        if bool(getattr(self.settings, "nancy_alpha_sec_enabled", True)) and self._sec_user_agent:
            self._sec_task = asyncio.create_task(self._sec_loop(), name="nancy-alpha-sec")
        elif bool(getattr(self.settings, "nancy_alpha_sec_enabled", True)):
            logger.info("nancy_alpha_sec_inactive", reason="declared_user_agent_missing")
        return True

    async def stop(self) -> None:
        extra = [task for task in (self._news_task, self._sec_task) if task is not None]
        for task in extra:
            task.cancel()
        if extra:
            await asyncio.gather(*extra, return_exceptions=True)
        self._news_task = None
        self._sec_task = None
        await super().stop()

    @property
    def _sec_user_agent(self) -> str:
        return str(getattr(self.settings, "nancy_sec_user_agent", "")).strip()

    def status(self) -> dict[str, Any]:
        payload = super().status()
        payload.update(
            {
                "alpha_event_path": True,
                "news_enabled": bool(getattr(self.settings, "nancy_alpha_news_enabled", True)),
                "news_active": bool(self._news_task and not self._news_task.done()),
                "news_events_received": self.news_events_received,
                "news_reconnects": self.news_reconnects,
                "sec_enabled": bool(getattr(self.settings, "nancy_alpha_sec_enabled", True)),
                "sec_configured": bool(self._sec_user_agent),
                "sec_active": bool(self._sec_task and not self._sec_task.done()),
                "sec_filings_received": self.sec_filings_received,
                "sec_errors": self.sec_errors,
            }
        )
        return payload

    async def _event_loop(self) -> None:
        while self._running:
            event = await self.queue.get()
            try:
                status = await self.paper_session.get_status()
                if (
                    status.state != PaperSessionState.RUNNING
                    or not status.market_session.orders_allowed
                ):
                    continue
                logger.info("nancy_alpha_realtime_trigger", **event)
                async with self._tick_lock:
                    event_tick = getattr(self.paper_session, "event_tick", None)
                    if callable(event_tick):
                        await event_tick(str(event.get("symbol") or ""))
                    else:
                        await self._original_tick()
            finally:
                self.queue.task_done()

    async def _news_loop(self) -> None:
        backoff = 1.0
        max_backoff = float(
            getattr(self.settings, "nancy_realtime_reconnect_max_seconds", 30.0)
        )
        while self._running:
            try:
                async with websockets.connect(
                    self.NEWS_URL,
                    ping_interval=20,
                    ping_timeout=20,
                    max_queue=1024,
                    close_timeout=5,
                ) as socket:
                    await self._authenticate(socket)
                    await socket.send(json.dumps({"action": "subscribe", "news": ["*"]}))
                    backoff = 1.0
                    async for raw in socket:
                        messages = json.loads(raw)
                        if not isinstance(messages, list):
                            messages = [messages]
                        for message in messages:
                            if isinstance(message, dict) and message.get("T") == "n":
                                self._handle_news(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not self._running:
                    return
                self.news_reconnects += 1
                logger.warning(
                    "nancy_alpha_news_reconnect",
                    error=exc.__class__.__name__,
                    backoff_seconds=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

    def _handle_news(self, message: dict[str, Any]) -> None:
        watch = set(self._symbols)
        symbols = [
            str(item).upper()
            for item in message.get("symbols", [])
            if str(item).upper() in watch
        ]
        if not symbols:
            return
        timestamp = self._parse_timestamp(
            message.get("created_at") or message.get("updated_at")
        )
        events = self.alpha.ingest_news(
            event_id=str(
                message.get("id") or f"news:{timestamp.isoformat()}:{','.join(symbols)}"
            ),
            symbols=symbols,
            headline=str(message.get("headline") or ""),
            summary=str(message.get("summary") or ""),
            source=str(message.get("source") or "alpaca_news"),
            timestamp=timestamp,
            url=str(message.get("url") or "") or None,
        )
        self.news_events_received += 1
        threshold = int(
            getattr(self.settings, "nancy_alpha_min_directional_catalyst_score", 55)
        )
        for event in events:
            if abs(event.sentiment) > 0 and event.score >= threshold:
                self._emit_trigger(event.symbol, "public_news_catalyst", event.timestamp)

    async def _sec_loop(self) -> None:
        headers = {
            "User-Agent": self._sec_user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=True,
        ) as client:
            await self._load_sec_ciks(client)
            poll_seconds = max(
                60.0,
                float(getattr(self.settings, "nancy_alpha_sec_poll_seconds", 120.0)),
            )
            while self._running:
                for symbol in self._symbols:
                    cik = self._sec_ciks.get(symbol)
                    if not cik:
                        continue
                    try:
                        await self._poll_sec_symbol(client, symbol, cik)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.sec_errors += 1
                        logger.warning(
                            "nancy_alpha_sec_symbol_error",
                            symbol=symbol,
                            error=exc.__class__.__name__,
                        )
                    await asyncio.sleep(0.15)
                await asyncio.sleep(poll_seconds)

    async def _load_sec_ciks(self, client: httpx.AsyncClient) -> None:
        response = await client.get(self.TICKER_MAP_URL)
        response.raise_for_status()
        raw = response.json()
        mapping: dict[str, str] = {}
        for row in raw.values() if isinstance(raw, dict) else []:
            if isinstance(row, dict) and row.get("ticker") and row.get("cik_str") is not None:
                mapping[str(row["ticker"]).upper()] = str(row["cik_str"]).zfill(10)
        self._sec_ciks = {
            symbol: mapping[symbol] for symbol in self._symbols if symbol in mapping
        }

    async def _poll_sec_symbol(
        self,
        client: httpx.AsyncClient,
        symbol: str,
        cik: str,
    ) -> None:
        response = await client.get(self.SUBMISSIONS_URL.format(cik=cik))
        response.raise_for_status()
        recent = ((response.json().get("filings") or {}).get("recent") or {})
        accessions = recent.get("accessionNumber") or []
        forms = recent.get("form") or []
        accepted = recent.get("acceptanceDateTime") or []
        docs = recent.get("primaryDocument") or []
        if not accessions:
            return
        latest = str(accessions[0])
        previous = self._sec_last_accession.get(symbol)
        if previous is None:
            self._sec_last_accession[symbol] = latest
            return
        if latest == previous:
            return
        new_indices = []
        for index, accession in enumerate(accessions):
            if str(accession) == previous:
                break
            new_indices.append(index)
        self._sec_last_accession[symbol] = latest
        material = {
            "8-K",
            "10-Q",
            "10-K",
            "6-K",
            "20-F",
            "S-1",
            "S-3",
            "S-3ASR",
            "424B5",
        }
        for index in reversed(new_indices):
            accession = str(accessions[index])
            form = str(forms[index]) if index < len(forms) else ""
            timestamp = self._parse_sec_timestamp(
                accepted[index] if index < len(accepted) else None
            )
            primary_doc = str(docs[index]) if index < len(docs) else ""
            event = self.alpha.ingest_sec_filing(
                event_id=f"sec:{accession}",
                symbol=symbol,
                form=form,
                timestamp=timestamp,
                primary_document=primary_doc,
            )
            if event is None:
                continue
            self.sec_filings_received += 1
            if form.upper() in material or event.score >= 55:
                self._emit_trigger(symbol, f"public_sec_filing:{form}", timestamp)

    @staticmethod
    def _parse_sec_timestamp(value: Any) -> datetime:
        if not value:
            return datetime.now(tz=UTC)
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
            except ValueError:
                return datetime.now(tz=UTC)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
