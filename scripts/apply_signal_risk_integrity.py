from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:140]!r}")
    target.write_text(text.replace(old, new, count))


# ---------------------------------------------------------------------------
# 1) Preserve the raw strategy detector confidence separately from the already-
#    blended Opportunity score. Composite evidence must use the raw detector
#    confidence or it double-counts trend/chart/execution a second time.
# ---------------------------------------------------------------------------
replace(
    "backend/app/domain/schemas.py",
    "    high_conviction_candidate: bool = False\n    independent_confirmation_count: int = 0\n    strategy: str\n",
    "    high_conviction_candidate: bool = False\n"
    "    independent_confirmation_count: int = 0\n"
    "    strategy_confidence: int = Field(default=0, ge=0, le=100)\n"
    "    strategy: str\n",
)
replace(
    "backend/app/domain/scoring.py",
    "            high_conviction_candidate=high_conviction,\n            strategy=signal.strategy,\n",
    "            high_conviction_candidate=high_conviction,\n"
    "            strategy_confidence=signal.confidence,\n"
    "            strategy=signal.strategy,\n",
)
replace(
    "backend/app/domain/composite.py",
    '''def _evidence(opportunity: Opportunity, cap: float = 0.0) -> SignalEvidence:\n    family = signal_family(opportunity.strategy)\n    return SignalEvidence(\n        strategy=opportunity.strategy,\n        family=family,\n        direction=opportunity.direction,\n        confidence=opportunity.score,\n        score=opportunity.score,\n        raw_score=opportunity.score,\n        capped_contribution=0.0,\n        family_cap=cap,\n        thesis=opportunity.thesis,\n    )\n''',
    '''def _evidence(opportunity: Opportunity, cap: float = 0.0) -> SignalEvidence:\n    family = signal_family(opportunity.strategy)\n    detector_confidence = opportunity.strategy_confidence or opportunity.score\n    return SignalEvidence(\n        strategy=opportunity.strategy,\n        family=family,\n        direction=opportunity.direction,\n        confidence=detector_confidence,\n        score=detector_confidence,\n        raw_score=detector_confidence,\n        capped_contribution=0.0,\n        family_cap=cap,\n        thesis=opportunity.thesis,\n    )\n''',
)

# ---------------------------------------------------------------------------
# 2) Normalize the trend engine. Raw counts of higher highs/lows previously grew
#    with bar count and frequently saturated the score at 100. Also compute real
#    relative strength versus SPY rather than renaming the trend score.
# ---------------------------------------------------------------------------
trend = ROOT / "backend/app/domain/trend.py"
trend.write_text('''from itertools import pairwise\nfrom statistics import mean\n\nfrom app.domain.schemas import Bar, TrendScore\n\n\nclass TrendIntelligenceEngine:\n    def score(\n        self,\n        symbol: str,\n        bars_by_timeframe: dict[str, list[Bar]],\n        benchmark_by_timeframe: dict[str, list[Bar]] | None = None,\n    ) -> TrendScore:\n        timeframe_scores: dict[str, int] = {}\n        for timeframe, bars in bars_by_timeframe.items():\n            timeframe_scores[timeframe] = self._score_bars(bars)\n\n        aggregate = int(mean(timeframe_scores.values())) if timeframe_scores else 50\n        relative_strength = self._relative_strength(bars_by_timeframe, benchmark_by_timeframe or {})\n        regime_note = "bullish" if aggregate >= 65 else "bearish" if aggregate <= 40 else "mixed"\n        return TrendScore(\n            symbol=symbol,\n            score=max(0, min(100, aggregate)),\n            timeframe_scores=timeframe_scores,\n            relative_strength=relative_strength,\n            regime_note=regime_note,\n        )\n\n    def _score_bars(self, bars: list[Bar]) -> int:\n        if len(bars) < 3:\n            return 50\n        closes = [bar.close for bar in bars]\n        volumes = [bar.volume for bar in bars]\n        comparisons = max(1, len(bars) - 1)\n        slope = (closes[-1] / closes[0] - 1.0) if closes[0] else 0.0\n        slope_component = max(-20.0, min(20.0, slope / 0.03 * 20.0))\n\n        higher_high_ratio = sum(1 for prev, cur in pairwise(bars) if cur.high > prev.high) / comparisons\n        higher_low_ratio = sum(1 for prev, cur in pairwise(bars) if cur.low > prev.low) / comparisons\n        structure_component = ((higher_high_ratio + higher_low_ratio) / 2.0 - 0.5) * 30.0\n\n        up_ratio = sum(1 for prev, cur in pairwise(closes) if cur > prev) / comparisons\n        consistency_component = (up_ratio - 0.5) * 20.0\n        mean_close = mean(closes)\n        location_component = 6.0 if closes[-1] > mean_close else -6.0 if closes[-1] < mean_close else 0.0\n\n        previous_volume = mean(volumes[:-1]) if len(volumes) > 1 and volumes[:-1] else 0.0\n        volume_expansion = volumes[-1] / previous_volume if previous_volume else 1.0\n        volume_component = 0.0\n        if volume_expansion > 1.5:\n            volume_component = 6.0 if slope > 0 else -6.0 if slope < 0 else 0.0\n\n        score = 50.0 + slope_component + structure_component + consistency_component + location_component + volume_component\n        return max(0, min(100, round(score)))\n\n    def _relative_strength(\n        self,\n        bars_by_timeframe: dict[str, list[Bar]],\n        benchmark_by_timeframe: dict[str, list[Bar]],\n    ) -> float:\n        if not benchmark_by_timeframe:\n            return 0.0\n        for timeframe in ("15m", "5m", "1m", "1h"):\n            bars = bars_by_timeframe.get(timeframe) or []\n            benchmark = benchmark_by_timeframe.get(timeframe) or []\n            if len(bars) < 2 or len(benchmark) < 2:\n                continue\n            own_start = bars[0].close\n            bench_start = benchmark[0].close\n            if own_start <= 0 or bench_start <= 0:\n                continue\n            own_return = bars[-1].close / own_start - 1.0\n            benchmark_return = benchmark[-1].close / bench_start - 1.0\n            excess_return = own_return - benchmark_return\n            return round(max(-1.0, min(1.0, excess_return / 0.02)), 3)\n        return 0.0\n''')

# Scanner builds benchmark frames once and passes them to every symbol trend score.
scanner = ROOT / "backend/app/services/scanner.py"
text = scanner.read_text()
helper_anchor = '''def _apply_real_minute_volume_context(quote, bars):\n    if len(bars) < 2:\n        return\n    previous = bars[-21:-1]\n    if not previous:\n        return\n    average = sum(bar.volume for bar in previous) / len(previous)\n    if average <= 0:\n        return\n    quote.volume = max(1, int(bars[-1].volume))\n    quote.avg_volume = max(1, int(average))\n'''
helper_new = helper_anchor + '''\n\ndef _intraday_frames(bars):\n    frames = {\n        "1m": bars[-30:],\n        "5m": resample_bars(bars, 5)[-18:],\n        "15m": resample_bars(bars, 15)[-12:],\n        "1h": resample_bars(bars, 60)[-6:],\n    }\n    return {name: frame for name, frame in frames.items() if len(frame) >= 3}\n'''
if helper_anchor not in text:
    raise RuntimeError("scanner volume helper anchor missing")
text = text.replace(helper_anchor, helper_new, 1)
text = text.replace(
    '''        symbols = (await self.market_data.list_tradable_symbols())[:limit]\n        opportunities: list[Opportunity] = []\n        symbols_scanned = 0\n        for symbol in symbols:\n''',
    '''        symbols = (await self.market_data.list_tradable_symbols())[:limit]\n        benchmark_bars = await self.market_data.get_bars("SPY", timeframe="1Min", limit=180)\n        benchmark_frames = _intraday_frames(benchmark_bars) if len(benchmark_bars) >= 3 else {}\n        opportunities: list[Opportunity] = []\n        symbols_scanned = 0\n        for symbol in symbols:\n''',
    1,
)
old_frames = '''            bars_by_timeframe = {\n                "1m": bars[-30:],\n                "5m": resample_bars(bars, 5)[-18:],\n                "15m": resample_bars(bars, 15)[-12:],\n                "1h": resample_bars(bars, 60)[-6:],\n            }\n            bars_by_timeframe = {name: frame for name, frame in bars_by_timeframe.items() if len(frame) >= 3}\n            trend = self.trend_engine.score(symbol, bars_by_timeframe)\n'''
new_frames = '''            bars_by_timeframe = _intraday_frames(bars)\n            trend = self.trend_engine.score(\n                symbol,\n                bars_by_timeframe,\n                None if symbol == "SPY" else benchmark_frames,\n            )\n'''
if old_frames not in text:
    raise RuntimeError("scanner timeframe anchor missing")
scanner.write_text(text.replace(old_frames, new_frames, 1))

# ---------------------------------------------------------------------------
# 3) Make risk budgets internally coherent. A single ordinary Turbo trade can no
#    longer risk the same 7% as the entire daily hard-loss limit, and simultaneous
#    open stops share one portfolio risk budget.
# ---------------------------------------------------------------------------
replace(
    "backend/app/config.py",
    "    nancy_max_simultaneous_positions: int = 3\n",
    "    nancy_max_simultaneous_positions: int = 3\n"
    "    nancy_normal_risk_per_trade_pct: float = 0.015\n"
    "    nancy_turbo_risk_per_trade_pct: float = 0.025\n"
    "    nancy_high_conviction_risk_per_trade_pct: float = 0.05\n"
    "    nancy_max_open_risk_pct: float = 0.06\n",
)

risk = ROOT / "backend/app/domain/risk.py"
text = risk.read_text()
text = text.replace(
    '''        position_exposures = [abs(p.qty * p.market_price) for p in positions]\n        largest_position_exposure = max(position_exposures, default=0.0)\n        concentration = largest_position_exposure / equity if equity else 0\n''',
    '''        position_exposures = [abs(p.qty * p.market_price) for p in positions]\n        largest_position_exposure = max(position_exposures, default=0.0)\n        concentration = largest_position_exposure / equity if equity else 0\n        open_risk = self._open_risk_amount(positions)\n        open_risk_pct = open_risk / equity if equity else 0.0\n''',
    1,
)
text = text.replace(
    '''        if concentration >= self.settings.nancy_max_portfolio_exposure_pct:\n            score = max(score, 75)\n            blockers.append("Maximum portfolio exposure reached")\n''',
    '''        concentration_breach = any(\n            abs(position.qty * position.market_price) / equity\n            > (\n                self.settings.nancy_max_high_conviction_exposure_pct\n                if position.high_conviction\n                else self.settings.nancy_max_position_concentration_pct\n            )\n            for position in positions\n        )\n        if concentration_breach:\n            score = max(score, 75)\n            blockers.append("Position concentration limit exceeded")\n        if open_risk_pct >= self.settings.nancy_max_open_risk_pct:\n            score = max(score, 75)\n            blockers.append("Maximum open stop-risk budget reached")\n''',
    1,
)
text = text.replace(
    '''        base_risk_pct = 0.07 if self.settings.nancy_turbo_enabled else 0.02\n''',
    '''        base_risk_pct = (\n            self.settings.nancy_turbo_risk_per_trade_pct\n            if self.settings.nancy_turbo_enabled\n            else self.settings.nancy_normal_risk_per_trade_pct\n        )\n''',
    1,
)
text = text.replace(
    '''        if opportunity.high_conviction_candidate and self.settings.nancy_high_conviction_enabled:\n            base_risk_pct = min(0.25, base_risk_pct * 2)\n        planned_risk = equity * base_risk_pct\n        raw_position_value = planned_risk / stop_distance_pct if stop_distance_pct else 0.0\n''',
    '''        if opportunity.high_conviction_candidate and self.settings.nancy_high_conviction_enabled:\n            base_risk_pct = min(\n                self.settings.nancy_high_conviction_risk_per_trade_pct,\n                max(base_risk_pct, self.settings.nancy_high_conviction_risk_per_trade_pct),\n            )\n        base_planned_risk = equity * base_risk_pct\n        daily_risk_capacity = max(0.0, snapshot.daily_loss_remaining)\n        current_open_risk = self._open_risk_amount(positions)\n        remaining_open_risk = max(0.0, equity * self.settings.nancy_max_open_risk_pct - current_open_risk)\n        planned_risk = min(\n            base_planned_risk,\n            daily_risk_capacity * 0.5,\n            remaining_open_risk,\n        )\n        if planned_risk <= 0:\n            reasons.append("No remaining daily/open stop-risk capacity")\n        raw_position_value = planned_risk / stop_distance_pct if stop_distance_pct else 0.0\n''',
    1,
)
# Add helper before same-sector helper.
anchor = '''    def _same_sector_exposure_pct(\n        self,\n'''
helper = '''    def _open_risk_amount(self, positions: list[Position]) -> float:\n        total = 0.0\n        for position in positions:\n            if position.qty <= 0:\n                continue\n            if position.stop_price is not None and position.avg_entry_price > 0:\n                risk_per_share = abs(position.avg_entry_price - position.stop_price)\n            else:\n                risk_per_share = max(position.market_price * 0.025, 0.01)\n            total += abs(position.qty) * risk_per_share\n        return total\n\n'''
if anchor not in text:
    raise RuntimeError("risk helper anchor missing")
text = text.replace(anchor, helper + anchor, 1)
risk.write_text(text)

# Update frozen validation metadata to reflect actual risk budgets.
replace(
    "backend/app/domain/validation.py",
    '''            "position_sizing_rules": {\n                "turbo_risk_pct": 0.07,\n                "normal_risk_pct": 0.02,\n                "max_concentration_pct": self.settings.nancy_max_position_concentration_pct,\n                "max_high_conviction_exposure_pct": self.settings.nancy_max_high_conviction_exposure_pct,\n            },\n''',
    '''            "position_sizing_rules": {\n                "turbo_risk_pct": self.settings.nancy_turbo_risk_per_trade_pct,\n                "normal_risk_pct": self.settings.nancy_normal_risk_per_trade_pct,\n                "high_conviction_risk_pct": self.settings.nancy_high_conviction_risk_per_trade_pct,\n                "max_open_risk_pct": self.settings.nancy_max_open_risk_pct,\n                "max_concentration_pct": self.settings.nancy_max_position_concentration_pct,\n                "max_high_conviction_exposure_pct": self.settings.nancy_max_high_conviction_exposure_pct,\n            },\n''',
)

# Environment examples.
env = ROOT / ".env.example"
env_text = env.read_text()
for line in [
    "NANCY_NORMAL_RISK_PER_TRADE_PCT=0.015",
    "NANCY_TURBO_RISK_PER_TRADE_PCT=0.025",
    "NANCY_HIGH_CONVICTION_RISK_PER_TRADE_PCT=0.05",
    "NANCY_MAX_OPEN_RISK_PCT=0.06",
]:
    if line.split("=")[0] not in env_text:
        env_text += "\n" + line
if not env_text.endswith("\n"):
    env_text += "\n"
env.write_text(env_text)

# Documentation.
doc = ROOT / "docs/research-hardening-2026-08.md"
doc.write_text(doc.read_text() + '''\n## Signal-score and risk-budget integrity\n\n- Composite strategy evidence now uses the detector's raw confidence, not an Opportunity score that already includes trend/chart/execution. This removes a second layer of duplicated market evidence.\n- The trend score uses normalized slope, market structure, directional consistency, location and volume terms; higher-high/higher-low counts no longer grow without bound with the number of bars.\n- Relative-strength strategies now use actual point-in-time excess return versus SPY, normalized to a bounded score, rather than relabeling the absolute trend score.\n- Ordinary Turbo risk is capped at 2.5% planned stop risk per trade, normal risk at 1.5%, High Conviction at 5%, and all simultaneous positions share a 6% open-stop-risk budget. New risk is also limited to half of the remaining daily hard-loss capacity.\n- These risk settings are intentionally aggressive but internally below the 7% daily hard-loss threshold; they are safety budgets, not profitability guarantees.\n''')

# Tests.
test = ROOT / "tests/backend/test_signal_risk_integrity.py"
test.write_text('''from app.config import Settings\nfrom app.domain.composite import CompositeOpportunityEngine\nfrom app.domain.enums import InformationStatus, SignalDirection\nfrom app.domain.provenance import InformationProvenanceEngine\nfrom app.domain.risk import RiskManager\nfrom app.domain.schemas import (\n    AccountSnapshot,\n    Bar,\n    ChartSignal,\n    InformationProvenance,\n    Position,\n    Quote,\n    StrategySignal,\n    TrendScore,\n)\nfrom app.domain.scoring import OpportunityScorer\nfrom app.domain.trend import TrendIntelligenceEngine\n\n\ndef bars(start=100.0, drift=0.001, count=30):\n    result = []\n    price = start\n    from datetime import UTC, datetime, timedelta\n    now = datetime(2026, 8, 17, 13, 30, tzinfo=UTC)\n    for idx in range(count):\n        close = price * (1 + drift)\n        result.append(Bar(symbol="X", timestamp=now + timedelta(minutes=idx), open=price, high=max(price, close) * 1.001, low=min(price, close) * 0.999, close=close, volume=1000 + idx * 10))\n        price = close\n    return result\n\n\ndef test_trend_score_does_not_saturate_from_bar_count_alone():\n    engine = TrendIntelligenceEngine()\n    short = engine._score_bars(bars(count=10))\n    long = engine._score_bars(bars(count=60))\n    assert 50 < short < 100\n    assert 50 < long < 100\n\n\ndef test_relative_strength_is_excess_return_vs_benchmark():\n    engine = TrendIntelligenceEngine()\n    own = {"1m": bars(drift=0.001)}\n    benchmark = {"1m": bars(drift=0.0002)}\n    result = engine.score("X", own, benchmark)\n    assert result.relative_strength > 0\n    weaker = engine.score("X", {"1m": bars(drift=0.0)}, benchmark)\n    assert weaker.relative_strength < 0\n\n\ndef test_composite_evidence_uses_raw_strategy_confidence_not_blended_score():\n    scorer = OpportunityScorer(InformationProvenanceEngine())\n    trend = TrendScore(symbol="X", score=90, timeframe_scores={"1m": 90})\n    chart = ChartSignal(symbol="X", confirmation="STRONG", patterns=["vwap_reclaim_or_hold"], score=90)\n    quote = Quote(symbol="X", bid=100, ask=100.05, last=100.02, volume=2000, avg_volume=1000)\n    signal = StrategySignal(symbol="X", direction=SignalDirection.LONG, confidence=68, strategy="momentum", thesis="test")\n    opportunity = scorer.score(signal, trend, chart, quote, InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9), 10)\n    assert opportunity.score != 68\n    composite = CompositeOpportunityEngine().aggregate([opportunity])[0][0]\n    assert composite.raw_strategy_signals[0].raw_score == 68\n\n\ndef test_open_stop_risk_budget_limits_new_trade():\n    settings = Settings(nancy_turbo_enabled=True, nancy_max_open_risk_pct=0.06)\n    manager = RiskManager(settings)\n    existing = Position(symbol="AAPL", qty=20, avg_entry_price=100, market_price=100, stop_price=95)\n    account = AccountSnapshot(equity=2000, cash=1000, buying_power=1000)\n    # Existing stop risk is $100 (5% of equity), leaving only $20 under a 6% budget.\n    from app.domain.schemas import Opportunity\n    opp = Opportunity(\n        symbol="MSFT", direction=SignalDirection.LONG, score=90, trend_score=80, chart_score=80,\n        catalyst_score=0, execution_score=90, risk_meter=10, strategy="breakout", thesis="test",\n        quote=Quote(symbol="MSFT", bid=100, ask=100.05, last=100.02, volume=2000, avg_volume=1000),\n        provenance=InformationProvenance(source="test", public_status=InformationStatus.PUBLIC, reliability=0.9),\n    )\n    approval = manager.approve_trade(account, [existing], opp, 0.02)\n    assert approval.approved\n    assert approval.planned_risk <= 20.01\n    assert approval.max_position_value <= 1000.01\n''')

# Remove one-time patch machinery.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/apply-signal-risk-integrity.yml"
if workflow.exists():
    workflow.unlink()

print("signal and risk integrity hardening applied")
