from pathlib import Path

path = Path("backend/app/adapters/market_data/replay.py")
text = path.read_text()

old_params = '''        params: dict[str, str | int] = {
            "symbols": symbol,
            "start": start.isoformat(),
            "end": current.isoformat(),
            "feed": self.settings.nancy_replay_alpaca_feed,
            "limit": 1000,
            "sort": "desc",
        }
'''
new_params = '''        params: dict[str, str | int] = {
            "start": start.isoformat(),
            "end": current.isoformat(),
            "feed": self.settings.nancy_replay_alpaca_feed,
            "limit": 1000,
            "sort": "desc",
        }
'''
if text.count(old_params) != 1:
    raise RuntimeError("Expected one historical execution quote params block")
text = text.replace(old_params, new_params, 1)

old_request = '''                response = await alpaca_request_gate.get(client, "/v2/stocks/quotes", params=params, headers=headers)
                response.raise_for_status()
                payload = response.json()
'''
new_request = '''                response = await alpaca_request_gate.get(
                    client,
                    f"/v2/stocks/{symbol}/quotes",
                    params=params,
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()
'''
if text.count(old_request) != 1:
    raise RuntimeError("Expected one historical execution quote request block")
text = text.replace(old_request, new_request, 1)

old_quotes = '''        quotes = (payload.get("quotes") or {}).get(symbol) or []
        if not isinstance(quotes, list):
            quotes = []
'''
new_quotes = '''        quotes = payload.get("quotes") or []
        if not isinstance(quotes, list):
            raise TypeError(
                f"Alpaca single-symbol historical quote response for {symbol} had an unexpected format"
            )
'''
if text.count(old_quotes) != 1:
    raise RuntimeError("Expected one multi-symbol quote response parser")
text = text.replace(old_quotes, new_quotes, 1)

path.write_text(text)
