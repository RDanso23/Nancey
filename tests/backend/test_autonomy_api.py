import pytest
from app.main import app
from httpx import ASGITransport, AsyncClient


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
