import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_schedule_persistence_and_live_modes_locked():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/autonomy/schedule",
            json={"enabled": True, "start_time": "09:45", "end_time": "15:30"},
        )
        assert response.status_code == 200
        assert response.json()["schedule"]["timezone"] == "America/New_York"
        assert response.json()["mode"] == "paper_auto"
        events = (await client.get("/api/autonomy/events")).json()
        assert events and events[0]["timestamp"].endswith("+00:00")
        for mode in ["live_manual", "live_auto"]:
            result = await client.post("/api/autonomy/mode", json={"mode": mode})
            assert result.status_code == 409
        invalid = await client.put(
            "/api/autonomy/schedule", json={"start_time": "16:00", "end_time": "09:30"}
        )
        assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_startup_failure_always_shuts_down_execution(monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    main = import_module("app.main")
    stopped = []
    async def initialize():
        raise RuntimeError("Startup failed after scheduler initialization")
    async def shutdown():
        stopped.append(True)
    async def install(*args):
        return None
    runtime = SimpleNamespace(initialize=initialize, autonomy=SimpleNamespace(shutdown=shutdown))
    test_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(main, "engine", test_engine)
    monkeypatch.setattr(main, "get_runtime", lambda settings: runtime)
    monkeypatch.setattr(main, "install_alpha_runtime", install)
    with pytest.raises(RuntimeError, match="Startup failed"):
        async with main.runtime_lifespan(main.app):
            pytest.fail("Failed initialization must not serve requests")
    assert stopped == [True]
    await test_engine.dispose()
