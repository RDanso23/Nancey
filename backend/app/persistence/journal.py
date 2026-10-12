from collections import Counter, defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import desc, func, select

from app.domain.enums import JournalDecision, PaperSessionState, ReplaySessionState
from app.domain.performance import completed_trade_ledger, opportunity_accounting
from app.domain.schemas import (
    BasicVsFullMarketComparisonResult,
    EODReport,
    EquityCurvePoint,
    FrozenValidationConfig,
    ManagedPosition,
    PaperSessionStatus,
    PerformanceMetrics,
    ReplayDayReport,
    ReplayPracticeConfig,
    ReplayPracticeStatus,
    TradeJournalEntry,
    ValidationRunResult,
    WalkForwardValidationResult,
)
from app.persistence.database import SessionLocal
from app.persistence.models import (
    EODReportRecord,
    EquityCurveRecord,
    MarketDataComparisonRecord,
    PaperPositionRecord,
    PaperSessionRecord,
    PaperValidationRecord,
    ReplayEquityCurveRecord,
    ReplayPositionRecord,
    ReplayReportRecord,
    ReplaySessionRecord,
    ReplayTradeJournalRecord,
    TradeJournalRecord,
    ValidationConfigRecord,
    ValidationRunRecord,
    WalkForwardRunRecord,
)


class JournalRepository:
    async def create_session(self, starting_equity: float) -> PaperSessionStatus:
        session_id = str(uuid4())
        record = PaperSessionRecord(
            id=session_id,
            state=PaperSessionState.RUNNING.value,
            starting_equity=starting_equity,
            ending_equity=starting_equity,
            payload={},
        )
        async with SessionLocal() as session:
            session.add(record)
            await session.commit()
        return PaperSessionStatus(
            session_id=session_id,
            state=PaperSessionState.RUNNING,
            started_at=record.started_at,
            starting_equity=starting_equity,
        )

    async def latest_session(self) -> PaperSessionStatus | None:
        async with SessionLocal() as session:
            result = await session.execute(
                select(PaperSessionRecord).order_by(desc(PaperSessionRecord.started_at)).limit(1)
            )
            record = result.scalar_one_or_none()
        if not record:
            return None
        payload = record.payload or {}
        if payload.get("session_id"):
            return PaperSessionStatus.model_validate(payload)
        return PaperSessionStatus(
            session_id=record.id,
            state=PaperSessionState(record.state),
            started_at=record.started_at,
            stopped_at=record.stopped_at,
            starting_equity=record.starting_equity,
            trades_today=record.trades_today,
            trades_remaining=max(0, 4 - record.trades_today),
            realized_pnl=record.realized_pnl,
            risk_events=list(payload.get("risk_events", [])),
            last_action=str(payload.get("last_action", "restored")),
        )

    async def update_session(self, status: PaperSessionStatus, ending_equity: float) -> None:
        if not status.session_id:
            return
        async with SessionLocal() as session:
            record = await session.get(PaperSessionRecord, status.session_id)
            if not record:
                return
            record.state = status.state.value
            record.ending_equity = ending_equity
            record.trades_today = status.trades_today
            record.realized_pnl = status.realized_pnl
            record.risk_state = {"drawdown_mode": status.drawdown_mode.value}
            record.payload = status.model_dump(mode="json")
            record.stopped_at = status.stopped_at
            record.updated_at = datetime.now(tz=UTC)
            await session.commit()

    async def append_journal(self, entry: TradeJournalEntry) -> TradeJournalEntry:
        record = TradeJournalRecord(
            id=entry.id,
            session_id=entry.session_id,
            ticker=entry.ticker,
            side=entry.side,
            setup_type=entry.setup_type,
            decision=entry.decision.value,
            opportunity_score=entry.opportunity_score,
            confidence=entry.confidence,
            high_conviction=entry.high_conviction,
            realized_pnl=entry.realized_pnl,
            pnl_pct=entry.pnl_pct,
            payload=entry.model_dump(mode="json"),
        )
        async with SessionLocal() as session:
            session.add(record)
            await session.commit()
        return entry

    async def update_journal(self, entry: TradeJournalEntry) -> None:
        async with SessionLocal() as session:
            record = await session.get(TradeJournalRecord, entry.id)
            if not record:
                session.add(
                    TradeJournalRecord(
                        id=entry.id,
                        session_id=entry.session_id,
                        ticker=entry.ticker,
                        side=entry.side,
                        setup_type=entry.setup_type,
                        decision=entry.decision.value,
                        opportunity_score=entry.opportunity_score,
                        confidence=entry.confidence,
                        high_conviction=entry.high_conviction,
                        realized_pnl=entry.realized_pnl,
                        pnl_pct=entry.pnl_pct,
                        payload=entry.model_dump(mode="json"),
                    )
                )
            else:
                record.decision = entry.decision.value
                record.realized_pnl = entry.realized_pnl
                record.pnl_pct = entry.pnl_pct
                record.payload = entry.model_dump(mode="json")
                record.updated_at = datetime.now(tz=UTC)
            await session.commit()

    async def list_journal(
        self, session_id: str | None = None, limit: int = 100
    ) -> list[TradeJournalEntry]:
        async with SessionLocal() as session:
            statement = select(TradeJournalRecord).order_by(desc(TradeJournalRecord.created_at)).limit(limit)
            if session_id:
                statement = (
                    select(TradeJournalRecord)
                    .where(TradeJournalRecord.session_id == session_id)
                    .order_by(desc(TradeJournalRecord.created_at))
                    .limit(limit)
                )
            result = await session.execute(statement)
            records = result.scalars().all()
        return [TradeJournalEntry.model_validate(record.payload) for record in records]

    async def upsert_position(self, position: ManagedPosition, session_id: str | None) -> None:
        async with SessionLocal() as session:
            record = await session.get(PaperPositionRecord, position.id)
            payload = position.model_dump(mode="json")
            if not record:
                record = PaperPositionRecord(
                    id=position.id,
                    session_id=session_id,
                    journal_id=position.journal_id,
                    symbol=position.symbol,
                    qty=position.qty,
                    entry_price=position.entry_price,
                    current_price=position.current_price,
                    stop_price=position.stop_price,
                    target_price=position.target_price,
                    high_conviction=position.high_conviction,
                    payload=payload,
                )
                session.add(record)
            else:
                record.qty = position.qty
                record.current_price = position.current_price
                record.stop_price = position.stop_price
                record.target_price = position.target_price
                record.payload = payload
            await session.commit()

    async def close_position(self, position: ManagedPosition) -> None:
        async with SessionLocal() as session:
            record = await session.get(PaperPositionRecord, position.id)
            if record:
                record.status = "closed"
                record.current_price = position.current_price
                record.qty = position.qty
                record.payload = position.model_dump(mode="json")
                record.closed_at = datetime.now(tz=UTC)
                await session.commit()

    async def open_positions(self) -> list[ManagedPosition]:
        async with SessionLocal() as session:
            result = await session.execute(select(PaperPositionRecord).where(PaperPositionRecord.status == "open"))
            records = result.scalars().all()
        return [ManagedPosition.model_validate(record.payload) for record in records]

    async def append_equity(self, session_id: str | None, point: EquityCurvePoint) -> None:
        async with SessionLocal() as session:
            session.add(
                EquityCurveRecord(
                    session_id=session_id,
                    equity=point.equity,
                    realized_pnl=point.realized_pnl,
                    unrealized_pnl=point.unrealized_pnl,
                    created_at=point.timestamp,
                )
            )
            await session.commit()

    async def equity_curve(self, session_id: str | None = None, limit: int = 250) -> list[EquityCurvePoint]:
        async with SessionLocal() as session:
            statement = select(EquityCurveRecord).order_by(desc(EquityCurveRecord.created_at)).limit(limit)
            if session_id:
                statement = (
                    select(EquityCurveRecord)
                    .where(EquityCurveRecord.session_id == session_id)
                    .order_by(desc(EquityCurveRecord.created_at))
                    .limit(limit)
                )
            result = await session.execute(statement)
            records = list(reversed(result.scalars().all()))
        return [
            EquityCurvePoint(
                timestamp=record.created_at,
                equity=record.equity,
                realized_pnl=record.realized_pnl,
                unrealized_pnl=record.unrealized_pnl,
            )
            for record in records
        ]

    async def save_eod_report(self, report: EODReport) -> EODReport:
        async with SessionLocal() as session:
            session.add(
                EODReportRecord(
                    id=str(uuid4()),
                    session_id=report.session_id,
                    payload=report.model_dump(mode="json"),
                )
            )
            await session.commit()
        return report

    async def create_replay_session(self, config: ReplayPracticeConfig) -> ReplayPracticeStatus:
        session_id = str(uuid4())
        record = ReplaySessionRecord(
            id=session_id,
            state=ReplaySessionState.RUNNING.value,
            replay_date=config.replay_date.isoformat(),
            speed=config.speed.value,
            starting_equity=config.starting_balance,
            ending_equity=config.starting_balance,
            payload={},
        )
        async with SessionLocal() as session:
            session.add(record)
            await session.commit()
        return ReplayPracticeStatus(
            session_id=session_id,
            state=ReplaySessionState.RUNNING,
            replay_date=config.replay_date,
            speed=config.speed,
            started_at=record.started_at,
            starting_equity=config.starting_balance,
            current_equity=config.starting_balance,
        )

    async def latest_replay_session(self) -> ReplayPracticeStatus | None:
        async with SessionLocal() as session:
            result = await session.execute(
                select(ReplaySessionRecord).order_by(desc(ReplaySessionRecord.started_at)).limit(1)
            )
            record = result.scalar_one_or_none()
        if not record:
            return None
        payload = record.payload or {}
        return ReplayPracticeStatus(
            session_id=record.id,
            state=ReplaySessionState(record.state),
            replay_date=datetime.fromisoformat(record.replay_date).date(),
            speed=payload.get("speed", record.speed),
            started_at=record.started_at,
            stopped_at=record.stopped_at,
            simulated_clock=record.simulated_clock,
            starting_equity=record.starting_equity,
            current_equity=record.ending_equity,
            realized_pnl=record.realized_pnl,
            trades_today=record.trades_today,
            trades_remaining=max(0, 4 - record.trades_today),
            risk_events=list(payload.get("risk_events", [])),
            limitations=list(payload.get("limitations", [])),
            last_action=str(payload.get("last_action", "restored")),
            options_data_available=bool(payload.get("options_data_available", False)),
            historical_data_source=str(payload.get("historical_data_source", "basic_demo_historical")),
            broker_state=dict(payload.get("broker_state", {})),
        )

    async def update_replay_session(self, status: ReplayPracticeStatus) -> None:
        if not status.session_id:
            return
        async with SessionLocal() as session:
            record = await session.get(ReplaySessionRecord, status.session_id)
            if not record:
                return
            record.state = status.state.value
            record.speed = status.speed.value
            record.simulated_clock = status.simulated_clock
            record.ending_equity = status.current_equity
            record.trades_today = status.trades_today
            record.realized_pnl = status.realized_pnl
            record.stopped_at = status.stopped_at
            record.payload = {
                "risk_events": status.risk_events,
                "limitations": status.limitations,
                "last_action": status.last_action,
                "speed": status.speed.value,
                "options_data_available": status.options_data_available,
                "historical_data_source": status.historical_data_source,
                "broker_state": status.broker_state,
            }
            record.updated_at = datetime.now(tz=UTC)
            await session.commit()

    async def append_replay_journal(self, entry: TradeJournalEntry) -> TradeJournalEntry:
        record = ReplayTradeJournalRecord(
            id=entry.id,
            session_id=entry.session_id,
            ticker=entry.ticker,
            side=entry.side,
            setup_type=entry.setup_type,
            decision=entry.decision.value,
            opportunity_score=entry.opportunity_score,
            confidence=entry.confidence,
            high_conviction=entry.high_conviction,
            realized_pnl=entry.realized_pnl,
            pnl_pct=entry.pnl_pct,
            payload=entry.model_dump(mode="json"),
        )
        async with SessionLocal() as session:
            session.add(record)
            await session.commit()
        return entry

    async def update_replay_journal(self, entry: TradeJournalEntry) -> None:
        async with SessionLocal() as session:
            record = await session.get(ReplayTradeJournalRecord, entry.id)
            if not record:
                session.add(
                    ReplayTradeJournalRecord(
                        id=entry.id,
                        session_id=entry.session_id,
                        ticker=entry.ticker,
                        side=entry.side,
                        setup_type=entry.setup_type,
                        decision=entry.decision.value,
                        opportunity_score=entry.opportunity_score,
                        confidence=entry.confidence,
                        high_conviction=entry.high_conviction,
                        realized_pnl=entry.realized_pnl,
                        pnl_pct=entry.pnl_pct,
                        payload=entry.model_dump(mode="json"),
                    )
                )
            else:
                record.decision = entry.decision.value
                record.realized_pnl = entry.realized_pnl
                record.pnl_pct = entry.pnl_pct
                record.payload = entry.model_dump(mode="json")
                record.updated_at = datetime.now(tz=UTC)
            await session.commit()

    async def list_replay_journal(
        self, session_id: str | None = None, limit: int = 100
    ) -> list[TradeJournalEntry]:
        async with SessionLocal() as session:
            statement = (
                select(ReplayTradeJournalRecord)
                .order_by(desc(ReplayTradeJournalRecord.created_at))
                .limit(limit)
            )
            if session_id:
                statement = (
                    select(ReplayTradeJournalRecord)
                    .where(ReplayTradeJournalRecord.session_id == session_id)
                    .order_by(desc(ReplayTradeJournalRecord.created_at))
                    .limit(limit)
                )
            result = await session.execute(statement)
            records = result.scalars().all()
        return [TradeJournalEntry.model_validate(record.payload) for record in records]

    async def upsert_replay_position(self, position: ManagedPosition, session_id: str | None) -> None:
        async with SessionLocal() as session:
            record = await session.get(ReplayPositionRecord, position.id)
            payload = position.model_dump(mode="json")
            if not record:
                record = ReplayPositionRecord(
                    id=position.id,
                    session_id=session_id,
                    journal_id=position.journal_id,
                    symbol=position.symbol,
                    qty=position.qty,
                    entry_price=position.entry_price,
                    current_price=position.current_price,
                    stop_price=position.stop_price,
                    target_price=position.target_price,
                    high_conviction=position.high_conviction,
                    payload=payload,
                )
                session.add(record)
            else:
                record.qty = position.qty
                record.current_price = position.current_price
                record.stop_price = position.stop_price
                record.target_price = position.target_price
                record.payload = payload
            await session.commit()

    async def close_replay_position(self, position: ManagedPosition) -> None:
        async with SessionLocal() as session:
            record = await session.get(ReplayPositionRecord, position.id)
            if record:
                record.status = "closed"
                record.current_price = position.current_price
                record.qty = position.qty
                record.payload = position.model_dump(mode="json")
                record.closed_at = datetime.now(tz=UTC)
                await session.commit()

    async def replay_open_positions(self, session_id: str | None = None) -> list[ManagedPosition]:
        async with SessionLocal() as session:
            statement = select(ReplayPositionRecord).where(ReplayPositionRecord.status == "open")
            if session_id:
                statement = statement.where(ReplayPositionRecord.session_id == session_id)
            result = await session.execute(statement)
            records = result.scalars().all()
        return [ManagedPosition.model_validate(record.payload) for record in records]

    async def append_replay_equity(self, session_id: str | None, point: EquityCurvePoint) -> None:
        async with SessionLocal() as session:
            session.add(
                ReplayEquityCurveRecord(
                    session_id=session_id,
                    equity=point.equity,
                    realized_pnl=point.realized_pnl,
                    unrealized_pnl=point.unrealized_pnl,
                    created_at=point.timestamp,
                )
            )
            await session.commit()

    async def replay_equity_curve(
        self, session_id: str | None = None, limit: int = 250
    ) -> list[EquityCurvePoint]:
        async with SessionLocal() as session:
            statement = (
                select(ReplayEquityCurveRecord)
                .order_by(desc(ReplayEquityCurveRecord.created_at))
                .limit(limit)
            )
            if session_id:
                statement = (
                    select(ReplayEquityCurveRecord)
                    .where(ReplayEquityCurveRecord.session_id == session_id)
                    .order_by(desc(ReplayEquityCurveRecord.created_at))
                    .limit(limit)
                )
            result = await session.execute(statement)
            records = list(reversed(result.scalars().all()))
        return [
            EquityCurvePoint(
                timestamp=record.created_at,
                equity=record.equity,
                realized_pnl=record.realized_pnl,
                unrealized_pnl=record.unrealized_pnl,
            )
            for record in records
        ]

    async def save_replay_report(self, report: ReplayDayReport) -> ReplayDayReport:
        async with SessionLocal() as session:
            session.add(
                ReplayReportRecord(
                    id=str(uuid4()),
                    session_id=report.session_id,
                    payload=report.model_dump(mode="json"),
                )
            )
            await session.commit()
        return report

    async def latest_replay_report(self, session_id: str | None = None) -> ReplayDayReport | None:
        async with SessionLocal() as session:
            statement = select(ReplayReportRecord).order_by(desc(ReplayReportRecord.created_at)).limit(1)
            if session_id:
                statement = (
                    select(ReplayReportRecord)
                    .where(ReplayReportRecord.session_id == session_id)
                    .order_by(desc(ReplayReportRecord.created_at))
                    .limit(1)
                )
            result = await session.execute(statement)
            record = result.scalar_one_or_none()
        return ReplayDayReport.model_validate(record.payload) if record else None

    async def save_validation_config(
        self, config: FrozenValidationConfig
    ) -> FrozenValidationConfig:
        async with SessionLocal() as session:
            existing = await session.get(ValidationConfigRecord, config.validation_config_id)
            if not existing:
                session.add(
                    ValidationConfigRecord(
                        id=config.validation_config_id,
                        payload=config.model_dump(mode="json"),
                    )
                )
            await session.commit()
        return config

    async def next_validation_run_number(self) -> int:
        async with SessionLocal() as session:
            result = await session.execute(select(func.max(ValidationRunRecord.run_number)))
            current = result.scalar_one_or_none() or 0
        return int(current) + 1

    async def save_validation_run(self, result: ValidationRunResult) -> ValidationRunResult:
        async with SessionLocal() as session:
            session.add(
                ValidationRunRecord(
                    id=result.run_id,
                    run_number=result.run_number,
                    mode=result.mode.value,
                    partition=result.partition.value,
                    status=result.status.value,
                    validation_config_id=result.validation_config_id,
                    start_date=result.start_date.isoformat(),
                    end_date=result.end_date.isoformat(),
                    official=result.official,
                    payload=result.model_dump(mode="json"),
                )
            )
            await session.commit()
        return result

    async def list_validation_runs(self, limit: int = 50) -> list[ValidationRunResult]:
        async with SessionLocal() as session:
            result = await session.execute(
                select(ValidationRunRecord).order_by(desc(ValidationRunRecord.created_at)).limit(limit)
            )
            records = result.scalars().all()
        return [ValidationRunResult.model_validate(record.payload) for record in records]

    async def latest_validation_run(self) -> ValidationRunResult | None:
        runs = await self.list_validation_runs(limit=1)
        return runs[0] if runs else None

    async def save_walk_forward_result(
        self, result: WalkForwardValidationResult
    ) -> WalkForwardValidationResult:
        async with SessionLocal() as session:
            session.add(
                WalkForwardRunRecord(
                    id=result.run_id,
                    validation_config_id=result.validation_config_id,
                    status=result.status.value,
                    payload=result.model_dump(mode="json"),
                )
            )
            await session.commit()
        return result

    async def save_market_data_comparison(
        self, result: BasicVsFullMarketComparisonResult
    ) -> BasicVsFullMarketComparisonResult:
        async with SessionLocal() as session:
            session.add(
                MarketDataComparisonRecord(
                    id=result.run_id,
                    validation_config_id=result.validation_config_id,
                    conclusion=result.conclusion,
                    payload=result.model_dump(mode="json"),
                )
            )
            await session.commit()
        return result

    async def save_paper_validation(
        self,
        validation_config_id: str,
        paper_session_id: str | None,
        payload: dict,
    ) -> dict:
        record_id = str(uuid4())
        async with SessionLocal() as session:
            session.add(
                PaperValidationRecord(
                    id=record_id,
                    validation_config_id=validation_config_id,
                    paper_session_id=paper_session_id,
                    status=str(payload.get("status", "TESTING")),
                    payload={**payload, "id": record_id},
                )
            )
            await session.commit()
        return {**payload, "id": record_id}


class AnalyticsEngine:
    def metrics(
        self,
        journal: list[TradeJournalEntry],
        equity_curve: list[EquityCurvePoint],
    ) -> PerformanceMetrics:
        ledger = {trade.journal_id: trade for trade in completed_trade_ledger(journal)}
        exited = [entry.model_copy(update={"realized_pnl": ledger[entry.id].net_pnl}) for entry in journal if entry.id in ledger]
        rejected = [entry for entry in journal if entry.decision == JournalDecision.REJECTED]
        pnls = [entry.realized_pnl for entry in exited]
        wins = [pnl for pnl in pnls if pnl > 0]
        losses = [pnl for pnl in pnls if pnl < 0]
        insufficient = len(exited) < 10

        rejected_reasons: Counter[str] = Counter()
        for entry in rejected:
            for reason in entry.rejection_reasons or ["unspecified"]:
                rejected_reasons[reason] += 1

        trades_by_setup: Counter[str] = Counter(entry.setup_type for entry in exited)
        performance_by_setup: dict[str, float] = defaultdict(float)
        score_ranges: dict[str, float] = defaultdict(float)
        confidence_ranges: dict[str, float] = defaultdict(float)
        hc: dict[str, dict[str, float | int]] = {
            "normal": {"trades": 0, "pnl": 0.0},
            "high_conviction": {"trades": 0, "pnl": 0.0},
        }
        for entry in exited:
            performance_by_setup[entry.setup_type] += entry.realized_pnl
            score_ranges[self._range(entry.opportunity_score)] += entry.realized_pnl
            confidence_ranges[self._range(entry.confidence)] += entry.realized_pnl
            key = "high_conviction" if entry.high_conviction else "normal"
            hc[key]["trades"] = int(hc[key]["trades"]) + 1
            hc[key]["pnl"] = float(hc[key]["pnl"]) + entry.realized_pnl

        current_drawdown = 0.0
        max_drawdown = 0.0
        peak = equity_curve[0].equity if equity_curve else 0.0
        for point in equity_curve:
            peak = max(peak, point.equity)
            drawdown = max(0.0, peak - point.equity)
            current_drawdown = drawdown
            max_drawdown = max(max_drawdown, drawdown)

        return PerformanceMetrics(
            sample_size=len(exited),
            insufficient_sample=insufficient,
            win_rate=None if insufficient else len(wins) / len(exited),
            loss_rate=None if insufficient else len(losses) / len(exited),
            average_winner=None if insufficient or not wins else sum(wins) / len(wins),
            average_loser=None if insufficient or not losses else sum(losses) / len(losses),
            win_loss_ratio=None if insufficient or not losses else len(wins) / len(losses),
            profit_factor=None if insufficient or not losses else sum(wins) / abs(sum(losses)),
            expectancy=None if insufficient or not exited else sum(pnls) / len(exited),
            max_drawdown=round(max_drawdown, 2),
            current_drawdown=round(current_drawdown, 2),
            sharpe_ratio=None,
            sortino_ratio=None,
            average_trade_duration_seconds=None
            if insufficient or not exited
            else sum(entry.holding_time_seconds for entry in exited) / len(exited),
            trades_by_setup=dict(trades_by_setup),
            performance_by_setup={key: round(value, 2) for key, value in performance_by_setup.items()},
            performance_by_opportunity_score_range={key: round(value, 2) for key, value in score_ranges.items()},
            performance_by_confidence={key: round(value, 2) for key, value in confidence_ranges.items()},
            normal_vs_high_conviction=hc,
            rejected_opportunities={
                "total": opportunity_accounting(journal).composite_opportunities_rejected,
                "by_reason": dict(rejected_reasons),
            },
        )

    def eod_report(
        self,
        session_id: str,
        starting_equity: float,
        ending_equity: float,
        journal: list[TradeJournalEntry],
        equity_curve: list[EquityCurvePoint],
        risk_events: list[str],
    ) -> EODReport:
        metrics = self.metrics(journal, equity_curve)
        ledger = {trade.journal_id: trade for trade in completed_trade_ledger(journal)}
        exited = [entry.model_copy(update={"realized_pnl": ledger[entry.id].net_pnl}) for entry in journal if entry.id in ledger]
        rejected = [entry for entry in journal if entry.decision == JournalDecision.REJECTED]
        best = max(exited, key=lambda entry: entry.realized_pnl, default=None)
        worst = min(exited, key=lambda entry: entry.realized_pnl, default=None)
        learning = ["Sample size is too small for parameter changes; keep learning analytical."]
        if metrics.performance_by_setup:
            top_setup = max(metrics.performance_by_setup, key=metrics.performance_by_setup.get)
            learning.append(f"{top_setup} had the strongest paper P/L contribution this session.")
        if rejected:
            learning.append("Rejected setups should be reviewed for recurring risk, liquidity, or quality blockers.")

        return EODReport(
            session_id=session_id,
            starting_equity=starting_equity,
            ending_equity=ending_equity,
            realized_pnl=sum(entry.realized_pnl for entry in exited),
            unrealized_pnl=equity_curve[-1].unrealized_pnl if equity_curve else 0.0,
            number_of_trades=len(exited),
            winners=len([entry for entry in exited if entry.realized_pnl > 0]),
            losers=len([entry for entry in exited if entry.realized_pnl < 0]),
            rejected_setups=opportunity_accounting(journal).composite_opportunities_rejected,
            best_trade=best.model_dump(mode="json") if best else None,
            worst_trade=worst.model_dump(mode="json") if worst else None,
            normal_vs_high_conviction=metrics.normal_vs_high_conviction,
            max_intraday_drawdown=metrics.max_drawdown or 0.0,
            risk_limit_events=risk_events,
            emergency_halt_events=[event for event in risk_events if "halt" in event.lower()],
            best_setups=metrics.performance_by_setup,
            learning=learning,
        )

    def _range(self, score: int) -> str:
        bucket = min(100, max(0, score)) // 10 * 10
        return f"{bucket}-{bucket + 9 if bucket < 100 else 100}"
