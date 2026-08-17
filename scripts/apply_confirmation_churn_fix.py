from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:120]!r}")
    target.write_text(text.replace(old, new, count))


# Two structural controls: require at least two genuinely independent evidence clusters
# and prevent rapid same-symbol re-entry after a completed exit.
replace(
    "backend/app/config.py",
    "    nancy_exceptional_trade_min_expected_reward_usd: float = 500.0\n",
    "    nancy_exceptional_trade_min_expected_reward_usd: float = 500.0\n"
    "    nancy_min_independent_confirmation_clusters: int = 2\n"
    "    nancy_symbol_reentry_cooldown_minutes: int = 60\n",
)

# Momentum, trend, and relative strength are all transformations of directional price
# persistence and are not independent pieces of evidence. Keep their family score caps,
# but collapse them to one cluster for confirmation counting.
replace(
    "backend/app/domain/composite.py",
    "def signal_family(strategy: str) -> SignalFamily:\n    return STRATEGY_FAMILIES.get(strategy, SignalFamily.CHART_PATTERN)\n\n\ndef _side",
    "def signal_family(strategy: str) -> SignalFamily:\n"
    "    return STRATEGY_FAMILIES.get(strategy, SignalFamily.CHART_PATTERN)\n\n\n"
    "def confirmation_cluster(family: SignalFamily) -> str:\n"
    "    if family in {SignalFamily.MOMENTUM, SignalFamily.TREND, SignalFamily.RELATIVE_STRENGTH}:\n"
    "        return \"directional_trend\"\n"
    "    return family.value\n\n\n"
    "def _side",
)
replace(
    "backend/app/domain/composite.py",
    "        confirming_families = {signal.family for signal in confirming}\n        independent_count = len(confirming_families)\n        duplicate_signal_count = max(0, len(confirming) - independent_count)\n",
    "        confirming_families = {signal.family for signal in confirming}\n"
    "        confirming_clusters = {confirmation_cluster(signal.family) for signal in confirming}\n"
    "        independent_count = len(confirming_clusters)\n"
    "        duplicate_signal_count = max(0, len(confirming) - independent_count)\n",
)
replace(
    "backend/app/domain/composite.py",
    "        confirmations = (\n            \", \".join(sorted({signal.family.value.replace(\"_\", \" \") for signal in confirming}))\n            or \"no independent confirmation\"\n        )\n",
    "        confirmations = (\n"
    "            \", \".join(sorted({confirmation_cluster(signal.family).replace(\"_\", \" \") for signal in confirming}))\n"
    "            or \"no independent confirmation\"\n"
    "        )\n",
)

# Risk approval now requires actual independent confirmation for CompositeOpportunity
# objects. Base Opportunity fixtures/tools without this field retain their old behavior.
replace(
    "backend/app/domain/risk.py",
    "        if opportunity.score < 70:\n            reasons.append(\"Opportunity Score below minimum\")\n",
    "        if opportunity.score < 70:\n"
    "            reasons.append(\"Opportunity Score below minimum\")\n"
    "        confirmation_count = getattr(opportunity, \"independent_confirmation_count\", None)\n"
    "        if (\n"
    "            confirmation_count is not None\n"
    "            and confirmation_count < self.settings.nancy_min_independent_confirmation_clusters\n"
    "        ):\n"
    "            reasons.append(\"Insufficient independent confirmation clusters\")\n",
)

# Improve regime scoring using one real point-in-time intraday series instead of
# pretending slices of 1-minute bars are true higher-timeframe datasets.
regime = ROOT / "backend/app/domain/regime_filter.py"
text = regime.read_text()
text = text.replace("from app.domain.trend import TrendIntelligenceEngine\n", "")
start = text.index("def _trend_score(")
end = text.index("\n\ndef _range_pct", start)
new_score = '''def _trend_score(bars: list[Bar]) -> int:\n    if len(bars) < 10:\n        return 50\n    closes = [bar.close for bar in bars]\n    first = closes[0]\n    last = closes[-1]\n    fast = sum(closes[-5:]) / min(5, len(closes))\n    slow_window = closes[-20:]\n    slow = sum(slow_window) / len(slow_window)\n    session_return = (last / first - 1.0) if first > 0 else 0.0\n    score = 50.0\n    score += max(-20.0, min(20.0, session_return / 0.005 * 20.0))\n    slow_gap = (last / slow - 1.0) if slow > 0 else 0.0\n    score += max(-15.0, min(15.0, slow_gap / 0.003 * 15.0))\n    score += 10.0 if fast > slow else -10.0 if fast < slow else 0.0\n    return max(0, min(100, round(score)))\n'''
text = text[:start] + new_score + text[end:]
text = text.replace(
    '    spy = await market_data.get_bars("SPY", limit=60)\n    qqq = await market_data.get_bars("QQQ", limit=60)\n',
    '    spy = await market_data.get_bars("SPY", limit=120)\n    qqq = await market_data.get_bars("QQQ", limit=120)\n',
)
text = text.replace(
    '    market_score = round((_trend_score("SPY", spy) + _trend_score("QQQ", qqq)) / 2)\n',
    '    market_score = round((_trend_score(spy) + _trend_score(qqq)) / 2)\n',
)
text = text.replace(
    '    if market_score <= 42:\n        return EntryRegimeAssessment(False, "bearish", f"Broad-market trend score {market_score} blocks new long momentum entries", market_score, recent_range, 0.0)\n    if market_score < 52 and opportunity_score < 88:\n        return EntryRegimeAssessment(False, "mixed-bearish", f"Mixed/bearish market score {market_score} requires Opportunity Score >= 88", market_score, recent_range, 0.0)\n    if recent_range < 0.0035 and relative_volume < 1.5 and opportunity_score < 92:\n        return EntryRegimeAssessment(False, "low-activity", "Low broad-market range requires >=1.5x relative volume or Turbo-quality score", market_score, recent_range, 0.0)\n',
    '    if market_score <= 45:\n        return EntryRegimeAssessment(False, "bearish", f"Broad-market trend score {market_score} blocks new long momentum entries", market_score, recent_range, 0.0)\n    if market_score < 55 and relative_volume < 1.5:\n        return EntryRegimeAssessment(False, "mixed-bearish", f"Mixed market score {market_score} requires >=1.5x relative volume", market_score, recent_range, 0.0)\n    if recent_range < 0.004 and relative_volume < 1.5:\n        return EntryRegimeAssessment(False, "low-activity", "Low broad-market range requires >=1.5x relative volume", market_score, recent_range, 0.0)\n',
)
text = text.replace("    if market_score < 60:\n", "    if market_score < 62:\n")
regime.write_text(text)

# Replay churn control. State resets naturally for each replay trading day.
replace(
    "backend/app/services/replay_session.py",
    "from datetime import datetime\n",
    "from datetime import datetime, timedelta\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        self.journal_cache: dict[str, TradeJournalEntry] = {}\n        self.latest_snapshot = ScannerSnapshot()\n",
    "        self.journal_cache: dict[str, TradeJournalEntry] = {}\n"
    "        self.last_exit_at: dict[str, datetime] = {}\n"
    "        self.latest_snapshot = ScannerSnapshot()\n",
)
replace(
    "backend/app/services/replay_session.py",
    "    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n        assert self.broker is not None\n",
    "    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n"
    "        assert self.broker is not None\n"
    "        now = self.status.simulated_clock or utc_now()\n"
    "        last_exit = self.last_exit_at.get(opportunity.symbol)\n"
    "        if last_exit and now < last_exit + timedelta(minutes=self.settings.nancy_symbol_reentry_cooldown_minutes):\n"
    "            reason = \"Same-symbol re-entry cooldown active\"\n"
    "            await self._journal_rejection(opportunity, [reason])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [reason]}\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        await self.repository.close_replay_position(managed)\n        self.positions.pop(managed.symbol, None)\n",
    "        await self.repository.close_replay_position(managed)\n"
    "        self.positions.pop(managed.symbol, None)\n"
    "        self.last_exit_at[managed.symbol] = current\n",
)
replace(
    "backend/app/services/replay_session.py",
    "        self.positions = {}\n        self.journal_cache = {}\n",
    "        self.positions = {}\n"
    "        self.journal_cache = {}\n"
    "        self.last_exit_at = {}\n",
)

# Paper churn control, including restoring same-session cooldown timestamps after restart.
replace(
    "backend/app/services/paper_session.py",
    "        self.journal_cache: dict[str, TradeJournalEntry] = {}\n        self._task: asyncio.Task[None] | None = None\n",
    "        self.journal_cache: dict[str, TradeJournalEntry] = {}\n"
    "        self.last_exit_at: dict[str, object] = {}\n"
    "        self._task: asyncio.Task[None] | None = None\n",
)
replace(
    "backend/app/services/paper_session.py",
    "        if latest:\n            self.status.session_id = latest.session_id\n",
    "        if latest:\n"
    "            self.status.session_id = latest.session_id\n",
)
# Restore last exits after latest session metadata is known.
replace(
    "backend/app/services/paper_session.py",
    "            self.status.last_action = \"reconciled\"\n\n        for managed in restored_positions:\n",
    "            self.status.last_action = \"reconciled\"\n"
    "            for entry in await self.repository.list_journal(latest.session_id, limit=1000):\n"
    "                if entry.exit and entry.exit.get(\"timestamp\"):\n"
    "                    try:\n"
    "                        self.last_exit_at[entry.ticker] = datetime.fromisoformat(str(entry.exit[\"timestamp\"]))\n"
    "                    except ValueError:\n"
    "                        continue\n\n"
    "        for managed in restored_positions:\n",
)
replace(
    "backend/app/services/paper_session.py",
    "import asyncio\nfrom datetime import timedelta\n",
    "import asyncio\nfrom datetime import datetime, timedelta\n",
)
replace(
    "backend/app/services/paper_session.py",
    "    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n        self.status.nancy_state = NancyState.EVALUATING\n",
    "    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n"
    "        self.status.nancy_state = NancyState.EVALUATING\n"
    "        now = utc_now()\n"
    "        last_exit = self.last_exit_at.get(opportunity.symbol)\n"
    "        if isinstance(last_exit, datetime) and now < last_exit + timedelta(minutes=self.settings.nancy_symbol_reentry_cooldown_minutes):\n"
    "            reason = \"Same-symbol re-entry cooldown active\"\n"
    "            await self._journal_rejection(opportunity, [reason])\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [reason]}\n",
)
replace(
    "backend/app/services/paper_session.py",
    "        managed.qty = 0.0\n        managed.last_action = reason\n        if journal:\n",
    "        managed.qty = 0.0\n"
    "        managed.last_action = reason\n"
    "        exit_time = utc_now()\n"
    "        if journal:\n",
)
replace(
    "backend/app/services/paper_session.py",
    '            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price}\n',
    '            journal.exit = {"reason": reason, "order": order.model_dump(mode="json"), "price": exit_price, "timestamp": exit_time.isoformat()}\n',
)
replace(
    "backend/app/services/paper_session.py",
    "        await self.repository.close_position(managed)\n        self.positions.pop(managed.symbol, None)\n",
    "        await self.repository.close_position(managed)\n"
    "        self.positions.pop(managed.symbol, None)\n"
    "        self.last_exit_at[managed.symbol] = exit_time\n",
)

# Environment/documented defaults.
env = ROOT / ".env.example"
env_text = env.read_text()
if "NANCY_MIN_INDEPENDENT_CONFIRMATION_CLUSTERS=" not in env_text:
    env_text += "\nNANCY_MIN_INDEPENDENT_CONFIRMATION_CLUSTERS=2\nNANCY_SYMBOL_REENTRY_COOLDOWN_MINUTES=60\n"
env.write_text(env_text)

doc = ROOT / "docs/research-hardening-2026-08.md"
doc.write_text(doc.read_text() + '''\n## Independent evidence and churn control\n\n- Momentum, trend and relative-strength are treated as one directional-trend confirmation cluster rather than three independent confirmations. A tradable composite needs at least two independent clusters.\n- A symbol that fully exits is blocked from immediate re-entry for 60 minutes. The purpose is to reduce repeated stop-out/re-entry churn, not to raise the daily trade cap.\n- The broad-market gate uses only the actually visible intraday SPY/QQQ bars; it does not manufacture pseudo higher-timeframe bars from one-minute data.\n''')

# Regression tests.
test = ROOT / "tests/backend/test_confirmation_churn.py"
test.write_text('''from datetime import UTC, datetime, timedelta\n\nfrom app.config import Settings\nfrom app.domain.composite import CompositeOpportunityEngine\nfrom app.domain.enums import InformationStatus, SignalDirection\nfrom app.domain.risk import RiskManager\nfrom app.domain.schemas import AccountSnapshot, InformationProvenance, Opportunity, Quote\n\n\ndef raw(strategy: str) -> Opportunity:\n    return Opportunity(\n        symbol="MSFT",\n        direction=SignalDirection.LONG,\n        score=94,\n        trend_score=92,\n        chart_score=88,\n        catalyst_score=0,\n        execution_score=95,\n        risk_meter=10,\n        strategy=strategy,\n        thesis=strategy,\n        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100.05, volume=1_000_000, avg_volume=500_000),\n        provenance=InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9),\n    )\n\n\ndef test_directional_indicators_count_as_one_independent_cluster():\n    composite = CompositeOpportunityEngine().aggregate(\n        [raw("momentum"), raw("trend-following"), raw("relative-strength")]\n    )[0][0]\n    assert composite.independent_confirmation_count == 1\n\n\ndef test_breakout_adds_a_second_independent_cluster():\n    composite = CompositeOpportunityEngine().aggregate(\n        [raw("momentum"), raw("trend-following"), raw("relative-strength"), raw("breakout")]\n    )[0][0]\n    assert composite.independent_confirmation_count == 2\n\n\ndef test_risk_manager_rejects_single_cluster_composite():\n    composite = CompositeOpportunityEngine().aggregate(\n        [raw("momentum"), raw("trend-following"), raw("relative-strength")]\n    )[0][0]\n    approval = RiskManager(Settings()).approve_trade(AccountSnapshot(equity=2000, cash=2000, buying_power=2000), [], composite, 0.02)\n    assert not approval.approved\n    assert "Insufficient independent confirmation clusters" in approval.reasons\n''')

# Remove one-time patch machinery before validated commit.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/apply-confirmation-churn-fix.yml"
if workflow.exists():
    workflow.unlink()

print("confirmation and churn fixes applied")
