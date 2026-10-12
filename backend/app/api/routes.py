from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.domain.autonomy import ModeRequest, TradingSchedule
from app.domain.schemas import (
    BacktestResult,
    BasicVsFullMarketComparisonResult,
    BasicVsFullMarketValidationRequest,
    CompositeOpportunity,
    DataCapability,
    EODReport,
    EquityCurvePoint,
    LiveTradingGateStatus,
    LiveValidationReadinessReport,
    Order,
    PaperSessionStatus,
    PerformanceMetrics,
    Position,
    ReplayDayReport,
    ReplayPracticeConfig,
    ReplayPracticeStatus,
    RiskSnapshot,
    ScannerSnapshot,
    SystemStatus,
    TradeJournalEntry,
    ValidationRunRequest,
    ValidationRunResult,
    WalkForwardValidationRequest,
    WalkForwardValidationResult,
)
from app.services.trading_engine import NancyRuntime, get_runtime

router = APIRouter()


def runtime_dep(settings: Settings = Depends(get_settings)) -> NancyRuntime:
    return get_runtime(settings)


@router.get("/api/autonomy/status")
async def autonomy_status(runtime: NancyRuntime = Depends(runtime_dep)):
    return runtime.autonomy.status()


@router.put("/api/autonomy/schedule")
async def autonomy_schedule(schedule: TradingSchedule, runtime: NancyRuntime = Depends(runtime_dep)):
    return await runtime.autonomy.configure(schedule)


@router.get("/api/autonomy/events")
async def autonomy_events(limit: int = Query(30, ge=1, le=100), runtime: NancyRuntime = Depends(runtime_dep)):
    return await runtime.autonomy.repository.events(limit)


@router.post("/api/autonomy/mode")
async def autonomy_mode(request: ModeRequest, runtime: NancyRuntime = Depends(runtime_dep)):
    if request.mode != "paper_auto":
        raise HTTPException(status_code=409, detail="LIVE_LOCKED: Live Manual and Live Auto require future validated authorization; live orders remain disabled")
    return runtime.autonomy.status()


class EmergencyStopRequest(BaseModel):
    exit_positions: bool = False
    typed_confirmation: str | None = None


class StopPaperSessionRequest(BaseModel):
    generate_report: bool = True


class StopReplaySessionRequest(BaseModel):
    generate_report: bool = True


class StartPaperValidationRequest(BaseModel):
    starting_balance: float = 2000.0


@router.get("/health")
async def health(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    checks = await runtime.health_checks()
    return {"ok": all(check.ok for check in checks), "checks": [check.model_dump(mode="json") for check in checks]}


@router.get("/api/status", response_model=SystemStatus)
async def status(runtime: NancyRuntime = Depends(runtime_dep)) -> SystemStatus:
    return await runtime.status()


@router.get("/api/account")
async def account(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    broker_account = await runtime.broker.get_account()
    return broker_account.model_dump(mode="json")


@router.get("/api/positions", response_model=list[Position])
async def positions(runtime: NancyRuntime = Depends(runtime_dep)) -> list[Position]:
    return await runtime.broker.get_positions()


@router.get("/api/orders", response_model=list[Order])
async def orders(runtime: NancyRuntime = Depends(runtime_dep)) -> list[Order]:
    return await runtime.broker.get_orders()


@router.get("/api/risk", response_model=RiskSnapshot)
async def risk(runtime: NancyRuntime = Depends(runtime_dep)) -> RiskSnapshot:
    return await runtime.risk_snapshot()


@router.get("/api/scanner/opportunities", response_model=list[CompositeOpportunity])
async def opportunities(
    limit: int = Query(default=30, ge=1, le=200),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> list[CompositeOpportunity]:
    return await runtime.scan(limit)


@router.get("/api/scanner/snapshot", response_model=ScannerSnapshot)
async def scanner_snapshot(
    limit: int = Query(default=30, ge=1, le=200),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> ScannerSnapshot:
    return await runtime.scan_snapshot(limit)


@router.post("/api/trading/paper-cycle")
async def paper_cycle(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.run_paper_cycle()


@router.get("/api/paper-session/status", response_model=PaperSessionStatus)
async def paper_session_status(runtime: NancyRuntime = Depends(runtime_dep)) -> PaperSessionStatus:
    return await runtime.paper_session_status()


@router.post("/api/paper-session/start", response_model=PaperSessionStatus)
async def start_paper_session(runtime: NancyRuntime = Depends(runtime_dep)) -> PaperSessionStatus:
    return await runtime.start_paper_session()


@router.post("/api/paper-session/tick")
async def paper_session_tick(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.paper_session_tick()


@router.post("/api/paper-session/stop")
async def stop_paper_session(
    request: StopPaperSessionRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> dict[str, object]:
    result = await runtime.stop_paper_session(request.generate_report)
    return result.model_dump(mode="json")


@router.get("/api/replay/status", response_model=ReplayPracticeStatus)
async def replay_status(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.replay_session_status()


@router.post("/api/replay/start", response_model=ReplayPracticeStatus)
async def start_replay(
    request: ReplayPracticeConfig,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> ReplayPracticeStatus:
    return await runtime.start_replay_session(request)


@router.post("/api/replay/tick")
async def replay_tick(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.replay_session_tick()


@router.post("/api/replay/pause", response_model=ReplayPracticeStatus)
async def replay_pause(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.pause_replay_session()


@router.post("/api/replay/resume", response_model=ReplayPracticeStatus)
async def replay_resume(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.resume_replay_session()


@router.post("/api/replay/stop")
async def replay_stop(
    request: StopReplaySessionRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> dict[str, object]:
    result = await runtime.stop_replay_session(request.generate_report)
    return result.model_dump(mode="json")


@router.post("/api/replay/restart-day", response_model=ReplayPracticeStatus)
async def replay_restart_day(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.restart_replay_day()


@router.post("/api/replay/next-day", response_model=ReplayPracticeStatus)
async def replay_next_day(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.replay_next_day()


@router.post("/api/replay/reduce-risk")
async def replay_reduce_risk(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.reduce_replay_risk()


@router.post("/api/replay/halt", response_model=ReplayPracticeStatus)
async def replay_halt(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayPracticeStatus:
    return await runtime.halt_replay_session()


@router.get("/api/replay/snapshot", response_model=ScannerSnapshot)
async def replay_snapshot(
    limit: int = Query(default=30, ge=1, le=200),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> ScannerSnapshot:
    return await runtime.replay_snapshot(limit)


@router.get("/api/replay/journal", response_model=list[TradeJournalEntry])
async def replay_journal(
    limit: int = Query(default=100, ge=1, le=500),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> list[TradeJournalEntry]:
    return await runtime.replay_journal(limit)


@router.get("/api/replay/positions", response_model=list[Position])
async def replay_positions(runtime: NancyRuntime = Depends(runtime_dep)) -> list[Position]:
    return await runtime.replay_positions()


@router.get("/api/replay/orders", response_model=list[Order])
async def replay_orders(runtime: NancyRuntime = Depends(runtime_dep)) -> list[Order]:
    return await runtime.replay_orders()


@router.get("/api/replay/equity-curve", response_model=list[EquityCurvePoint])
async def replay_equity_curve(runtime: NancyRuntime = Depends(runtime_dep)) -> list[EquityCurvePoint]:
    return await runtime.replay_equity_curve()


@router.get("/api/replay/report", response_model=ReplayDayReport | None)
async def replay_report(runtime: NancyRuntime = Depends(runtime_dep)) -> ReplayDayReport | None:
    return await runtime.replay_report()


@router.post("/api/validation/historical/run", response_model=ValidationRunResult)
async def run_historical_validation(
    request: ValidationRunRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> ValidationRunResult:
    return await runtime.run_historical_validation(request)


@router.post("/api/validation/final-holdout/run", response_model=ValidationRunResult)
async def run_final_holdout_validation(
    request: ValidationRunRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> ValidationRunResult:
    return await runtime.run_final_holdout_validation(request)


@router.post("/api/validation/walk-forward/run", response_model=WalkForwardValidationResult)
async def run_walk_forward_validation(
    request: WalkForwardValidationRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> WalkForwardValidationResult:
    return await runtime.run_walk_forward_validation(request)


@router.post("/api/validation/basic-vs-full/run", response_model=BasicVsFullMarketComparisonResult)
async def run_basic_vs_full_validation(
    request: BasicVsFullMarketValidationRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> BasicVsFullMarketComparisonResult:
    return await runtime.run_basic_vs_full_validation(request)


@router.get("/api/validation/runs", response_model=list[ValidationRunResult])
async def validation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> list[ValidationRunResult]:
    return await runtime.validation_runs(limit)


@router.get("/api/validation/runs/latest", response_model=ValidationRunResult | None)
async def latest_validation_run(runtime: NancyRuntime = Depends(runtime_dep)) -> ValidationRunResult | None:
    return await runtime.latest_validation_run()


@router.get("/api/validation/live-readiness", response_model=LiveValidationReadinessReport)
async def live_validation_readiness(
    runtime: NancyRuntime = Depends(runtime_dep),
) -> LiveValidationReadinessReport:
    return await runtime.live_validation_readiness()


@router.post("/api/validation/paper/start")
async def start_paper_validation(
    request: StartPaperValidationRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> dict[str, object]:
    return await runtime.start_paper_validation(request.starting_balance)


@router.get("/api/journal", response_model=list[TradeJournalEntry])
async def journal(
    limit: int = Query(default=100, ge=1, le=500),
    runtime: NancyRuntime = Depends(runtime_dep),
) -> list[TradeJournalEntry]:
    return await runtime.journal(limit)


@router.get("/api/analytics", response_model=PerformanceMetrics)
async def analytics(runtime: NancyRuntime = Depends(runtime_dep)) -> PerformanceMetrics:
    return await runtime.performance_metrics()


@router.get("/api/analytics/equity-curve", response_model=list[EquityCurvePoint])
async def equity_curve(runtime: NancyRuntime = Depends(runtime_dep)) -> list[EquityCurvePoint]:
    return await runtime.equity_curve()


@router.post("/api/reports/eod", response_model=EODReport)
async def eod_report(runtime: NancyRuntime = Depends(runtime_dep)) -> EODReport:
    return await runtime.eod_report()


@router.post("/api/trading/pause", response_model=SystemStatus)
async def pause(runtime: NancyRuntime = Depends(runtime_dep)) -> SystemStatus:
    return await runtime.pause()


@router.post("/api/trading/resume", response_model=SystemStatus)
async def resume(runtime: NancyRuntime = Depends(runtime_dep)) -> SystemStatus:
    return await runtime.resume()


@router.post("/api/trading/reduce-risk")
async def reduce_risk(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.reduce_risk()


@router.post("/api/trading/emergency-stop")
async def emergency_stop(
    request: EmergencyStopRequest,
    runtime: NancyRuntime = Depends(runtime_dep),
) -> dict[str, object]:
    if request.exit_positions and request.typed_confirmation != "CANCEL AND EXIT":
        raise HTTPException(status_code=400, detail="Typed confirmation required to exit positions")
    return await runtime.emergency_stop(exit_positions=request.exit_positions)


@router.get("/api/market-data/status", response_model=DataCapability)
async def market_data_status(runtime: NancyRuntime = Depends(runtime_dep)) -> DataCapability:
    return await runtime.market_data.capability()


@router.post("/api/market-data/basic", response_model=DataCapability)
async def basic_market_data(runtime: NancyRuntime = Depends(runtime_dep)) -> DataCapability:
    return await runtime.set_basic_market_data()


@router.post("/api/market-data/activate-full", response_model=DataCapability)
async def activate_full_market(runtime: NancyRuntime = Depends(runtime_dep)) -> DataCapability:
    return await runtime.activate_full_market()


@router.get("/api/live/gate", response_model=LiveTradingGateStatus)
async def live_gate(runtime: NancyRuntime = Depends(runtime_dep)) -> LiveTradingGateStatus:
    return await runtime.live_gate_status()


@router.get("/api/strategies")
async def strategies(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return {"strategies": [metric.model_dump(mode="json") for metric in runtime.scanner.strategies.metrics.values()]}


@router.get("/api/plans/daily")
async def daily_plan(runtime: NancyRuntime = Depends(runtime_dep)) -> dict[str, object]:
    return await runtime.daily_plan()


@router.post("/api/backtests/run", response_model=BacktestResult)
async def run_backtest(runtime: NancyRuntime = Depends(runtime_dep)) -> BacktestResult:
    return await runtime.run_backtest()
