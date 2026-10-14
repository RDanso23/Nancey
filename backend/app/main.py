from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.api.monthly import router as monthly_router
from app.api.phase14 import router as phase14_router
from app.api.routes import router
from app.config import get_settings
from app.persistence.database import engine
from app.persistence.execution_lease import ExecutionLease
from app.persistence.models import Base
from app.services.alpha_realtime import AlphaRealtimeEventBrain
from app.services.alpha_runtime import install_alpha_runtime
from app.services.forward_recorder import ForwardRecorder
from app.services.monthly_replay import MonthlyHistoricalReplay
from app.services.research_backtest import ResearchBacktest
from app.services.trading_engine import get_runtime

logger = structlog.get_logger()


@asynccontextmanager
async def runtime_lifespan(app: FastAPI):
    settings = get_settings()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    runtime = get_runtime(settings)
    await install_alpha_runtime(runtime, settings)
    realtime_brain: AlphaRealtimeEventBrain | None = None
    after_hours_lab = getattr(runtime, "after_hours_lab", None)
    try:
        await runtime.initialize()
        runtime.monthly_replay = MonthlyHistoricalReplay(runtime)
        await runtime.monthly_replay.initialize()
        runtime.research_backtest = ResearchBacktest(runtime)
        await runtime.research_backtest.initialize()
        runtime.forward_recorder = ForwardRecorder(runtime)
        await runtime.forward_recorder.initialize()
        if isinstance(runtime.market_data, AlpacaBasicProvider):
            realtime_brain = AlphaRealtimeEventBrain(
                settings=settings, market_data=runtime.market_data,
                paper_session=runtime.paper_session, alpha=runtime.alpha,
            )
            await realtime_brain.start()
        if after_hours_lab is not None:
            await after_hours_lab.start()
        app.state.realtime_brain = realtime_brain
        app.state.after_hours_lab = after_hours_lab
        logger.info(
            "nancy_runtime_started", mode=runtime.trading_mode,
            market_data=runtime.market_data_mode, alpha_brain=True,
            alpha_model="alpha-profit-v4",
            realtime_event_brain=bool(realtime_brain and realtime_brain.active),
            after_hours_lab=bool(after_hours_lab and after_hours_lab.status().get("active")),
        )
        yield
    finally:
        try:
            if getattr(runtime, "monthly_replay", None):
                await runtime.monthly_replay.shutdown()
        finally:
            try:
                if after_hours_lab is not None:
                    await after_hours_lab.stop()
            finally:
                try:
                    if realtime_brain is not None:
                        await realtime_brain.stop()
                finally:
                    try:
                        await runtime.autonomy.shutdown()
                    finally:
                        if getattr(runtime, "research_backtest", None):
                            await runtime.research_backtest.shutdown()
                        if getattr(runtime, "forward_recorder", None):
                            await runtime.forward_recorder.shutdown()
                    logger.info("nancy_runtime_stopped")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with ExecutionLease(engine) as lease:
        get_runtime(get_settings()).autonomy.execution_lease = lease
        async with runtime_lifespan(app):
            yield


app = FastAPI(
    title="Full Nancy API",
    description="Adaptive AI trading platform API. Defaults to paper trading and basic data.",
    version="0.4.0-phase10-paper-auto",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3001", "http://127.0.0.1:3001"],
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


@app.post("/api/realtime/turbo")
async def realtime_turbo_event(request: Request, payload: dict[str, object]) -> dict[str, object]:
    """Feed a Turbo alert into Nancy's paper-only event evaluation path."""
    brain = getattr(request.app.state, "realtime_brain", None)
    if brain is None:
        return {"accepted": False, "reason": "realtime_event_brain_unavailable"}

    symbol = str(payload.get("symbol") or "")
    reason = str(payload.get("reason") or payload.get("alert_type") or "turbo_alert")
    raw_metadata = payload.get("metadata")
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
    return await brain.submit_turbo_event(symbol=symbol, reason=reason, metadata=metadata)


@app.get("/api/after-hours/status")
async def after_hours_status(request: Request) -> dict[str, object]:
    lab = getattr(request.app.state, "after_hours_lab", None)
    if lab is None:
        return {"enabled": False, "active": False}
    return lab.status()


@app.post("/api/after-hours/run")
async def after_hours_run(request: Request) -> dict[str, object]:
    lab = getattr(request.app.state, "after_hours_lab", None)
    if lab is None:
        return {"enabled": False, "action": "unavailable"}
    return await lab.run_cycle(force=False)


app.include_router(router)
app.include_router(monthly_router)
app.include_router(phase14_router)
