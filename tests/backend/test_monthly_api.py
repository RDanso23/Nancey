import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app
from app.services.alpha_runtime import install_alpha_runtime
from app.services.trading_engine import get_runtime


@pytest.mark.asyncio
async def test_monthly_api_preflight_report_persistence_and_account_isolation():
    runtime = get_runtime(get_settings())
    await install_alpha_runtime(runtime, runtime.settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = (await client.get("/api/account")).json()
        counters = (await client.get("/api/paper-session/status")).json()
        assert (await client.get("/api/monthly-replay/export")).status_code == 404
        preflight = await client.post("/api/monthly-replay/preflight", json={"month": "2026-09"})
        assert preflight.status_code == 200 and not preflight.json()["ready"]
        result = await client.post("/api/monthly-replay/start", json={"month": "2026-09", "starting_balance": 2000, "scenario": "all"})
        assert result.status_code == 200 and result.json()["state"] == "INCOMPLETE"
        assert result.json()["broker_orders_transmitted"] == 0
        exported = (await client.get("/api/monthly-replay/export")).json()
        assert exported["freeze"]["settings_hash"]
        assert all(s["net_pnl"] is None for s in exported["scenarios"].values())
        assert (await client.get("/api/account")).json()["cash"] == before["cash"]
        assert (await client.get("/api/paper-session/status")).json()["trades_today"] == counters["trades_today"]
        assert (await client.get("/api/orders")).json() == []
        assert (await client.get("/api/replay/journal")).json() == []
        assert (await client.get("/api/journal")).json() == []
        assert (await client.get("/api/monthly-replay/export?format=csv")).text.startswith("scenario,sequence,symbol")
        assert (await client.post("/api/monthly-replay/control/resume")).status_code == 409
        assert (await client.post("/api/autonomy/mode", json={"mode": "live_auto"})).status_code == 409
        invalid = await client.post("/api/monthly-replay/start", json={"month": "2026-13"})
        assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_single_session_api_serializes_date_and_rejects_holidays():
    runtime = get_runtime(get_settings())
    await install_alpha_runtime(runtime, runtime.settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post("/api/monthly-replay/start", json={"month": "2026-09", "session_date": "2026-09-01", "validation_category": "RETROSPECTIVE"})
        assert result.status_code == 200
        assert result.json()["request"]["session_date"] == "2026-09-01"
        assert len(result.json()["sessions"]) == 1
        assert result.json()["state"] == "INCOMPLETE"
        for day in ("2026-09-07", "2026-08-31"):
            preflight = await client.post("/api/monthly-replay/preflight", json={"month": "2026-09", "session_date": day})
            assert preflight.status_code == 409
