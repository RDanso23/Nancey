import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.api.routes import router, runtime_dep
from app.config import Settings, get_settings
from app.domain.schemas import HealthCheck
from app.main import app

OPERATOR_TOKEN = "test-operator-8dde60c72cde9156f291f6f056e23447"
PROTECTED_ROUTES = [
    (next(iter(route.methods)), route.path)
    for route in [*app.routes, *router.routes]
    if isinstance(route, APIRoute) and route.path.startswith("/api/")
]


@pytest.fixture
def token_protected_api():
    settings = Settings(_env_file=None, nancy_api_token=OPERATOR_TOKEN)
    previous = dict(app.dependency_overrides)

    async def configured_settings():
        return settings

    app.dependency_overrides[get_settings] = configured_settings
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), PROTECTED_ROUTES)
async def test_all_application_routes_require_operator_token(token_protected_api, method, path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(method, path, json={} if method == "POST" else None)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
@pytest.mark.parametrize("authorization", ["Bearer wrong-token", "Basic password", "Bearer"])
async def test_invalid_operator_credentials_are_rejected(token_protected_api, authorization):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/realtime/status", headers={"Authorization": authorization})

    assert response.status_code == 401
    assert OPERATOR_TOKEN not in response.text


@pytest.mark.asyncio
async def test_valid_token_reaches_main_and_router_routes(token_protected_api):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = [
            await client.get(path, headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"})
            for path in ("/api/realtime/status", "/api/account")
        ]

    assert all(response.status_code == 200 for response in responses)


@pytest.mark.asyncio
async def test_health_and_cors_preflight_do_not_require_operator_token(token_protected_api):
    class HealthyRuntime:
        async def health_checks(self):
            return [HealthCheck(name="api", ok=True, detail="available")]

    async def healthy_runtime():
        return HealthyRuntime()

    app.dependency_overrides[runtime_dep] = healthy_runtime
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        health = await client.get("/health")
        preflight = await client.options(
            "/api/realtime/turbo",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

    assert health.status_code == 200
    assert health.json() == {"ok": True}
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:3000"


@pytest.mark.asyncio
async def test_unhealthy_probe_returns_503_without_exposing_internal_details(token_protected_api):
    class UnhealthyRuntime:
        async def health_checks(self):
            return [HealthCheck(name="broker", ok=False, detail="internal reconciliation detail")]

    async def unhealthy_runtime():
        return UnhealthyRuntime()

    app.dependency_overrides[runtime_dep] = unhealthy_runtime
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        health = await client.get("/health")

    assert health.status_code == 503
    assert health.json() == {"ok": False}


@pytest.mark.parametrize("environment", ["production", "PRODUCTION", "prod"])
@pytest.mark.parametrize("token", [None, "", "change-me-before-live", "x" * 40])
def test_production_rejects_missing_or_placeholder_token(environment, token):
    with pytest.raises(ValidationError, match="NANCY_API_TOKEN"):
        Settings(_env_file=None, nancy_env=environment, nancy_api_token=token)


def test_production_accepts_generated_token_without_exposing_it():
    settings = Settings(_env_file=None, nancy_env="production", nancy_api_token=OPERATOR_TOKEN)

    assert settings.nancy_api_token.get_secret_value() == OPERATOR_TOKEN
    assert OPERATOR_TOKEN not in settings.model_dump_json()
    assert Settings(_env_file=None, nancy_env="development").nancy_api_token is None


@pytest.mark.asyncio
@pytest.mark.parametrize("balance", [0, -1])
async def test_paper_validation_reset_rejects_non_positive_balance(token_protected_api, balance):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/validation/paper/start",
            json={"starting_balance": balance},
            headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"},
        )

    assert response.status_code == 422
