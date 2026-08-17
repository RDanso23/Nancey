from contextlib import asynccontextmanager
from hmac import compare_digest

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from app.api.routes import router
from app.config import get_settings
from app.persistence.database import engine
from app.persistence.models import Base
from app.services.trading_engine import get_runtime

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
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
async def protect_mutation_api(request: Request, call_next):
    settings = get_settings()
    mutating = request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
    if mutating and request.url.path.startswith("/api/") and settings.mutation_auth_required:
        if not settings.mutation_token_configured:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": (
                        "Mutation API is locked: NANCY_API_MUTATION_TOKEN must be configured "
                        "outside development/test."
                    )
                },
            )
        supplied = request.headers.get("X-Nancy-Token") or ""
        assert settings.nancy_api_mutation_token is not None
        expected = settings.nancy_api_mutation_token.get_secret_value().strip()
        if not supplied or not compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={"detail": "Invalid operator token"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
