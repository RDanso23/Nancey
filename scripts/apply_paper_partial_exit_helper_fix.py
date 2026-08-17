from pathlib import Path

path = Path("backend/app/services/paper_session.py")
text = path.read_text()
old = '''            await self._append_management_action(\n                managed,\n                "partial_exit",\n                f"Exit {reason} partially filled; residual position remains open",\n                order,\n                realized_pnl=realized,\n            )\n'''
new = '''            await self._append_management_action(\n                managed,\n                "partial_exit",\n                f"Exit {reason} partially filled; residual position remains open",\n                order,\n            )\n'''
if text.count(old) != 1:
    raise RuntimeError(f"Expected exactly one paper partial-exit helper call, found {text.count(old)}")
path.write_text(text.replace(old, new, 1))
print("Removed unsupported realized_pnl argument from paper partial-exit helper call.")
