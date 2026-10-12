import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.adapters.broker.alpaca_paper import AlpacaPaperBroker, BrokerStateUncertain
from app.adapters.market_data.alpaca import MarketDataUnavailable
from app.domain.autonomy import RISK_PROFILES, TradingSchedule
from app.domain.enums import MarketSession, PaperSessionState
from app.domain.schemas import utc_now
from app.domain.strategy_guard import StrategyPerformanceGuard
from app.persistence.autonomy import AutonomousRepository

EASTERN = ZoneInfo("America/New_York")


class AutonomousSupervisor:
    def __init__(self, runtime, repository=None, now_provider=utc_now):
        self.runtime = runtime
        self.settings = runtime.settings
        self.repository = repository or AutonomousRepository()
        self.now = now_provider
        self.schedule = TradingSchedule(
            enabled=self.settings.nancy_autonomous_schedule_enabled,
            start_time=self.settings.nancy_autonomous_start_time,
            end_time=self.settings.nancy_autonomous_end_time,
            close_buffer_minutes=self.settings.nancy_autonomous_close_buffer_minutes,
            analysis_extended_hours=self.settings.nancy_autonomous_analysis_extended_hours,
        )
        self.guard = StrategyPerformanceGuard(self.settings)
        self.hold_date = None
        self.completed_date = None
        self.health = "unchecked"
        self.failure_count = 0
        self.last_error = None
        self.last_pulse_at = None
        self.last_policy_week = None
        self._task = None
        self.execution_lease = None
        self._lock = asyncio.Lock()

    async def initialize(self):
        saved = await self.repository.load()
        if saved:
            self.schedule = TradingSchedule.model_validate(saved["schedule"])
            self.hold_date = saved.get("hold_date")
            self.completed_date = saved.get("completed_date")
            self.last_policy_week = saved.get("last_policy_week")
            self.guard = StrategyPerformanceGuard(
                self.settings, saved.get("disabled_strategies"), saved.get("policy_evaluations", 0)
            )
        self.bind()
        await self.save()
        self._task = asyncio.create_task(self._loop())

    def bind(self):
        trader = self.runtime.paper_session
        trader.system_blockers = lambda: self.runtime.system_blockers
        trader.strategy_policy = self.policy_reason
        trader.entry_schedule = self.entry_rejection
        trader.event_sink = self.repository.event
        trader.execution_check = self.execution_lease.assert_owned if self.execution_lease else None

    def entry_rejection(self):
        if not self.schedule.enabled:
            return None
        now = self.now()
        market = self.runtime.market_clock.status(now)
        if not market.regular_open or not market.regular_close:
            return "Market closed: no scheduled exchange session"
        day = now.astimezone(EASTERN).date()
        configured_start = datetime.combine(day, self.schedule.start_time, EASTERN)
        start = (
            configured_start
            if self.settings.nancy_allow_extended_hours_paper
            else max(configured_start, market.regular_open)
        )
        end = min(
            datetime.combine(day, self.schedule.end_time, EASTERN),
            market.regular_close - timedelta(minutes=self.schedule.close_buffer_minutes),
        )
        if not start <= now < end:
            return "Market closed for configured paper entry window"
        return None

    async def policy_reason(self, opportunity):
        if opportunity.strategy in self.guard.disabled:
            return "STRATEGY_DISABLED: statistically adverse real-paper session results"
        return None

    async def save(self):
        await self.repository.save(
            {
                "schedule": self.schedule.model_dump(mode="json"),
                "hold_date": self.hold_date,
                "completed_date": self.completed_date,
                "last_policy_week": self.last_policy_week,
                "disabled_strategies": self.guard.disabled,
                "policy_evaluations": self.guard.evaluations,
            }
        )

    async def configure(self, schedule):
        async with self._lock:
            self.schedule = schedule
            await self.save()
            await self.repository.event("SCHEDULE_CHANGED", "Paper Auto schedule updated")
        return self.status()

    async def operator_hold(self):
        self.hold_date = self.now().astimezone(EASTERN).date().isoformat()
        await self.save()

    async def verify(self):
        if self.execution_lease:
            await self.execution_lease.assert_owned()
        trader = self.runtime.paper_session
        positions = await trader.broker.get_positions()
        account = await trader.broker.get_account()
        if account.mode.value != "paper" or account.equity <= 0:
            raise BrokerStateUncertain("Unreliable paper account")
        market = self.runtime.market_clock.status(self.now())
        if market.orders_allowed and (
            self.schedule.enabled
            or trader.positions
            or trader.status.state == PaperSessionState.RUNNING
        ):
            quote = await trader.market_data.get_quote("SPY")
            age = (self.now() - quote.timestamp).total_seconds()
            if age < 0 or age > self.settings.nancy_paper_stale_quote_seconds:
                raise MarketDataUnavailable("Benchmark quote is stale or future dated")
            if (self.schedule.enabled or trader.require_real_data) and quote.source != "alpaca":
                raise MarketDataUnavailable("Scheduled execution requires a real market feed")
        if {p.symbol for p in positions} != set(trader.positions):
            raise BrokerStateUncertain("Broker/database position symbols disagree")
        for position in positions:
            managed = trader.positions[position.symbol]
            if (
                abs(position.qty - managed.qty) > 1e-6
                or abs(position.avg_entry_price - managed.entry_price) > 0.01
            ):
                raise BrokerStateUncertain("Broker/database quantities or cost basis disagree")
        orders = await trader.broker.get_orders()
        if any(
            order.status.value in {"accepted", "submitted", "partially_filled"} for order in orders
        ):
            raise BrokerStateUncertain("Unreconciled open broker orders")
        if isinstance(trader.broker, AlpacaPaperBroker):
            clock = await trader.broker.get_market_clock()
            timestamp = datetime.fromisoformat(clock["timestamp"])
            if abs((self.now() - timestamp).total_seconds()) > 30:
                raise BrokerStateUncertain("Broker clock is stale")
            market = self.runtime.market_clock.status(self.now())
            if market.session == MarketSession.REGULAR and not clock.get("is_open"):
                raise BrokerStateUncertain("Broker clock disagrees with exchange calendar")
        return account

    async def pulse(self):
        async with self._lock:
            self.bind()
            now = self.now()
            self.last_pulse_at = now.isoformat()
            trader = self.runtime.paper_session
            market = self.runtime.market_clock.status(now)
            date_key = now.astimezone(EASTERN).date().isoformat()
            if trader.status.halt_latched or trader.status.state == PaperSessionState.HALTED:
                self.health = "halted"
                return self.status()
            try:
                # Health verification and position mutation must see the same portfolio.
                async with trader._state_lock:
                    await self.verify()
                self.health = "healthy"
                self.failure_count = 0
                self.last_error = None
            except Exception as exc:  # noqa: BLE001 - uncertain broker state must block entries
                self.health = "unreliable"
                self.failure_count += 1
                self.last_error = type(exc).__name__
                trader.status.entry_blockers = ["BROKER_UNRELIABLE: reconcile before resuming"]
                if trader.status.state == PaperSessionState.RUNNING:
                    trader.status.state = PaperSessionState.PAUSED
                    await trader._save_status(trader.broker.account)
                await self.repository.event(
                    "CONNECTION_FAILURE",
                    "Broker/account verification failed; new orders blocked",
                    "error",
                    error=type(exc).__name__,
                )
                # Uncertain order/portfolio state cannot safely reconnect itself.
                if isinstance(exc, BrokerStateUncertain):
                    await trader.emergency_halt("Startup reconciliation failed: " + str(exc))
                return self.status()
            if trader.status.entry_blockers:
                # Clear transient connection blocker, retaining every operator/risk blocker.
                trader.status.entry_blockers = [
                    b for b in trader.status.entry_blockers if not b.startswith("BROKER_UNRELIABLE")
                ]
                await trader._save_status(trader.broker.account)
                await self.repository.event(
                    "CONNECTION_RECOVERED", "Connection restored; explicit Resume required"
                )
            if not self.schedule.enabled or self.completed_date == date_key:
                return self.status()
            if self.hold_date == date_key and trader.status.state == PaperSessionState.STOPPED:
                return self.status()
            if market.regular_open is None or market.regular_close is None:
                return self.status()
            configured_start = datetime.combine(
                now.astimezone(EASTERN).date(), self.schedule.start_time, EASTERN
            )
            configured_end = datetime.combine(
                now.astimezone(EASTERN).date(), self.schedule.end_time, EASTERN
            )
            start = (
                configured_start
                if self.settings.nancy_allow_extended_hours_paper
                else max(configured_start, market.regular_open)
            )
            end = min(
                configured_end,
                market.regular_close - timedelta(minutes=self.schedule.close_buffer_minutes),
            )
            trader.require_real_data = True
            if start <= now < end and market.orders_allowed:
                if trader.status.state == PaperSessionState.STOPPED:
                    await trader.start()
                    await self.repository.event(
                        "SESSION_STARTED",
                        "Scheduled autonomous paper session started",
                        session_id=trader.status.session_id,
                    )
            elif now >= end:
                if trader.status.state in {PaperSessionState.RUNNING, PaperSessionState.PAUSED}:
                    if trader.positions and not market.orders_allowed:
                        await trader.emergency_halt(
                            "Autonomous loop failed closed: missed end-of-day exit; positions remain"
                        )
                        await self.repository.event(
                            "MISSED_EXIT",
                            "Market closed with open paper positions; recovery required",
                            "error",
                        )
                        return self.status()
                    await trader.stop(generate_report=True)
                    await self.repository.event(
                        "SESSION_COMPLETED", "Paper session closed and EOD report saved"
                    )
                    self.completed_date = date_key
                    iso = now.astimezone(EASTERN).isocalendar()
                    week_key = f"{iso.year}-{iso.week}"
                    if now.astimezone(EASTERN).weekday() == 4 and week_key != self.last_policy_week:
                        self.guard.evaluate(
                            await self.runtime.repository.list_journal(None, limit=10000)
                        )
                        self.last_policy_week = week_key
                        await self.repository.event(
                            "STRATEGY_POLICY_EVALUATED",
                            "Weekly paper strategy evidence evaluated",
                            disabled=list(self.guard.disabled),
                        )
                    await self.save()
            elif self.schedule.analysis_extended_hours and market.session in {
                MarketSession.PREMARKET,
                MarketSession.AFTER_HOURS,
            }:
                await self.runtime.daily_plan()
            return self.status()

    def status(self):
        trader = self.runtime.paper_session
        return {
            "mode": "paper_auto",
            "data_source": "alpaca" if self.settings.is_paper_configured else "demo",
            "broker": self.settings.nancy_paper_broker,
            "schedule": self.schedule.model_dump(mode="json"),
            "state": trader.status.state.value,
            "health": self.health,
            "last_error": self.last_error,
            "last_pulse_at": self.last_pulse_at,
            "failure_count": self.failure_count,
            "halt_latched": trader.status.halt_latched,
            "hold_date": self.hold_date,
            "completed_date": self.completed_date,
            "risk_profile": self.settings.nancy_risk_profile,
            "risk_limits": RISK_PROFILES[self.settings.nancy_risk_profile],
            "disabled_strategies": self.guard.disabled,
            "strategy_evaluations": self.guard.results,
            "live_manual_available": False,
            "live_auto_available": False,
            "limitations": [
                "Local broker uses simulated fills; scheduled execution requires real Alpaca data.",
                "Stops are managed by the backend; keep it running during the session.",
                "Run one backend worker. In-app events are persistent; external push delivery is not configured.",
            ],
        }

    async def _loop(self):
        while True:
            try:
                await self.pulse()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - supervisor errors latch a halt
                self.health = "unreliable"
                self.last_error = type(exc).__name__
                # Block entries in memory even if durable storage is unavailable.
                self.runtime.paper_session.status.state = PaperSessionState.HALTED
                self.runtime.paper_session.status.halt_latched = True
                try:
                    await self.runtime.paper_session.emergency_halt(
                        "Autonomous loop failed closed: " + type(exc).__name__
                    )
                    await self.repository.event(
                        "SUPERVISOR_HALTED",
                        "Autonomous supervisor halted",
                        "error",
                        error=type(exc).__name__,
                    )
                except Exception:
                    logging.getLogger(__name__).exception("Autonomous halt could not be persisted")
            delay = min(
                self.settings.nancy_autonomous_reconnect_max_seconds,
                self.settings.nancy_autonomous_health_interval_seconds
                * 2 ** min(self.failure_count, 5),
            )
            await asyncio.sleep(delay)

    async def shutdown(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.runtime.paper_session.shutdown()
