import asyncio
import time

import httpx


class AlpacaRequestGate:
    """Coordinate REST calls across Nancy's market-data adapters.

    Alpaca exposes rate-limit response headers. This gate honors explicit 429 delays and also
    pauses the next request when the remaining request count is nearly exhausted. Retries are
    bounded; the caller still receives the final error and can fail closed.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0

    async def get(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: dict | None = None,
        headers: dict[str, str] | None = None,
        attempts: int = 5,
        max_delay_seconds: float = 30.0,
    ) -> httpx.Response:
        attempts = max(1, attempts)
        response: httpx.Response | None = None
        for attempt in range(attempts):
            async with self._lock:
                gate_delay = max(0.0, self._blocked_until - time.monotonic())
                if gate_delay > 0:
                    await asyncio.sleep(gate_delay)
                response = await client.get(url, params=params, headers=headers)
                if response.status_code == 429:
                    delay = self._retry_delay(
                        response,
                        fallback=min(max_delay_seconds, 1.0 * (2**attempt)),
                        max_delay_seconds=max_delay_seconds,
                    )
                    self._blocked_until = max(
                        self._blocked_until, time.monotonic() + delay
                    )
                else:
                    self._respect_remaining_budget(response, max_delay_seconds)
                    if response.status_code not in {500, 502, 503, 504}:
                        return response
                    delay = min(max_delay_seconds, 1.0 * (2**attempt))
            if attempt < attempts - 1:
                await asyncio.sleep(delay)
        assert response is not None
        return response

    def _respect_remaining_budget(
        self, response: httpx.Response, max_delay_seconds: float
    ) -> None:
        remaining_raw = response.headers.get("X-RateLimit-Remaining")
        reset_raw = response.headers.get("X-RateLimit-Reset")
        if remaining_raw is None or reset_raw is None:
            return
        try:
            remaining = int(float(remaining_raw))
            reset_epoch = float(reset_raw)
        except ValueError:
            return
        if remaining > 1:
            return
        delay = max(0.0, reset_epoch - time.time())
        if delay > 0:
            self._blocked_until = max(
                self._blocked_until,
                time.monotonic() + min(max_delay_seconds, delay),
            )

    @staticmethod
    def _retry_delay(
        response: httpx.Response,
        *,
        fallback: float,
        max_delay_seconds: float,
    ) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                return min(max_delay_seconds, max(0.0, float(retry_after)))
            except ValueError:
                pass
        reset = response.headers.get("X-RateLimit-Reset")
        if reset is not None:
            try:
                return min(
                    max_delay_seconds,
                    max(0.0, float(reset) - time.time()),
                )
            except ValueError:
                pass
        return min(max_delay_seconds, max(0.0, fallback))


alpaca_request_gate = AlpacaRequestGate()
