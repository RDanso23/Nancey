from datetime import UTC, datetime, timedelta

from app.adapters.market_data.evidence import PublicEvidenceEngine, PublicMarketEvidence
from app.config import Settings


class ClockProvider:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def current_time(self) -> datetime:
        return self.now


def test_news_scoring_ignores_future_articles_and_uses_visible_material_news():
    now = datetime(2026, 8, 17, 14, 30, tzinfo=UTC)
    engine = PublicEvidenceEngine(Settings(), ClockProvider(now))
    evidence = PublicMarketEvidence(symbol="NVDA", as_of=now)
    news = [
        {
            "created_at": (now - timedelta(minutes=5)).isoformat(),
            "headline": "NVDA raises guidance after record revenue",
            "summary": "Company raises guidance.",
            "symbols": ["NVDA"],
            "source": "test-public",
        },
        {
            "created_at": (now + timedelta(minutes=1)).isoformat(),
            "headline": "NVDA cuts guidance",
            "summary": "This future article must never affect the simulated decision.",
            "symbols": ["NVDA"],
            "source": "test-public",
        },
    ]

    engine._score_news(evidence, news, now)

    assert evidence.news_verified is True
    assert evidence.news_score > 0
    assert evidence.catalyst_score > 0
    assert len(evidence.items) == 1
    assert evidence.items[0].timestamp <= now
    assert evidence.items[0].direction == 1
