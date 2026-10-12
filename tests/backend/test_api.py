import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_api_database_survives_connection_replacement():
    from app.persistence import journal

    repository = journal.JournalRepository()
    created = await repository.create_session(2000)
    async with journal.SessionLocal.kw["bind"].connect() as connection:
        await connection.invalidate()
    restored = await repository.latest_session()
    assert restored is not None
    assert restored.session_id == created.session_id
    assert restored.starting_equity == 2000


@pytest.mark.asyncio
async def test_status_and_live_gate_api():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        status = await client.get("/api/status")
        live_gate = await client.get("/api/live/gate")

    assert status.status_code == 200
    assert status.json()["trading_mode"] == "paper"
    assert live_gate.status_code == 200
    assert live_gate.json()["eligible"] is False


@pytest.mark.asyncio
async def test_emergency_exit_requires_typed_confirmation():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/trading/emergency-stop",
            json={"exit_positions": True, "typed_confirmation": "wrong"},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_halt_can_be_resumed_by_user():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        halted = await client.post("/api/trading/emergency-stop", json={"exit_positions": False})
        resumed = await client.post("/api/trading/resume")

    assert halted.status_code == 200
    assert resumed.status_code == 200
    assert resumed.json()["engine_state"] == "ready"


@pytest.mark.asyncio
async def test_reduce_risk_action_adds_blocker():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/trading/reduce-risk")

    assert response.status_code == 200
    assert response.json()["action"] == "risk_reduced"
    assert "User risk reduction active" in response.json()["risk"]["blockers"]


@pytest.mark.asyncio
async def test_replay_api_weekend_is_separate_completed_mode():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        started = await client.post(
            "/api/replay/start",
            json={"replay_date": "2026-08-15", "starting_balance": 2000, "speed": "1x"},
        )
        status = await client.get("/api/replay/status")

    assert started.status_code == 200
    assert status.status_code == 200
    assert status.json()["mode"] == "replay_practice"
    assert status.json()["state"] == "completed"
    assert status.json()["trades_today"] == 0


@pytest.mark.asyncio
async def test_validation_api_records_blind_run_without_unlocking_live():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.post(
            "/api/validation/historical/run",
            json={
                "start_date": "2026-03-09",
                "end_date": "2026-03-09",
                "starting_balance": 2000,
                "official": True,
                "partition": "OUT_OF_SAMPLE",
                "mode": "blind_historical",
                "data_mode": "basic",
                "tick_minutes": 60,
                "max_sessions": 1,
            },
        )
        latest = await client.get("/api/validation/runs/latest")
        readiness = await client.get("/api/validation/live-readiness")

    assert result.status_code == 200
    payload = result.json()
    assert payload["mode"] == "blind_historical"
    assert payload["validation_config_id"]
    assert payload["status"] == "OFFICIAL_VALIDATION_INVALID"
    assert payload["data_quality"]["real_historical_data"] is False
    assert latest.status_code == 200
    assert latest.json()["run_id"] == payload["run_id"]
    assert readiness.status_code == 200
    assert readiness.json()["status"] != "LIVE VALIDATION READY"
    assert readiness.json()["live_gate_still_required"] is True
