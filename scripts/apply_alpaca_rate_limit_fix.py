from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


REPLAY = "backend/app/adapters/market_data/replay.py"

replace_once(
    REPLAY,
    '''            if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:\n                raise RuntimeError(\n                    "Real historical replay requires ALPACA_PAPER_API_KEY and ALPACA_PAPER_SECRET_KEY; demo fallback is disabled."\n                )\n''',
    '''            if not self.settings.is_paper_configured:\n                raise RuntimeError(\n                    "Real historical replay requires nonblank ALPACA_PAPER_API_KEY and "\n                    "ALPACA_PAPER_SECRET_KEY; demo fallback is disabled."\n                )\n''',
)

replace_once(
    REPLAY,
    '''                "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),\n                "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),\n''',
    '''                "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value().strip(),\n                "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value().strip(),\n''',
)

replace_once(
    REPLAY,
    '''                    response = await client.get("/v2/stocks/bars", params=request_params, headers=headers)\n                    try:\n                        response.raise_for_status()\n''',
    '''                    response = await self._get_with_rate_limit_retry(\n                        client,\n                        "/v2/stocks/bars",\n                        params=request_params,\n                        headers=headers,\n                    )\n                    try:\n                        response.raise_for_status()\n''',
)

marker = '''            self._alpaca_initialized = True\n\n    def _as_utc(self, value: datetime) -> datetime:\n'''
helper = '''            self._alpaca_initialized = True\n\n    async def _get_with_rate_limit_retry(\n        self,\n        client: httpx.AsyncClient,\n        path: str,\n        *,\n        params: dict[str, str | int],\n        headers: dict[str, str],\n        max_attempts: int = 7,\n    ) -> httpx.Response:\n        response: httpx.Response | None = None\n        for attempt in range(max_attempts):\n            response = await client.get(path, params=params, headers=headers)\n            if response.status_code != 429 or attempt == max_attempts - 1:\n                return response\n            retry_after = response.headers.get("Retry-After")\n            try:\n                delay = float(retry_after) if retry_after is not None else min(2**attempt, 20)\n            except ValueError:\n                delay = min(2**attempt, 20)\n            await asyncio.sleep(max(0.0, min(delay, 60.0)))\n        assert response is not None\n        return response\n\n    def _as_utc(self, value: datetime) -> datetime:\n'''
replace_once(REPLAY, marker, helper)

print("Applied Alpaca historical rate-limit retry/backoff hardening.")
