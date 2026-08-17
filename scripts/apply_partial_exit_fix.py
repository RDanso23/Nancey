from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:120]!r}")
    file.write_text(text.replace(old, new, 1))


for path, upsert, update_journal, close_position, timestamp_expr in [
    (
        "backend/app/services/replay_session.py",
        "upsert_replay_position",
        "update_replay_journal",
        "close_replay_position",
        "self.status.simulated_clock or utc_now()",
    ),
    (
        "backend/app/services/paper_session.py",
        "upsert_position",
        "update_journal",
        "close_position",
        "utc_now()",
    ),
]:
    marker = '''        exit_price = order.filled_avg_price or managed.current_price\n        realized = (exit_price - managed.entry_price) * order.filled_qty\n        managed.current_price = exit_price\n        managed.last_action = reason\n        journal = await self._load_journal(managed.journal_id)\n'''
    replacement = f'''        exit_price = order.filled_avg_price or managed.current_price\n        realized = (exit_price - managed.entry_price) * order.filled_qty\n        managed.current_price = exit_price\n        remaining_qty = max(0.0, managed.qty - order.filled_qty)\n        if remaining_qty > 1e-6:\n            managed.qty = remaining_qty\n            managed.last_action = f"partial_exit:{{reason}}"\n            await self.repository.{upsert}(managed, self.status.session_id)\n            await self._append_management_action(\n                managed,\n                "partial_exit",\n                f"Exit {{reason}} partially filled; residual position remains open",\n                order,\n                realized_pnl=realized,\n            )\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="partial_exit",\n                reason=f"Exit {{reason}} partially filled; {{remaining_qty:.6f}} shares remain open",\n                qty=order.filled_qty,\n                order=order,\n                price=exit_price,\n                timestamp={timestamp_expr},\n            )\n        managed.qty = 0.0\n        managed.last_action = reason\n        journal = await self._load_journal(managed.journal_id)\n'''
    replace_once(path, marker, replacement)

print("Applied partial-exit residual-position accounting fix.")
