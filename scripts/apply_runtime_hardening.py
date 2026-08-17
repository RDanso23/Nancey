from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


BROKER = "backend/app/adapters/broker/paper.py"

replace_once(
    BROKER,
    '''from datetime import UTC, datetime\n''',
    '''from datetime import UTC, datetime\nfrom zoneinfo import ZoneInfo\n''',
)
replace_once(
    BROKER,
    '''    def _period_keys(self, value: datetime) -> dict[str, str]:\n        local_date = value.date()\n''',
    '''    def _period_keys(self, value: datetime) -> dict[str, str]:\n        market_time = value if value.tzinfo is not None else value.replace(tzinfo=UTC)\n        local_date = market_time.astimezone(ZoneInfo("America/New_York")).date()\n''',
)

print("Applied America/New_York period accounting hardening.")
