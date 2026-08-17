from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:120]!r}")
    target.write_text(text.replace(old, new, count))


# First finish the previously prepared restart/API hardening pass, which also
# removes its own temporary workflow and script after patching.
prior = ROOT / "scripts/apply_restart_api_hardening.py"
if prior.exists():
    runpy.run_path(str(prior), run_name="__main__")

# Exact internal equity is required when one replay day hands capital to the next.
# UI/account snapshots may stay rounded to cents, but validation must not discard
# sub-cent cash created by fractional-share fills at every session boundary.
replace(
    "backend/app/adapters/broker/paper.py",
    "        self.account.updated_at = self.now_provider()\n        return self.account\n\n    def _roll_period_anchors",
    "        self.account.updated_at = self.now_provider()\n        return self.account\n\n"
    "    def precise_equity(self) -> float:\n"
    "        exposure = sum(position.qty * position.market_price for position in self.positions.values())\n"
    "        return float(self.account.cash + exposure)\n\n"
    "    def _roll_period_anchors",
)

replace(
    "backend/app/domain/validation.py",
    "            final_status = await trader.get_status()\n            simulated_end = final_status.simulated_clock or simulated_end\n",
    "            final_status = await trader.get_status()\n"
    "            exact_balance = (\n"
    "                trader.broker.precise_equity()\n"
    "                if trader.broker is not None\n"
    "                else final_status.current_equity\n"
    "            )\n"
    "            simulated_end = final_status.simulated_clock or simulated_end\n",
)
replace(
    "backend/app/domain/validation.py",
    "                    ending_balance=final_status.current_equity,\n                    pnl=round(final_status.current_equity - balance, 2),\n",
    "                    ending_balance=round(exact_balance, 6),\n                    pnl=round(exact_balance - balance, 2),\n",
)
replace(
    "backend/app/domain/validation.py",
    "            balance = final_status.current_equity\n",
    "            balance = exact_balance\n",
)

# Catalyst-labelled and options strategies must not create confirmation families
# when their underlying data/execution path is unavailable. They can be explicitly
# re-enabled when real point-in-time catalyst/contract adapters are wired in.
replace(
    "backend/app/domain/strategies.py",
    "        for strategy in self.strategies:\n            self.metrics[strategy.name] = StrategyMetric(name=strategy.name)\n",
    "        for strategy in self.strategies:\n"
    "            self.metrics[strategy.name] = StrategyMetric(name=strategy.name)\n"
    "        data_dependent_disabled = {\n"
    "            'earnings-momentum',\n"
    "            'catalyst-momentum',\n"
    "            'news-momentum',\n"
    "            'bullish-options-momentum',\n"
    "            'bearish-options-momentum',\n"
    "        }\n"
    "        for name in data_dependent_disabled:\n"
    "            self.metrics[name].enabled = False\n",
)

# Shared entry regime and volatility controls. All inputs are point-in-time bars
# exposed by the provider, so replay cannot see future bars.
regime_path = ROOT / "backend/app/domain/regime_filter.py"
regime_path.write_text('''from dataclasses import dataclass\n\nfrom app.domain.enums import SignalDirection\nfrom app.domain.schemas import Bar\nfrom app.domain.trend import TrendIntelligenceEngine\n\n\nBULLISH_DIRECTIONS = {SignalDirection.LONG, SignalDirection.LONG_CALL, SignalDirection.DEBIT_CALL_SPREAD}\n\n\n@dataclass(slots=True)\nclass EntryRegimeAssessment:\n    allowed: bool\n    label: str\n    reason: str\n    market_score: int\n    recent_range_pct: float\n    size_multiplier: float = 1.0\n\n    def as_dict(self) -> dict[str, object]:\n        return {\n            "allowed": self.allowed,\n            "label": self.label,\n            "reason": self.reason,\n            "market_score": self.market_score,\n            "recent_range_pct": round(self.recent_range_pct, 6),\n            "size_multiplier": self.size_multiplier,\n        }\n\n\ndef _trend_score(symbol: str, bars: list[Bar]) -> int:\n    if len(bars) < 3:\n        return 50\n    frames = {\n        "1m": bars[-30:],\n        "5m": bars[-45::5] or bars,\n        "15m": bars[-60::15] or bars,\n        "1h": bars[-60::30] or bars,\n        "daily": bars,\n        "weekly": bars,\n    }\n    return TrendIntelligenceEngine().score(symbol, frames).score\n\n\ndef _range_pct(bars: list[Bar]) -> float:\n    window = bars[-20:]\n    if len(window) < 3 or window[0].close <= 0:\n        return 0.0\n    return (max(bar.high for bar in window) - min(bar.low for bar in window)) / window[0].close\n\n\nasync def assess_entry_regime(\n    market_data,\n    *,\n    direction: SignalDirection,\n    opportunity_score: int,\n    relative_volume: float,\n) -> EntryRegimeAssessment:\n    if direction not in BULLISH_DIRECTIONS:\n        return EntryRegimeAssessment(True, "non-long", "Broad-market long gate not applicable", 50, 0.0, 0.75)\n\n    spy = await market_data.get_bars("SPY", limit=60)\n    qqq = await market_data.get_bars("QQQ", limit=60)\n    if len(spy) < 10 or len(qqq) < 10:\n        return EntryRegimeAssessment(False, "insufficient", "Insufficient point-in-time SPY/QQQ bars for market regime confirmation", 0, 0.0, 0.0)\n\n    market_score = round((_trend_score("SPY", spy) + _trend_score("QQQ", qqq)) / 2)\n    recent_range = max(_range_pct(spy), _range_pct(qqq))\n\n    if market_score <= 42:\n        return EntryRegimeAssessment(False, "bearish", f"Broad-market trend score {market_score} blocks new long momentum entries", market_score, recent_range, 0.0)\n    if market_score < 52 and opportunity_score < 88:\n        return EntryRegimeAssessment(False, "mixed-bearish", f"Mixed/bearish market score {market_score} requires Opportunity Score >= 88", market_score, recent_range, 0.0)\n    if recent_range < 0.0035 and relative_volume < 1.5 and opportunity_score < 92:\n        return EntryRegimeAssessment(False, "low-activity", "Low broad-market range requires >=1.5x relative volume or Turbo-quality score", market_score, recent_range, 0.0)\n\n    size_multiplier = 1.0\n    label = "supportive"\n    if market_score < 60:\n        size_multiplier = min(size_multiplier, 0.75)\n        label = "mixed"\n    if recent_range > 0.02:\n        size_multiplier = min(size_multiplier, 0.65)\n        label = "high-volatility"\n    return EntryRegimeAssessment(True, label, "Point-in-time broad-market regime permits entry", market_score, recent_range, size_multiplier)\n\n\ndef adaptive_stop_distance_pct(\n    bars: list[Bar],\n    entry_price: float,\n    *,\n    high_conviction: bool = False,\n) -> float:\n    if entry_price <= 0 or len(bars) < 3:\n        return 0.02 if high_conviction else 0.025\n    true_ranges: list[float] = []\n    previous_close = bars[0].close\n    for bar in bars[1:]:\n        true_ranges.append(\n            max(\n                bar.high - bar.low,\n                abs(bar.high - previous_close),\n                abs(bar.low - previous_close),\n            )\n        )\n        previous_close = bar.close\n    sample = true_ranges[-14:]\n    atr = sum(sample) / max(1, len(sample))\n    raw = (atr / entry_price) * (1.5 if high_conviction else 1.8)\n    minimum = 0.006 if high_conviction else 0.008\n    maximum = 0.020 if high_conviction else 0.025\n    return round(max(minimum, min(maximum, raw)), 6)\n''')

for path in ["backend/app/services/paper_session.py", "backend/app/services/replay_session.py"]:
    replace(
        path,
        "from app.domain.risk import RiskManager, sector_for_symbol\n",
        "from app.domain.regime_filter import adaptive_stop_distance_pct, assess_entry_regime\n"
        "from app.domain.risk import RiskManager, sector_for_symbol\n",
    )

# Paper entry: point-in-time broad-market confirmation and volatility-aware stop.
replace(
    "backend/app/services/paper_session.py",
    "        if opportunity.data_freshness.stale:\n            await self._journal_rejection(opportunity, [\"Data stale\"])\n            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [\"Data stale\"]}\n        self.broker.set_quote(opportunity.quote)\n",
    "        if opportunity.data_freshness.stale:\n"
    "            await self._journal_rejection(opportunity, [\"Data stale\"])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [\"Data stale\"]}\n"
    "        regime = await assess_entry_regime(\n"
    "            self.market_data,\n"
    "            direction=opportunity.direction,\n"
    "            opportunity_score=opportunity.score,\n"
    "            relative_volume=opportunity.quote.relative_volume,\n"
    "        )\n"
    "        if not regime.allowed:\n"
    "            await self._journal_rejection(opportunity, [regime.reason])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [regime.reason]}\n"
    "        self.broker.set_quote(opportunity.quote)\n",
)
replace(
    "backend/app/services/paper_session.py",
    "        stop_distance_pct = 0.035 if opportunity.high_conviction_candidate else 0.04\n        entry_price = opportunity.quote.ask\n",
    "        entry_price = opportunity.quote.ask\n"
    "        symbol_bars = await self.market_data.get_bars(opportunity.symbol, limit=30)\n"
    "        stop_distance_pct = adaptive_stop_distance_pct(\n"
    "            symbol_bars, entry_price, high_conviction=opportunity.high_conviction_candidate\n"
    "        )\n",
)
replace(
    "backend/app/services/paper_session.py",
    "        if not approval.approved:\n",
    "        journal.scanner_context[\"market_regime_gate\"] = regime.as_dict()\n"
    "        if regime.size_multiplier < 1.0:\n"
    "            journal.approval_reasons.append(\n"
    "                f\"Market regime scaled position to {regime.size_multiplier:.0%}\"\n"
    "            )\n"
    "        if not approval.approved:\n",
)
replace(
    "backend/app/services/paper_session.py",
    "        qty = int(approval.max_position_value / max(price, 1))\n",
    "        qty = int((approval.max_position_value * regime.size_multiplier) / max(price, 1))\n",
)

# Replay entry receives the exact same no-lookahead gate and stop logic.
replace(
    "backend/app/services/replay_session.py",
    "        if opportunity.data_freshness.stale:\n            await self._journal_rejection(opportunity, [\"Historical data stale or missing\"])\n            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [\"Historical data stale or missing\"]}\n\n        self.broker.set_quote(opportunity.quote)\n",
    "        if opportunity.data_freshness.stale:\n"
    "            await self._journal_rejection(opportunity, [\"Historical data stale or missing\"])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [\"Historical data stale or missing\"]}\n\n"
    "        regime = await assess_entry_regime(\n"
    "            self.market_data,\n"
    "            direction=opportunity.direction,\n"
    "            opportunity_score=opportunity.score,\n"
    "            relative_volume=opportunity.quote.relative_volume,\n"
    "        )\n"
    "        if not regime.allowed:\n"
    "            await self._journal_rejection(opportunity, [regime.reason])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [regime.reason]}\n\n"
    "        self.broker.set_quote(opportunity.quote)\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        entry_price = opportunity.quote.ask\n        stop_distance_pct = 0.035 if opportunity.high_conviction_candidate else 0.04\n",
    "        entry_price = opportunity.quote.ask\n"
    "        symbol_bars = await self.market_data.get_bars(opportunity.symbol, limit=30)\n"
    "        stop_distance_pct = adaptive_stop_distance_pct(\n"
    "            symbol_bars, entry_price, high_conviction=opportunity.high_conviction_candidate\n"
    "        )\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        journal.scanner_context[\"replay_mode\"] = True\n",
    "        journal.scanner_context[\"replay_mode\"] = True\n"
    "        journal.scanner_context[\"market_regime_gate\"] = regime.as_dict()\n"
    "        if regime.size_multiplier < 1.0:\n"
    "            journal.approval_reasons.append(\n"
    "                f\"Market regime scaled position to {regime.size_multiplier:.0%}\"\n"
    "            )\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        qty = int(approval.max_position_value / max(price, 1))\n",
    "        qty = int((approval.max_position_value * regime.size_multiplier) / max(price, 1))\n",
)

# Make trade management use R multiples derived from the actual initial fill/stop,
# rather than hard-coded +3%, +4%, and +5% thresholds disconnected from volatility.
paper_old = '''            if quote.last >= managed.entry_price * 1.03:\n                managed.stop_price = max(managed.stop_price, managed.entry_price)\n            if quote.last >= managed.entry_price * 1.04:\n                managed.trailing_stop_price = max(managed.trailing_stop_price, round(managed.high_water_mark * 0.97, 2))\n'''
paper_new = '''            initial_risk_pct = max(\n                abs(managed.entry_price - managed.initial_stop_price) / max(managed.entry_price, 0.01),\n                0.005,\n            )\n            if quote.last >= managed.entry_price * (1 + initial_risk_pct):\n                managed.stop_price = max(managed.stop_price, managed.entry_price)\n            if quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5):\n                trail_pct = max(0.005, min(0.02, initial_risk_pct * 0.75))\n                managed.trailing_stop_price = max(\n                    managed.trailing_stop_price, round(managed.high_water_mark * (1 - trail_pct), 2)\n                )\n'''
replace("backend/app/services/paper_session.py", paper_old, paper_new)

replay_old = '''            if quote.last >= managed.entry_price * 1.03:\n                managed.stop_price = max(managed.stop_price, managed.entry_price)\n            if quote.last >= managed.entry_price * 1.04:\n                managed.trailing_stop_price = max(\n                    managed.trailing_stop_price,\n                    round(managed.high_water_mark * 0.97, 2),\n                )\n'''
replay_new = '''            initial_risk_pct = max(\n                abs(managed.entry_price - managed.initial_stop_price) / max(managed.entry_price, 0.01),\n                0.005,\n            )\n            if quote.last >= managed.entry_price * (1 + initial_risk_pct):\n                managed.stop_price = max(managed.stop_price, managed.entry_price)\n            if quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5):\n                trail_pct = max(0.005, min(0.02, initial_risk_pct * 0.75))\n                managed.trailing_stop_price = max(\n                    managed.trailing_stop_price,\n                    round(managed.high_water_mark * (1 - trail_pct), 2),\n                )\n'''
replace("backend/app/services/replay_session.py", replay_old, replay_new)

# Pyramiding is reserved for the genuinely high-conviction path; normal trades do
# not gain risk merely because they happened to move 5%.
replace(
    "backend/app/services/paper_session.py",
    "                quote.last >= managed.entry_price * 1.05\n                and not managed.high_conviction\n",
    "                quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5)\n                and managed.high_conviction\n",
)
replace(
    "backend/app/services/replay_session.py",
    "                quote.last >= managed.entry_price * 1.05\n                and managed.high_conviction\n",
    "                quote.last >= managed.entry_price * (1 + initial_risk_pct * 1.5)\n                and managed.high_conviction\n",
)

# Validation metadata must describe the actual adaptive management rules.
replace(
    "backend/app/domain/validation.py",
    '''            "stop_target_logic": {\n                "normal_stop_distance_pct": 0.04,\n                "high_conviction_stop_distance_pct": 0.035,\n                "target_reward_risk": 2.0,\n                "trailing_stop": True,\n                "partial_profit": True,\n                "pyramiding": True,\n            },\n''',
    '''            "stop_target_logic": {\n                "adaptive_atr_stop": True,\n                "normal_stop_bounds_pct": [0.008, 0.025],\n                "high_conviction_stop_bounds_pct": [0.006, 0.020],\n                "target_reward_risk": 2.0,\n                "breakeven_at_r": 1.0,\n                "trailing_activation_r": 1.5,\n                "partial_profit": True,\n                "pyramiding_high_conviction_only": True,\n            },\n''',
)
replace(
    "backend/app/domain/validation.py",
    '''            "market_regime_settings": {\n                "calendar": "XNYS",\n                "timezone": "America/New_York",\n            },\n''',
    '''            "market_regime_settings": {\n                "calendar": "XNYS",\n                "timezone": "America/New_York",\n                "point_in_time_spy_qqq_confirmation": True,\n                "bearish_long_block_score": 42,\n                "mixed_market_quality_floor": 88,\n                "volatility_position_scaling": True,\n            },\n''',
)

# Regression coverage for the new invariants.
test_path = ROOT / "tests/backend/test_research_strategy_hardening.py"
test_path.write_text('''import asyncio\nfrom datetime import UTC, datetime, timedelta\n\nfrom app.adapters.broker.paper import PaperBroker\nfrom app.domain.enums import SignalDirection\nfrom app.domain.regime_filter import adaptive_stop_distance_pct, assess_entry_regime\nfrom app.domain.schemas import Bar\nfrom app.domain.strategies import StrategyRegistry\n\n\nclass FakeBarsProvider:\n    def __init__(self, bars):\n        self.bars = bars\n\n    async def get_bars(self, symbol, timeframe="1Min", limit=60):\n        del symbol, timeframe\n        return self.bars[-limit:]\n\n\ndef bars_with_drift(drift: float, count: int = 60):\n    current = datetime(2026, 8, 17, 13, 30, tzinfo=UTC)\n    price = 100.0\n    result = []\n    for idx in range(count):\n        nxt = price * (1 + drift)\n        result.append(\n            Bar(\n                symbol="SPY",\n                timestamp=current + timedelta(minutes=idx),\n                open=price,\n                high=max(price, nxt) * 1.0005,\n                low=min(price, nxt) * 0.9995,\n                close=nxt,\n                volume=100_000 + idx * 100,\n            )\n        )\n        price = nxt\n    return result\n\n\ndef test_exact_equity_keeps_subcent_internal_cash():\n    broker = PaperBroker(starting_equity=2000)\n    broker.account.cash = 2000.005\n    rounded = asyncio.run(broker.get_account())\n    assert rounded.equity == 2000.01\n    assert broker.precise_equity() == 2000.005\n\n\ndef test_bearish_broad_market_blocks_new_long_entries():\n    assessment = asyncio.run(\n        assess_entry_regime(\n            FakeBarsProvider(bars_with_drift(-0.0015)),\n            direction=SignalDirection.LONG,\n            opportunity_score=95,\n            relative_volume=2.0,\n        )\n    )\n    assert not assessment.allowed\n    assert assessment.market_score <= 42\n\n\ndef test_adaptive_stop_is_bounded_and_volatility_sensitive():\n    calm = adaptive_stop_distance_pct(bars_with_drift(0.0001), 100.0)\n    active = adaptive_stop_distance_pct(bars_with_drift(0.002), 100.0)\n    assert 0.008 <= calm <= 0.025\n    assert 0.008 <= active <= 0.025\n    assert active >= calm\n\n\ndef test_unavailable_catalyst_and_options_strategies_do_not_inflate_confirmation():\n    registry = StrategyRegistry()\n    for name in {\n        "earnings-momentum",\n        "catalyst-momentum",\n        "news-momentum",\n        "bullish-options-momentum",\n        "bearish-options-momentum",\n    }:\n        assert registry.metrics[name].enabled is False\n''')

# Add a concise research rationale to the repository so future tuning does not
# silently mutate these safeguards against one backtest sample.
doc = ROOT / "docs/research-hardening-2026-08.md"
doc.parent.mkdir(parents=True, exist_ok=True)
doc.write_text('''# Nancy research hardening — August 2026\n\nThis pass separates correctness from profitability and keeps live trading locked.\n\n## Evidence used\n\n- Moskowitz, Ooi & Pedersen, *Time Series Momentum* (Journal of Financial Economics, 2012): trend direction contains persistent information across liquid markets. Nancy therefore requires point-in-time SPY/QQQ alignment before initiating ordinary long momentum exposure.\n- Moreira & Muir, *Volatility-Managed Portfolios* (Journal of Finance / NBER WP 22208): scaling risk down when volatility is elevated can improve risk-adjusted outcomes. Nancy therefore reduces new-position size in high-volatility broad-market conditions.\n- Bailey, Borwein, Lopez de Prado & Zhu, *The Probability of Backtest Overfitting*: repeated tuning to one historical sample can select noise. Exact thresholds in Nancy are conservative engineering defaults and must be evaluated with walk-forward/out-of-sample tests rather than tuned until one period turns profitable.\n- Alpaca Market Data documentation: IEX is a single exchange while SIP is consolidated; historical bars, quotes, news and options are separate products/endpoints. Missing point-in-time feeds must not be replaced with fabricated confirmations.\n\n## Guardrails\n\n- Catalyst/news/earnings strategy families remain disabled until a point-in-time verified catalyst adapter is connected.\n- Options strategy families remain disabled until historical contract selection/data and executable options orders are integrated.\n- Replay uses only information timestamped at or before the simulated clock.\n- Internal replay capital is carried at full precision between sessions; display/report values may be rounded to cents.\n- ATR-style stop distance is bounded to avoid both unrealistically tight and excessively wide intraday stops.\n- Pyramiding is high-conviction-only and remains subject to portfolio, concentration, sector, buying-power and drawdown gates.\n''')

# Remove this one-time patch machinery before the validated commit.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/apply-research-strategy-hardening.yml"
if workflow.exists():
    workflow.unlink()

print("research strategy hardening applied")
