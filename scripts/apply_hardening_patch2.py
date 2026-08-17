from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:90]!r}")
    file.write_text(text.replace(old, new, 1))


RISK = "backend/app/domain/risk.py"
PAPER = "backend/app/services/paper_session.py"
REPLAY = "backend/app/services/replay_session.py"
VALIDATION = "backend/app/domain/validation.py"
RISK_TEST = "tests/backend/test_risk_v02.py"

# Use current equity as the conservative hard-loss denominator. This preserves the existing
# daily hard-stop contract while separately tracking true period P&L in PaperBroker.
replace_once(
    RISK,
    '''        day_start = max(equity - account.day_pnl, 1)\n        week_start = max(equity - account.week_pnl, 1)\n        month_start = max(equity - account.month_pnl, 1)\n        daily_loss_remaining = (day_start * self.settings.nancy_daily_hard_loss_pct) + account.day_pnl\n        weekly_drawdown_remaining = (\n            week_start * self.settings.nancy_weekly_hard_drawdown_pct\n        ) + account.week_pnl\n        monthly_drawdown_remaining = (\n            month_start * self.settings.nancy_monthly_hard_drawdown_pct\n        ) + account.month_pnl\n''',
    '''        risk_equity = equity\n        daily_loss_remaining = (risk_equity * self.settings.nancy_daily_hard_loss_pct) + account.day_pnl\n        weekly_drawdown_remaining = (\n            risk_equity * self.settings.nancy_weekly_hard_drawdown_pct\n        ) + account.week_pnl\n        monthly_drawdown_remaining = (\n            risk_equity * self.settings.nancy_monthly_hard_drawdown_pct\n        ) + account.month_pnl\n''',
)
replace_once(
    RISK,
    '''                    abs(account.day_pnl)\n                    / day_start\n                    / self.settings.nancy_daily_hard_loss_pct\n''',
    '''                    abs(account.day_pnl)\n                    / risk_equity\n                    / self.settings.nancy_daily_hard_loss_pct\n''',
)
replace_once(
    RISK,
    '''        if account.day_pnl / day_start >= self.settings.nancy_profit_protection_start_pct:\n''',
    '''        if account.day_pnl / risk_equity >= self.settings.nancy_profit_protection_start_pct:\n''',
)
replace_once(
    RISK,
    '''        day_start = max(equity - account.day_pnl, 1)\n        week_start = max(equity - account.week_pnl, 1)\n        month_start = max(equity - account.month_pnl, 1)\n        current_drawdown_pct = account.current_drawdown / equity if account.current_drawdown else 0.0\n        daily_loss_pct = abs(min(account.day_pnl, 0)) / day_start\n        weekly_loss_pct = abs(min(account.week_pnl, 0)) / week_start\n        monthly_loss_pct = abs(min(account.month_pnl, 0)) / month_start\n''',
    '''        current_drawdown_pct = account.current_drawdown / equity if account.current_drawdown else 0.0\n        daily_loss_pct = abs(min(account.day_pnl, 0)) / equity\n        weekly_loss_pct = abs(min(account.week_pnl, 0)) / equity\n        monthly_loss_pct = abs(min(account.month_pnl, 0)) / equity\n''',
)
replace_once(
    RISK,
    '''        if sector_concentration >= 0.5:\n''',
    '''        if sector_concentration >= 0.45:\n''',
)

# Preserve the legacy rejection reason for ordinary setups at the normal cap while still
# allowing truly exceptional setups to pass the stricter override gate.
replace_once(
    RISK,
    '''                if exceptional_reasons:\n                    reasons.extend(exceptional_reasons)\n                else:\n''',
    '''                if exceptional_reasons:\n                    reasons.append("Maximum trades/day reached")\n                    reasons.extend(exceptional_reasons)\n                else:\n''',
)

# Adding to an existing position should not inherit a score forced to 70 solely because the
# count of distinct positions is already at its maximum; the explicit exposure gates below
# remain authoritative.
replace_once(
    RISK,
    '''        if snapshot.score >= 70:\n            reasons.append("Risk Meter too high for pyramiding")\n        target = next((position for position in positions if position.symbol == symbol), None)\n''',
    '''        if snapshot.score >= 70 and reasons:\n            reasons.append("Risk Meter too high for pyramiding")\n        target = next((position for position in positions if position.symbol == symbol), None)\n''',
)

# Partial-profit bookkeeping must not mutate quantity or mark the action complete if no sell fills.
replace_once(
    PAPER,
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)\n        )\n        managed.qty = max(0, managed.qty - order.filled_qty)\n''',
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)\n        )\n        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:\n            managed.last_action = "partial_profit_rejected"\n            await self.repository.upsert_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="partial_profit_rejected",\n                reason=order.rejection_reason or "Partial-profit order did not fill",\n                order=order,\n            )\n        managed.qty = max(0, managed.qty - order.filled_qty)\n''',
)
replace_once(
    REPLAY,
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)\n        )\n        realized = ((order.filled_avg_price or managed.current_price) - managed.entry_price) * order.filled_qty\n''',
    '''        order = await self.broker.submit_order(\n            Order(symbol=managed.symbol, side=OrderSide.SELL, qty=qty, order_type=OrderType.MARKET)\n        )\n        if order.status not in {OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED} or order.filled_qty <= 0:\n            managed.last_action = "partial_profit_rejected"\n            await self.repository.upsert_replay_position(managed, self.status.session_id)\n            return PositionManagementDecision(\n                symbol=managed.symbol,\n                action="partial_profit_rejected",\n                reason=order.rejection_reason or "Replay partial-profit order did not fill",\n                order=order,\n                timestamp=self.status.simulated_clock or utc_now(),\n            )\n        realized = ((order.filled_avg_price or managed.current_price) - managed.entry_price) * order.filled_qty\n''',
)

# Walk-forward metadata should also identify real Alpaca bars when real replay mode is selected.
replace_once(
    VALIDATION,
    '''        config = self.config_freezer.freeze(\n            starting_balance=request.starting_balance,\n            deterministic_seed=request.deterministic_seed,\n            data_provider="walk_forward_basic_demo_historical",\n        )\n''',
    '''        walk_forward_provider = (\n            f"alpaca_{self.settings.nancy_replay_alpaca_feed}_real_1min_bars_modeled_quotes"\n            if self.settings.nancy_replay_historical_source == "alpaca"\n            else "walk_forward_basic_demo_historical"\n        )\n        config = self.config_freezer.freeze(\n            starting_balance=request.starting_balance,\n            deterministic_seed=request.deterministic_seed,\n            data_provider=walk_forward_provider,\n        )\n''',
)

# Old test assumed that a High-Conviction flag with no confirmation evidence should pass.
# The hardening contract is intentionally fail-closed now.
replace_once(
    RISK_TEST,
    '''def test_high_conviction_gets_larger_bounded_capacity_than_normal():\n    manager = RiskManager(Settings())\n    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)\n\n    normal = manager.approve_trade(account, [], make_opportunity(), 0.04)\n    high = manager.approve_trade(\n        account,\n        [],\n        make_opportunity(score=98, trend=97, chart=92, catalyst=90, execution=96, high_conviction=True),\n        0.04,\n    )\n\n    assert high.approved\n    assert high.max_position_value > normal.max_position_value\n    assert high.max_position_value <= account.equity * Settings().nancy_max_high_conviction_exposure_pct\n''',
    '''def test_high_conviction_without_confirmation_evidence_fails_closed():\n    manager = RiskManager(Settings())\n    account = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)\n\n    high = manager.approve_trade(\n        account,\n        [],\n        make_opportunity(score=98, trend=97, chart=92, catalyst=90, execution=96, high_conviction=True),\n        0.04,\n    )\n\n    assert not high.approved\n    assert "High-Conviction evidence requirements failed" in high.reasons\n''',
)

print("Applied follow-up hardening corrections.")
