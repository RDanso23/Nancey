import asyncio
from datetime import UTC, datetime

import pytest

from app.config import Settings
from app.domain.chart import ChartIntelligenceEngine
from app.domain.composite import CompositeOpportunityEngine
from app.domain.enums import InformationStatus, SignalDirection
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import (
    AccountSnapshot,
    InformationProvenance,
    Opportunity,
    Position,
    Quote,
)
from app.domain.scoring import OpportunityScorer
from app.domain.strategies import StrategyRegistry
from app.domain.trend import TrendIntelligenceEngine
from app.services.scanner import MarketScanner


class SymbolProvider:
    def __init__(self, symbols):
        self.symbols = list(symbols)

    async def list_tradable_symbols(self):
        return list(self.symbols)


def raw_opportunity(symbol: str) -> Opportunity:
    now = datetime.now(tz=UTC)
    return Opportunity(
        symbol=symbol,
        direction=SignalDirection.LONG,
        score=92,
        trend_score=90,
        chart_score=88,
        catalyst_score=0,
        execution_score=90,
        risk_meter=15,
        high_conviction_candidate=False,
        strategy="momentum",
        thesis="scanner observability test",
        quote=Quote(
            symbol=symbol,
            bid=99.9,
            ask=100.1,
            last=100.0,
            volume=500_000,
            avg_volume=250_000,
            timestamp=now,
        ),
        provenance=InformationProvenance(
            source="test",
            public_status=InformationStatus.PUBLIC,
            verification_status="test",
            reliability=1.0,
        ),
        created_at=now,
        bar_data_timestamp=now,
    )


def scanner(provider, *, timeout: float = 0.01) -> MarketScanner:
    settings = Settings(nancy_profit_objective_enabled=False)
    return MarketScanner(
        market_data=provider,
        strategies=StrategyRegistry(),
        trend_engine=TrendIntelligenceEngine(),
        chart_engine=ChartIntelligenceEngine(),
        scorer=OpportunityScorer(InformationProvenanceEngine()),
        composite_engine=CompositeOpportunityEngine(
            freshness_thresholds=settings.freshness_thresholds_seconds,
            family_caps=settings.signal_family_caps,
        ),
        max_concurrency=3,
        symbol_timeout_seconds=timeout,
        settings=settings,
    )


@pytest.mark.asyncio
async def test_scan_raw_isolates_timeout_and_exception_with_safe_telemetry(monkeypatch):
    subject = scanner(SymbolProvider(["GOOD", "SLOW", "BAD"]), timeout=0.01)

    async def analyze(symbol, risk_meter, quote=None):
        del risk_meter, quote
        if symbol == "SLOW":
            await asyncio.sleep(0.05)
            return []
        if symbol == "BAD":
            raise ValueError("provider payload must not be copied into telemetry")
        return [raw_opportunity(symbol)]

    monkeypatch.setattr(subject, "_analyze_symbol", analyze)

    raw, scanned = await subject.scan_raw(
        AccountSnapshot(),
        [],
        risk_meter=10,
        limit=3,
    )

    assert scanned == 3
    assert [item.symbol for item in raw] == ["GOOD"]
    assert subject.last_scan_timeouts == ["SLOW"]
    assert subject.last_scan_failures == ["BAD:ValueError"]
    assert all("payload" not in item for item in subject.last_scan_failures)


@pytest.mark.asyncio
async def test_scan_snapshot_preserves_created_composite_count_before_quality_filter(monkeypatch):
    subject = scanner(SymbolProvider(["AAA", "BBB"]), timeout=0.05)

    async def analyze(symbol, risk_meter, quote=None):
        del risk_meter, quote
        return [raw_opportunity(symbol)]

    monkeypatch.setattr(subject, "_analyze_symbol", analyze)
    monkeypatch.setattr(subject, "_profit_quality_pass", lambda opportunity: False)

    snapshot = await subject.scan_snapshot(
        AccountSnapshot(),
        [],
        risk_meter=10,
        limit=2,
    )

    assert subject.last_composites_created == 2
    assert snapshot.metrics.raw_strategy_signals == 2
    assert snapshot.metrics.qualified_symbols == 0
    assert snapshot.opportunities == []


@pytest.mark.asyncio
async def test_scan_observability_resets_each_scan(monkeypatch):
    provider = SymbolProvider(["BAD"])
    subject = scanner(provider, timeout=0.05)

    async def bad(symbol, risk_meter, quote=None):
        del symbol, risk_meter, quote
        raise RuntimeError("first scan")

    monkeypatch.setattr(subject, "_analyze_symbol", bad)
    await subject.scan_raw(AccountSnapshot(), [], risk_meter=10, limit=1)
    assert subject.last_scan_failures == ["BAD:RuntimeError"]

    provider.symbols = ["GOOD"]

    async def good(symbol, risk_meter, quote=None):
        del risk_meter, quote
        return [raw_opportunity(symbol)]

    monkeypatch.setattr(subject, "_analyze_symbol", good)
    raw, _ = await subject.scan_raw(AccountSnapshot(), [], risk_meter=10, limit=1)

    assert [item.symbol for item in raw] == ["GOOD"]
    assert subject.last_scan_failures == []
    assert subject.last_scan_timeouts == []
