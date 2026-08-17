import secrets
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.config import get_settings
from app.persistence.database import engine
from app.persistence.models import Base
from app.services.trading_engine import get_runtime

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.nancy_env.lower() != "development" and not settings.nancy_control_api_key:
        raise RuntimeError("NANCY_CONTROL_API_KEY is required outside development")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    runtime = get_runtime(settings)
    await runtime.initialize()
    logger.info("nancy_runtime_started", mode=runtime.trading_mode, market_data=runtime.market_data_mode)
    yield
    logger.info("nancy_runtime_stopped")


app = FastAPI(
    title="Full Nancy API",
    description="Adaptive AI trading platform API. Defaults to paper trading and basic data.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def protect_control_plane(request: Request, call_next):
    settings = get_settings()
    is_mutation = request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
    is_control_api = request.url.path.startswith("/api/")
    configured_key = settings.nancy_control_api_key
    auth_required = settings.nancy_env.lower() != "development" or configured_key is not None
    if is_mutation and is_control_api and auth_required:
        if configured_key is None:
            return JSONResponse(status_code=503, content={"detail": "Control API authentication is not configured"})
        supplied = request.headers.get("X-Nancy-Control-Key", "")
        expected = configured_key.get_secret_value()
        if not supplied or not secrets.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing control API key"})
    return await call_next(request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
