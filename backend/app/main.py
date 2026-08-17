from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.api.routes import router
from app.config import get_settings
from app.persistence.database import engine
from app.persistence.models import Base
from app.services.realtime_event_brain import RealtimeEventBrain
from app.services.trading_engine import get_runtime

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    runtime = get_runtime(settings)
    await runtime.initialize()

    realtime_brain: RealtimeEventBrain | None = None
    if isinstance(runtime.market_data, AlpacaBasicProvider):
        realtime_brain = RealtimeEventBrain(
            settings=settings,
            market_data=runtime.market_data,
            paper_session=runtime.paper_session,
        )
        await realtime_brain.start()
    app.state.realtime_brain = realtime_brain

    logger.info(
        "nancy_runtime_started",
        mode=runtime.trading_mode,
        market_data=runtime.market_data_mode,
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
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
