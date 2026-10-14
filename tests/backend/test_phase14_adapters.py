from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from test_historical_evidence import OPEN, cache_fixture

from app.adapters.market_data.monthly import HistoricalDataUnavailable, MonthlyTapeProvider
from app.adapters.market_data.research import ResearchTape, research_trade_index
from app.config import Settings
from app.domain.research import ResearchRequest
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.research_backtest import ResearchBacktest
from app.services.research_features import reconstruct_session


@pytest.mark.asyncio
async def test_research_asof_latency_closed_bars_raw_codes_and_cache_reuse(tmp_path, monkeypatch):
    settings, ingestor, directory, _ = await cache_fixture(tmp_path)
    request = ResearchRequest(volume_approximation="NONE", allow_final_rest_warmup=True, bar_publication_delay_ms=500, data_delivery_delay_ms=100)
    source = MonthlyTapeProvider.load(settings, directory, OPEN)
    output = tmp_path/"features"
    features = reconstruct_session(settings, ingestor, directory, date(2026, 9, 1), "SPY", output, tape=source)
    query = ingestor.query("SPY", "trades", OPEN, OPEN+timedelta(hours=6, minutes=30), "sip")
    prints = research_trade_index(ingestor, query, output)
    assert prints["eligible"] == 5 and prints["records"] == 7
    artifacts = {("2026-09-01", "SPY"): {"date": "2026-09-01", "directory": str(output), "prints": prints, "features": features}}
    tape = ResearchTape(source, request, artifacts, OPEN)
    assert tape.latest("SPY", "quote") is None
    tape.set_clock(OPEN+timedelta(milliseconds=100))
    assert tape.latest("SPY", "quote") is not None
    tape.set_clock(OPEN+timedelta(minutes=1, milliseconds=499))
    with pytest.raises(HistoricalDataUnavailable, match="NO_CLOSED"):
        await tape.get_bars("SPY")
    tape.set_clock(OPEN+timedelta(minutes=1, milliseconds=500))
    assert (await tape.get_bars("SPY"))[-1].close == 101
    assert tape.latest("SPY", "trade", eligible=True).payload["raw_conditions"] == [" "]
    assert tape.halted("SPY") and not tape.execution_reference_ready
    def forbid(*args, **kwargs):
        raise AssertionError("Cached print index reread/rebuilt")
    monkeypatch.setattr("app.adapters.market_data.research.raw_records", forbid)
    assert research_trade_index(ingestor, query, output)["cache_reused"]


@pytest.mark.asyncio
async def test_declared_feed_missing_universe_and_market_calendar(tmp_path):
    settings = Settings(_env_file=None, nancy_monthly_archive_dir=str(tmp_path))
    service = ResearchBacktest(SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings)), tmp_path)
    first = service._sessions(ResearchRequest(month="2026-03", session_date=date(2026, 3, 6)))[0]
    second = service._sessions(ResearchRequest(month="2026-03", session_date=date(2026, 3, 9)))[0]
    assert first["open"].hour == 14 and second["open"].hour == 13
    early = service._sessions(ResearchRequest(month="2026-11", session_date=date(2026, 11, 27)))[0]
    assert (early["close"]-early["open"]).total_seconds() == 210*60
    result = await service.preflight(ResearchRequest(universe_mode="POINT_IN_TIME"))
    assert "POINT_IN_TIME_RESEARCH_UNIVERSE_UNAVAILABLE" in result["blockers"]
    assert result["freeze"]["production_feed"] == "IEX" and result["freeze"]["research_feed"] == "SIP"
    assert not result["freeze"]["production_feed_parity"] and not result["ready"]
