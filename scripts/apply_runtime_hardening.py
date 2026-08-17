from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


ALPACA = "backend/app/adapters/market_data/alpaca.py"

replace_once(
    ALPACA,
    '''    def _headers(self, *, required: bool = False) -> dict[str, str] | None:\n        if not self.settings.alpaca_paper_api_key or not self.settings.alpaca_paper_secret_key:\n''',
    '''    def _headers(self, *, required: bool = False) -> dict[str, str] | None:\n        if not self.settings.is_paper_configured:\n''',
)
replace_once(
    ALPACA,
    '''            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value(),\n            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value(),\n''',
    '''            "APCA-API-KEY-ID": self.settings.alpaca_paper_api_key.get_secret_value().strip(),\n            "APCA-API-SECRET-KEY": self.settings.alpaca_paper_secret_key.get_secret_value().strip(),\n''',
)

print("Applied blank Alpaca credential hardening.")
