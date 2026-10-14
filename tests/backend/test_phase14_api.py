import copy

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from test_phase14_forward import make_runtime

from app.api.routes import runtime_dep
from app.main import app


@pytest.mark.asyncio
@pytest.mark.parametrize("host,headers,allowed", [("127.0.0.1", {}, True), ("192.168.1.20", {}, False), ("127.0.0.1", {"X-Forwarded-For": "127.0.0.1"}, False), ("127.0.0.1", {"Origin": "https://untrusted.example"}, False)])
async def test_sensitive_endpoints_do_not_trust_proxy_or_spoofed_local_headers(tmp_path, host, headers, allowed):
    runtime = make_runtime(tmp_path)
    app.dependency_overrides[runtime_dep] = lambda: runtime
    try:
        async with AsyncClient(transport=ASGITransport(app=app, client=(host, 1000)), base_url="http://127.0.0.1:8000") as client:
            response = await client.get("/api/phase14/research/status", headers=headers)
        assert response.status_code == (200 if allowed else 403)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_bearer_authorization_record_controls_exports_and_no_trading(tmp_path):
    runtime = make_runtime(tmp_path)
    runtime.settings.nancy_phase14_control_token = SecretStr("fixture-control")
    before = copy.deepcopy(runtime.broker.snapshot_state())
    app.dependency_overrides[runtime_dep] = lambda: runtime
    try:
        async with AsyncClient(transport=ASGITransport(app=app, client=("192.168.1.20", 1000)), base_url="http://remote") as client:
            assert (await client.post("/api/phase14/forward/start", json={})).status_code == 403
            client.headers["Authorization"] = "Bearer fixture-control"
            started = await client.post("/api/phase14/forward/start", json={"mode": "OBSERVATION_ONLY"})
            assert started.status_code == 200 and started.json()["state"] == "RECORDING"
            assert (await client.post("/api/phase14/forward/stop")).status_code == 200
            exported = await client.get("/api/phase14/forward/export")
            assert exported.status_code == 200 and not exported.json()["raw_payloads_included"]
            assert exported.json()["integrity"]["integrity"] == "VERIFIED"
            assert "fixture-control" not in exported.text and '"settings"' not in exported.text
        assert runtime.broker.snapshot_state() == before
    finally:
        app.dependency_overrides.clear()
        if getattr(runtime, "forward_recorder", None):
            await runtime.forward_recorder.shutdown()
