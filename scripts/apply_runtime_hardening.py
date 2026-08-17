from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


RUNTIME = "backend/app/services/trading_engine.py"
BROKER = "backend/app/adapters/broker/paper.py"

replace_once(
    RUNTIME,
    '''    async def health_checks(self) -> list[HealthCheck]:\n        paper_status = await self.paper_session.get_status()\n        replay_status = await self.replay_session.get_status()\n        checks = [\n            HealthCheck(name="api", ok=True, detail="FastAPI process responding"),\n            HealthCheck(name="trading_engine", ok=self.engine_state != EngineState.HALTED, detail=self.engine_state),\n            HealthCheck(name="broker", ok=True, detail="Paper broker active"),\n            HealthCheck(name="market_feed", ok=True, detail=(await self.market_data.capability()).message),\n            HealthCheck(name="risk_engine", ok=True, detail="Risk limits configured"),\n            HealthCheck(name="paper_session", ok=paper_status.state.value != "halted", detail=paper_status.state.value),\n            HealthCheck(name="replay_practice", ok=replay_status.state != ReplaySessionState.HALTED, detail=replay_status.state.value),\n            HealthCheck(name="live_gate", ok=not self.settings.nancy_live_trading_enabled, detail="Live mode disabled"),\n        ]\n''',
    '''    async def health_checks(self) -> list[HealthCheck]:\n        paper_status = await self.paper_session.get_status()\n        replay_status = await self.replay_session.get_status()\n        try:\n            real_feed_selected = (\n                self.market_data_mode == MarketDataMode.FULL_MARKET\n                or self.settings.nancy_paper_market_data_source == "alpaca"\n            )\n            market_capability = (\n                await self.market_data.entitlement_test()\n                if real_feed_selected\n                else await self.market_data.capability()\n            )\n            market_feed_ok = market_capability.status_label in {"Active", "Demo"}\n            market_feed_detail = market_capability.message\n        except Exception as exc:\n            market_feed_ok = False\n            market_feed_detail = f"Market feed health check failed closed: {exc.__class__.__name__}"\n        checks = [\n            HealthCheck(name="api", ok=True, detail="FastAPI process responding"),\n            HealthCheck(name="trading_engine", ok=self.engine_state != EngineState.HALTED, detail=self.engine_state),\n            HealthCheck(name="broker", ok=True, detail="Paper broker active"),\n            HealthCheck(name="market_feed", ok=market_feed_ok, detail=market_feed_detail),\n            HealthCheck(name="risk_engine", ok=True, detail="Risk limits configured"),\n            HealthCheck(name="paper_session", ok=paper_status.state.value != "halted", detail=paper_status.state.value),\n            HealthCheck(name="replay_practice", ok=replay_status.state != ReplaySessionState.HALTED, detail=replay_status.state.value),\n            HealthCheck(name="live_gate", ok=not self.settings.nancy_live_trading_enabled, detail="Live mode disabled"),\n        ]\n''',
)

replace_once(
    RUNTIME,
    '''        if capability.full_consolidated_equities and capability.real_time_options:\n            self.market_data_mode = MarketDataMode.FULL_MARKET\n''',
    '''        if capability.full_consolidated_equities:\n            self.market_data_mode = MarketDataMode.FULL_MARKET\n''',
)

replace_once(
    BROKER,
    '''from datetime import UTC, datetime\n''',
    '''from datetime import UTC, datetime\nfrom zoneinfo import ZoneInfo\n''',
)
replace_once(
    BROKER,
    '''    def _period_keys(self, value: datetime) -> dict[str, str]:\n        local_date = value.date()\n''',
    '''    def _period_keys(self, value: datetime) -> dict[str, str]:\n        market_time = value if value.tzinfo is not None else value.replace(tzinfo=UTC)\n        local_date = market_time.astimezone(ZoneInfo("America/New_York")).date()\n''',
)

print("Applied runtime health, full-market, and market-time period hardening.")
