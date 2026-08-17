from pathlib import Path

path = Path("backend/app/services/replay_session.py")
text = path.read_text()
old = "            quote = await self.market_data.get_execution_quote(symbol)\n"
new = "            quote = await self.market_data.get_quote(symbol)\n"
count = text.count(old)
if count != 1:
    raise RuntimeError(f"Expected one replay management execution-quote poll, found {count}")
path.write_text(text.replace(old, new, 1))
