from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.provenance import InformationProvenanceEngine
from app.domain.risk import RiskManager
from app.domain.schemas import (
    AccountSnapshot,
    Bar,
    ChartSignal,
    InformationProvenance,
    Opportunity,
    Position,
    Quote,
    StrategySignal,
    TrendScore,
)
from app.domain.scoring import OpportunityScorer
from app.domain.trend import TrendIntelligenceEngine


def bars(start: float = 100.0, total_return: float = 0.005, count: int = 30):
    result = []
    price = start
    drift = (1.0 + total_return) ** (1.0 / max(1, count - 1)) - 1.0
    now = datetime(2026, 8, 17, 13, 30, tzinfo=UTC)
    for idx in range(count):
        close = price * (1 + drift)
        result.append(
            Bar(
                symbol="X",
                timestamp=now + timedelta(minutes=idx),
                open=price,
                high=max(price, close) * 1.001,
                low=min(price, close) * 0.999,
                close=close,
                volume=1000 + idx * 10,
            )
        )
        price = close
    return result


def public_provenance() -> InformationProvenance:
    return InformationProvenance(
        source="test",
        public_status=InformationStatus.PUBLIC,
        reliability=0.9,
    )


def test_trend_score_does_not_saturate_from_bar_count_alone():
    engine = TrendIntelligenceEngine()
    short = engine._score_bars(bars(count=10))
    long = engine._score_bars(bars(count=60))
    assert 50 < short < 100
    assert 50 < long < 100
    assert abs(short - long) <= 10


def test_relative_strength_is_excess_return_vs_spy_benchmark():
    engine = TrendIntelligenceEngine()
    own = {"1m": bars(total_return=0.03)}
    benchmark = {"1m": bars(total_return=0.01)}
    stronger = engine.score("X", own, benchmark)
    assert stronger.relative_strength > 0

    weaker = engine.score(
        "X",
        {"1m": bars(total_return=0.0)},
        benchmark,
    )
    assert weaker.relative_strength < 0


def test_raw_opportunity_score_is_detector_confidence_not_blended_quality():
    scorer = OpportunityScorer(InformationProvenanceEngine())
    trend = TrendScore(
        symbol="X",
        score=90,
        timeframe_scores={"1m": 90},
        relative_strength=0.5,
        regime_note="bullish",
    )
    chart = ChartSignal(
        symbol="X",
        confirmation="STRONG",
        patterns=["vwap_reclaim_or_hold"],
        score=90,
    )
    quote = Quote(
        symbol="X",
        bid=100,
        ask=100.05,
        last=100.02,
        volume=2000,
        avg_volume=1000,
    )
    signal = StrategySignal(
        symbol="X",
        direction=SignalDirection.LONG,
        confidence=68,
        strategy="momentum",
        thesis="test",
    )
    opportunity = scorer.score(
        signal,
        trend,
        chart,
        quote,
        public_provenance(),
        10,
    )
    assert opportunity.score == 68


def test_open_stop_risk_budget_limits_new_trade():
    settings = Settings(nancy_turbo_enabled=True, nancy_max_open_risk_pct=0.06)
    manager = RiskManager(settings)
    existing = Position(
        symbol="NVDA",
        qty=5,
        avg_entry_price=100,
        market_price=100,
        stop_price=80,
    )
    account = AccountSnapshot(equity=2000, cash=1500, buying_power=1500)
    opportunity = Opportunity(
        symbol="MSFT",
        direction=SignalDirection.LONG,
        score=90,
        trend_score=80,
        chart_score=80,
        catalyst_score=0,
        execution_score=90,
        risk_meter=10,
        strategy="breakout",
        thesis="test",
        quote=Quote(
            symbol="MSFT",
            bid=100,
            ask=100.05,
            last=100.02,
            volume=2000,
            avg_volume=1000,
        ),
        provenance=public_provenance(),
    )
    approval = manager.approve_trade(
        account,
        [existing],
        opportunity,
        0.02,
    )
    # Existing stop risk is $100 (5%); the portfolio open-risk cap is $120 (6%).
    assert approval.approved
    assert approval.planned_risk <= 20.01
    assert approval.max_position_value <= 1000.01


def test_total_portfolio_exposure_is_separate_from_position_concentration():
    manager = RiskManager(Settings())
    account = AccountSnapshot(equity=2000, cash=100, buying_power=100)
    positions = [
        Position(symbol="AAPL", qty=7, avg_entry_price=100, market_price=100, stop_price=98),
        Position(symbol="NVDA", qty=6, avg_entry_price=100, market_price=100, stop_price=98),
        Position(symbol="META", qty=6, avg_entry_price=100, market_price=100, stop_price=98),
    ]
    snapshot = manager.snapshot(account, positions)
    assert "Maximum portfolio exposure reached" in snapshot.blockers
