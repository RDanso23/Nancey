from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.api.routes import router
from app.config import get_settings
from app.persistence.database import engine
from app.persistence.models import Base
from app.services.alpha_realtime import AlphaRealtimeEventBrain
from app.services.alpha_runtime import install_alpha_runtime
from app.services.trading_engine import get_runtime

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    runtime = get_runtime(settings)
    await install_alpha_runtime(runtime, settings)
    await runtime.initialize()

    realtime_brain: AlphaRealtimeEventBrain | None = None
    if isinstance(runtime.market_data, AlpacaBasicProvider):
        realtime_brain = AlphaRealtimeEventBrain(
            settings=settings,
            market_data=runtime.market_data,
            paper_session=runtime.paper_session,
            alpha=runtime.alpha,
        )
        await realtime_brain.start()

    app.state.realtime_brain = realtime_brain
    logger.info(
        "nancy_runtime_started",
        mode=runtime.trading_mode,
        market_data=runtime.market_data_mode,
        alpha_brain=True,
        realtime_event_brain=bool(realtime_brain and realtime_brain.active),
    )
    try:
        yield
    finally:
        if realtime_brain is not None:
            await realtime_brain.stop()
        logger.info("nancy_runtime_stopped")


app = FastAPI(
    title="Full Nancy API",
    description="Adaptive AI trading platform API. Defaults to paper trading and basic data.",
    version="0.2.0-alpha",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/alpha/status")
async def alpha_status() -> dict[str, object]:
    settings = get_settings()
    runtime = get_runtime(settings)
    status_method = getattr(runtime, "alpha_status", None)
    if not callable(status_method):
        return {"enabled": False, "reason": "alpha runtime not initialized"}
    return await status_method()


@app.get("/api/realtime/status")
async def realtime_status(request: Request) -> dict[str, object]:
    brain = getattr(request.app.state, "realtime_brain", None)
    if brain is None:
        return {"enabled": False, "active": False}
    return brain.status()


app.include_router(router)
