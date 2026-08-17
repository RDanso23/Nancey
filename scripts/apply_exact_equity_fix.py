from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


BROKER = "backend/app/adapters/broker/paper.py"
REPLAY = "backend/app/services/replay_session.py"

replace_once(
    BROKER,
    '''    async def get_account(self) -> AccountSnapshot:\n        exposure = sum(\n            position.qty * position.market_price for position in self.positions.values()\n        )\n        unrealized = sum(\n            position.unrealized_pnl for position in self.positions.values()\n        )\n        equity = self.account.cash + exposure\n''',
    '''    def exact_equity(self) -> float:\n        exposure = sum(\n            position.qty * position.market_price for position in self.positions.values()\n        )\n        return self.account.cash + exposure\n\n    async def get_account(self) -> AccountSnapshot:\n        unrealized = sum(\n            position.unrealized_pnl for position in self.positions.values()\n        )\n        equity = self.exact_equity()\n''',
)

replace_once(
    REPLAY,
    '''    async def _save_status(self) -> None:\n        if self.broker:\n            account = await self.broker.get_account()\n            self.status.current_equity = account.equity\n            self.status.realized_pnl = account.realized_pnl\n''',
    '''    async def _save_status(self) -> None:\n        if self.broker:\n            account = await self.broker.get_account()\n            self.status.current_equity = self.broker.exact_equity()\n            self.status.realized_pnl = account.realized_pnl\n''',
)

print("Applied exact replay equity chaining fix.")
