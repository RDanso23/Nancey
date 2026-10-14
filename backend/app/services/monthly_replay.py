"""Frozen monthly replay orchestrator; never constructs an external broker."""

import asyncio
import copy
import hashlib
import subprocess
from datetime import datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pandas as pd

from app.adapters.broker.monthly import MonthlyHistoricalBroker
from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.adapters.market_data.monthly import MonthlyTapeProvider
from app.domain.enums import PaperSessionState
from app.domain.execution import ExecutionIntelligenceEngine
from app.domain.monthly import SCENARIOS, canonical, fingerprint
from app.domain.monthly_performance import monthly_metrics
from app.persistence.journal import AnalyticsEngine
from app.persistence.monthly import MonthlyRunRepository
from app.persistence.monthly_audit import DiskMonthlyDecisionJournal
from app.services.alpha_discovery import DISCOVERY_SYMBOLS
from app.services.alpha_profit_v4 import (
    AlphaProfitV4PaperTrader,
    AlphaProfitV4RiskManager,
    build_v4_alpha_scanner,
)
from app.services.alpha_profit_v4_validation import WalkForwardAlphaProfitV4Brain
from app.services.historical_evidence import capability_report
from app.services.historical_requests import resolve_cache_directory
from app.services.market_clock import EASTERN, MarketClock
from app.services.monthly_checkpoint import capture, restore

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_KEYS = ("setup_stats", "strategy_stats", "_learned_trades", "shadow_setup_stats", "shadow_strategy_stats", "_learned_shadow_outcomes", "shadow_outcomes_recorded", "discovery_setup_stats", "discovery_strategy_stats", "discovery_global", "offline_setup_stats", "offline_strategy_stats", "_offline_seen", "offline_research_observations", "catalysts", "_seen_events")


def evidence_snapshot(alpha):
    result = {}
    for key in (*EVIDENCE_KEYS, "_discovery_executed_ids"):
        value = canonical(getattr(alpha, key, None))
        if isinstance(value, dict):
            value = {k: v for k, v in value.items() if v and (not isinstance(v, dict) or v.get("sample_size", 1) > 0)}
        result[key] = value
    return result


def freeze_production(settings, alpha):
    safe = settings.model_dump(mode="json", exclude={key for key in type(settings).model_fields if any(word in key.lower() for word in ("secret", "api_key", "password", "token"))})
    source = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / "backend" / "app").rglob("*.py")}
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    evidence = evidence_snapshot(alpha)
    return {"git_sha": sha, "settings_hash": fingerprint(safe), "settings": safe, "source_hash": fingerprint(source), "source_files": source, "evidence_hash": fingerprint(evidence), "evidence": evidence, "risk_profile": settings.nancy_risk_profile, "daily_entry_cap": min(4, settings.nancy_max_trades_per_day), "universe_rule": "SPY/QQQ + historical most-actives/movers + curated discovery fallback, frozen production ordering/limit", "parity": {"trader": "AlphaProfitV4PaperTrader", "risk": "AlphaProfitV4RiskManager", "scanner": "build_v4_alpha_scanner", "changes": ["Historical clock replaces wall time", "Offline event execution replaces broker execution", "All trade/shadow/offline learning frozen as requested", "Cash T+1 execution restriction; no leverage"], "known_production_limitations": ["Current scanner approximates daily/weekly trends from its existing intraday windows; preserved, not optimized", "Point-in-time dynamic screener membership requires an archived universe", "Current learned evidence requires availability proof predating September", "Historical options contracts unavailable; equities only; options-family technical signals are not option contract trades", "Historical regimes unavailable unless independently archived; never inferred from future day-end prices"]}}


class MonthlyHistoricalReplay:
    def __init__(self, runtime, repository=None):
        self.runtime = runtime
        self.settings = runtime.settings
        self.repository = repository or MonthlyRunRepository()
        self.record = None
        self._task = None
        self._lock = asyncio.Lock()
        self._active = None

    async def initialize(self):
        self.record = await self.repository.latest()
        if self.record and self.record["state"] in {"RUNNING", "PAUSED"}:
            try:
                await self._recover()
                # Recovery is explicit: no automatic trading or emergency-halt resume.
                self.record["state"] = "PAUSED"
                self.record["recovery"] = "Exact historical state restored; explicitly Resume to continue"
            except Exception as exc:  # noqa: BLE001 - uncertain recovery must fail closed
                self._active = None
                self.record["state"] = "INCOMPLETE"
                self.record["official_validation"] = "INVALID"
                self.record["blockers"].append(f"Restart recovery failed closed: {type(exc).__name__}: {exc}")
            await self.repository.save(self.record)

    async def _recover(self):
        frozen = self.record["freeze"]
        current = freeze_production(self.settings, self.runtime.alpha)
        if any(frozen[key] != current[key] for key in ("source_hash", "settings_hash")):
            raise ValueError("Frozen source/settings changed")
        checkpoint = self.record.get("checkpoint")
        if not checkpoint or checkpoint.get("version") != 2 or checkpoint.get("sha256") != fingerprint(checkpoint.get("state")):
            raise ValueError("Missing or corrupt exact-state checkpoint")
        state = checkpoint["state"]
        self._frozen_settings = self.settings.model_copy(deep=True)
        self._frozen_alpha = copy.deepcopy(self.runtime.alpha)
        restore(self._frozen_alpha, "alpha", frozen["initial_alpha"])
        self._sessions_plan = [{**day, "open": datetime.fromisoformat(day["open"]), "close": datetime.fromisoformat(day["close"])} for day in self.record["sessions"]]
        directory = resolve_cache_directory(self.settings.nancy_monthly_archive_dir) / self.record["request"]["month"]
        self._tape = MonthlyTapeProvider.load(self._frozen_settings, directory, self._sessions_plan[0]["open"])
        if fingerprint(self._tape.manifest) != frozen["data_manifest_sha256"]:
            raise ValueError("Historical archive changed")
        self._scenario_names = list(self.record["scenarios"])
        self._scenario_index = state["scenario_index"]
        if not state["active"]:
            self._active = None
            return
        session_index = state["session_index"]
        self._build()
        self.record["session_index"] = session_index
        _, tape, broker, trader, journal, alpha = self._active
        tape.set_clock(datetime.fromisoformat(state["clock"]))
        broker.restore_state(state["broker"])
        journal.restore_snapshot(state["journal"])
        for obj, name in ((trader, "trader"), (alpha, "alpha"), (trader.scanner, "scanner")):
            restore(obj, name, state[name])
        if not self._sessions_plan[session_index]["open"] <= tape.clock <= self._sessions_plan[session_index]["close"]:
            raise ValueError("Historical checkpoint clock outside session")
        if trader.status.state == PaperSessionState.HALTED or trader.status.halt_latched:
            raise ValueError("Emergency halt remains latched")
        if trader.status.trades_today > frozen["daily_entry_cap"] or fingerprint(evidence_snapshot(alpha)) != state["evidence_hash"]:
            raise ValueError("Historical checkpoint risk/evidence mismatch")
        owned = {k: v.qty for k, v in broker.positions.items()}
        managed = {k: v.qty for k, v in trader.positions.items()}
        if owned != managed:
            raise ValueError("Historical managed/broker ownership mismatch")
        await broker.get_account()
        if not monthly_metrics(broker, journal.performance_entries(), self.record["scenarios"][self._active[0]]["curve"])["reconciliation"]["reconciled"]:
            raise ValueError("Historical checkpoint ledger mismatch")

    def _sessions(self, request):
        start, end = request.dates()
        exchange = MarketClock(self.settings).calendar
        return [{"date": d.date().isoformat(), "open": exchange.session_open(d).to_pydatetime(), "close": exchange.session_close(d).to_pydatetime()} for d in exchange.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))]

    def _preflight(self, request):
        snapshot = freeze_production(self.settings, self.runtime.alpha)
        snapshot["validation_category"] = request.validation_category
        snapshot["model_provenance"] = {
            "category": request.validation_category,
            "historically_out_of_sample": False,
            "authentic_preperiod_model_recovered": False,
            "warning": "Today's frozen model may contain post-period training; retrospective research only" if request.validation_category == "RETROSPECTIVE" else "Independent matching pre-period artifact and training provenance required",
        }
        snapshot["production_universe"] = {"curated_definition": list(DISCOVERY_SYMBOLS), "selection_limit": self.settings.nancy_realtime_symbol_limit, "requires_historical_screener": self.settings.is_paper_configured, "provider": type(self.runtime.market_data).__name__, "market_data_mode": self.settings.nancy_market_data_mode}
        snapshot["parity"]["changes"].append("Continuous historical week/month account baselines replace local PaperBroker daily P/L aliases")
        snapshot["parity"]["changes"].append("Clear present-day price, assessment and catalyst observation caches; rebuild only from historical observations")
        autonomy = getattr(self.runtime, "autonomy", None)
        snapshot["strategy_controls"] = {"disabled": copy.deepcopy(autonomy.guard.disabled) if autonomy else {}, "schedule": autonomy.schedule.model_dump(mode="json") if autonomy else None}
        sessions = self._sessions(request)
        if not sessions:
            raise ValueError("Requested date has no exchange session")
        blockers = []
        if self.settings.is_paper_configured and isinstance(self.runtime.market_data, AlpacaBasicProvider):
            blockers.append("Exact credential-enabled dynamic universe/realtime driver parity unavailable: archived intraday membership and event scheduling are required, not a fixed daily approximation")
        if request.dates()[1] >= datetime.now(EASTERN).date():
            blockers.append("Requested month is not completely in the past")
        tape = None
        directory = resolve_cache_directory(self.settings.nancy_monthly_archive_dir) / request.month
        try:
            tape = MonthlyTapeProvider.load(self.settings, directory, sessions[0]["open"])
        except (OSError, ValueError, KeyError) as exc:
            blockers.append(f"Real historical archive unavailable ({type(exc).__name__}). Need timestamped bars, quotes, trades for every frozen symbol/session and warmup; demo fallback prohibited.")
        if tape:
            m = tape.manifest
            evidence = capability_report(m, request.validation_category, self.settings)
            snapshot["execution_evidence"] = evidence
            if m.get("real_data") is True:
                blockers.append("Independent execution evidence unavailable: original publication/revision/delivery, complete halt/LULD receipts and corporate-action entitlement adapters are not enrolled; manifest quality flags cannot self-certify them")
                blockers.append("As-of production snapshot volume and universe/driver receipts unavailable; reconstructed regular-session features are research-only")
                if m.get("feed") != self.settings.nancy_realtime_market_data_feed:
                    blockers.append(f"Historical feed {m.get('feed')} differs from frozen production feed {self.settings.nancy_realtime_market_data_feed}; no silent feed substitution")
            snapshot["data_manifest_sha256"] = fingerprint(m)
            snapshot["historical_feed"] = m.get("feed")
            snapshot["data_file_checksums"] = copy.deepcopy(m.get("files", []))
            if m.get("source") not in {"alpaca", "licensed_archive"} or m.get("real_data") is not True:
                blockers.append("Unverified or demo data cannot be used")
            if m.get("source") == "licensed_archive":
                blockers.append("Non-Alpaca source requires an explicit production provenance adapter; source labels cannot be disguised")
            if m.get("month") != request.month or not m.get("files") or not tape._events:
                blockers.append("Archive month/files/tape do not cover requested run")
            quality = m.get("quality", {})
            for key in ("raw_unadjusted", "point_in_time_bars", "historical_halts_complete", "corporate_actions_complete"):
                if quality.get(key) is not True:
                    blockers.append(f"Historical capability missing: {key}")
            if tape.has_kind("corporate_action"):
                blockers.append("Relevant corporate actions found: adjustment/entitlement handling unsupported; affected symbols must not be traded")
            if m.get("universe_rule") != snapshot["universe_rule"]:
                blockers.append("Historical universe selection does not reproduce frozen production rules")
            proof = m.get("model_evidence", {})
            try:
                cutoff = datetime.fromisoformat(proof["available_at"])
                if cutoff.tzinfo is None or cutoff > sessions[0]["open"] or proof["sha256"] != snapshot["evidence_hash"]:
                    raise ValueError("invalid model provenance")
            except (KeyError, ValueError, TypeError):
                if request.validation_category == "HISTORICAL_AS_OF":
                    blockers.append("Frozen current Alpha model lacks a matching, pre-period evidence snapshot; future-trained/demo research cannot influence September")
            if request.validation_category == "HISTORICAL_AS_OF":
                blockers.append("Independent model artifact/training provenance not recovered; self-declared hashes/timestamps cannot establish Historical-As-Of authenticity")
            for day in sessions:
                members = m.get("universe", {}).get(day["date"], {})
                try:
                    availability = datetime.fromisoformat(members["available_at"])
                    if availability.tzinfo is None or availability > day["open"] or not members["symbols"]:
                        raise ValueError("future universe")
                except (KeyError, ValueError, TypeError):
                    blockers.append(f"{day['date']}: past-only production universe missing")
                    continue
                for symbol in members["symbols"]:
                    for kind in ("bar", "quote", "trade"):
                        count, minutes, previous_time, gap = 0, set(), day["open"], False
                        limit = self.settings.freshness_thresholds_seconds["quotes" if kind == "quote" else "trades"] if kind != "bar" else None
                        for event in tape.interval_events(symbol, kind, day["open"], day["close"]):
                            count += 1
                            if kind == "bar":
                                minutes.add(event.timestamp)
                            else:
                                if (event.timestamp - previous_time).total_seconds() > limit and not tape.halted(symbol, previous_time + timedelta(seconds=limit)):
                                    gap = True
                                previous_time = event.timestamp
                        if not count:
                            blockers.append(f"{day['date']} {symbol}: missing {kind}")
                        elif kind == "bar":
                            expected = int((day["close"] - day["open"]).total_seconds() / 60)
                            if len(minutes) != expected:
                                blockers.append(f"{day['date']} {symbol}: incomplete regular-session minute bars")
                        else:
                            if gap or (day["close"] - previous_time).total_seconds() > limit and not tape.halted(symbol, previous_time + timedelta(seconds=limit)):
                                blockers.append(f"{day['date']} {symbol}: {kind} continuity gap exceeds frozen freshness limit")
                    previous = {e.timestamp.astimezone(EASTERN).date() for e in tape._by_key.get((symbol, "bar"), []) if e.available_at < day["open"]}
                    if len(previous) < 20:
                        blockers.append(f"{day['date']} {symbol}: missing 20-session real volume warmup")
                    missing_sizes, missing_volumes = False, False
                    for q in tape.interval_events(symbol, "quote", day["open"], day["close"]):
                        missing_sizes |= "bid_size_shares" not in q.payload or "ask_size_shares" not in q.payload
                        missing_volumes |= "production_daily_volume" not in q.payload or "production_previous_daily_volume" not in q.payload
                    if missing_sizes:
                        blockers.append(f"{symbol}: missing historical quote size normalization/provenance")
                    if missing_volumes:
                        blockers.append(f"{symbol}: as-of production snapshot volume inputs unavailable; current signal semantics cannot be reproduced from final minute bars alone")
            for e in tape.kind_events("bar"):
                if e.payload.get("availability_proven") is not True:
                    blockers.append(f"{e.symbol}: minute-bar revision/availability evidence missing")
                    break
                if e.available_at < e.timestamp + timedelta(minutes=1):
                    blockers.append(f"{e.symbol}: full bar available before candle completion")
                    break
            if callable(getattr(self.runtime.market_data, "get_news_events", None)):
                blockers.append("Frozen production news feed is in use but matching point-in-time news adapter is unavailable")
        else:
            blockers.extend(["Historical halt and corporate-action coverage unavailable", "Historical production universe membership unavailable"])
            if request.validation_category == "HISTORICAL_AS_OF":
                blockers.append("Pre-September current-model evidence provenance unavailable")
        return snapshot, sessions, tape, list(dict.fromkeys(blockers))

    async def preflight(self, request):
        snapshot, sessions, tape, blockers = self._preflight(request)
        return {"ready": not blockers, "blockers": blockers, "freeze": snapshot, "sessions": canonical(sessions), "data": tape.manifest if tape else None, "execution_evidence": snapshot.get("execution_evidence")}

    async def start(self, request, auto_loop=True):
        async with self._lock:
            if self.record and self.record["state"] in {"RUNNING", "PAUSED"}:
                raise ValueError("Stop the active monthly replay before starting another")
            snapshot, sessions, tape, blockers = self._preflight(request)
            names = list(SCENARIOS) if request.scenario == "all" else [request.scenario]
            self.record = {"id": str(uuid4()), "mode": "MONTHLY_HISTORICAL_REPLAY", "state": "INCOMPLETE" if blockers else "RUNNING", "request": request.model_dump(), "freeze": snapshot, "blockers": blockers, "sessions": canonical(sessions), "session_index": 0, "simulated_clock": None, "broker_orders_transmitted": 0, "official_validation": "INVALID" if blockers else "NOT_OFFICIAL_RESEARCH", "scenarios": {name: {"state": "INCOMPLETE" if blockers else "PENDING", "assumptions": SCENARIOS[name].model_dump(), "metrics": None, "ending_balance": None, "net_pnl": None, "curve": [], "daily_reports": [], "risk_events": []} for name in names}, "limitations": ["Fees and slippage are disclosed estimates, not actual broker fees", "Quote/print liquidity does not reveal true queue position; conservative queue assumptions", "Historical sources must supply actual availability/revision times; final revised API bars alone do not prove no future leakage", "No options contract results, news/SEC/macro proxies or demo returns", "Exact-state restart recovery requires unchanged code/settings/archive; restores PAUSED, never silently resumes"]}
            self._tape = tape
            self.record["request"] = request.model_dump(mode="json")
            self._sessions_plan = sessions
            self._frozen_alpha = copy.deepcopy(self.runtime.alpha)
            snapshot["initial_alpha"] = capture(self._frozen_alpha, "alpha")
            self._frozen_settings = self.settings.model_copy(deep=True)
            self._scenario_names = names
            self._scenario_index = 0
            self._active = None
            if not blockers:
                self._checkpoint()
            await self.repository.save(self.record)
            if not blockers and auto_loop:
                self._task = asyncio.create_task(self._loop())
            return self.status()

    def status(self):
        if not self.record:
            return {"mode": "MONTHLY_HISTORICAL_REPLAY", "state": "IDLE", "scenarios": {}, "blockers": []}
        # Keep the polling response bounded; complete audit data is available via export.
        result = copy.deepcopy(self.record)
        result.pop("checkpoint", None)
        if result.get("freeze"):
            result["freeze"] = {k: v for k, v in result["freeze"].items() if k not in {"evidence", "source_files", "settings", "initial_alpha"}}
        for scenario in result["scenarios"].values():
            scenario["curve"] = scenario.get("curve", [])[-500:]
            scenario["journal"] = scenario.get("journal", [])[-30:]
            scenario["fills"] = scenario.get("fills", [])[-30:]
            scenario["orders"] = scenario.get("orders", [])[-30:]
            if scenario.get("metrics"):
                scenario["metrics"].pop("completed_trade_ledger", None)
        return result

    def _build(self):
        name = self._scenario_names[self._scenario_index]
        clock = self._sessions_plan[0]["open"]
        tape = self._tape.fork(clock)
        tape.settings = self._frozen_settings
        alpha = WalkForwardAlphaProfitV4Brain(self._frozen_settings)
        alpha.__dict__.update(copy.deepcopy(self._frozen_alpha.__dict__))
        alpha.settings = self._frozen_settings
        # Today's observation caches are not trained evidence and must not enter the past.
        alpha.features.clear()
        alpha.last_assessments.clear()
        alpha.catalysts.clear()
        alpha._seen_events.clear()
        alpha.freeze_learning()
        broker = MonthlyHistoricalBroker(tape, self.record["request"]["starting_balance"], SCENARIOS[name])
        scanner = build_v4_alpha_scanner(tape, self._frozen_settings, alpha)
        scanner.market_clock = tape
        scanner.composite_engine.now_provider = tape.current_time
        audit_root = resolve_cache_directory(self.settings.nancy_monthly_archive_dir) / "run-audits"
        run_id = str(UUID(self.record["id"]))
        journal = DiskMonthlyDecisionJournal(tape.current_time, audit_root / f"{run_id}-{name}.sqlite3")
        self.record["scenarios"][name]["audit_store"] = str(journal.path)
        trader = AlphaProfitV4PaperTrader(settings=self._frozen_settings, broker=broker, market_data=tape, scanner=scanner, risk=AlphaProfitV4RiskManager(self._frozen_settings, alpha), execution=ExecutionIntelligenceEngine(), repository=journal, analytics=AnalyticsEngine(), alpha=alpha, auto_loop=False)
        trader.require_real_data = True
        controls = self.record["freeze"].get("strategy_controls", {})
        async def strategy_policy(opportunity):
            return "STRATEGY_DISABLED: frozen production policy" if opportunity.strategy in controls.get("disabled", {}) else None
        trader.strategy_policy = strategy_policy
        def entry_schedule():
            schedule = controls.get("schedule")
            if not schedule or not schedule["enabled"]:
                return None
            market = tape.status()
            now = tape.current_time().astimezone(EASTERN)
            start = datetime.combine(now.date(), time.fromisoformat(schedule["start_time"]), EASTERN)
            end = min(datetime.combine(now.date(), time.fromisoformat(schedule["end_time"]), EASTERN), market.regular_close - timedelta(minutes=schedule["close_buffer_minutes"]))
            return None if max(start, market.regular_open) <= now < end else "Market closed for frozen paper entry window"
        trader.entry_schedule = entry_schedule
        self._active = (name, tape, broker, trader, journal, alpha)
        self.record["scenario"] = name
        self.record["session_index"] = 0

    async def step(self):
        async with self._lock:
            if not self.record or self.record["state"] not in {"RUNNING", "PAUSED"}:
                return self.status()
            try:
                await self._tick()
            except Exception as exc:  # noqa: BLE001 - data/state uncertainty invalidates this run
                self.record["state"] = "INCOMPLETE"
                self.record["official_validation"] = "INVALID"
                self.record["blockers"].append(f"Fail closed: {type(exc).__name__}: {exc}")
                if self._active:
                    name, _, broker, trader, _, _ = self._active
                    await broker.cancel_all_orders()
                    trader.status.state = PaperSessionState.HALTED
                    self.record["scenarios"][name]["state"] = "INCOMPLETE"
                    self.record["scenarios"][name]["ending_balance"] = None
                    self.record["scenarios"][name]["net_pnl"] = None
            if self.record["state"] in {"RUNNING", "PAUSED"}:
                self._checkpoint()
            await self.repository.save(self.record)
            return self.status()

    async def _tick(self):
        if self._active is None:
            self._build()
        name, tape, broker, trader, journal, alpha = self._active
        day = self._sessions_plan[self.record["session_index"]]
        result = self.record["scenarios"][name]
        if not trader.status.session_id:
            await trader.start()
        if tape.current_time() >= day["close"]:
            if trader.positions:
                raise RuntimeError("Unfilled closing orders leave overnight exposure; frozen production forbids it")
            account = await broker.get_account()
            day_result = {"date": day["date"], "ending_equity": account.equity, "trades_used": trader.status.trades_today, "daily_pnl": account.day_pnl, "risk_events": list(trader.status.risk_events)}
            result["daily_reports"].append(day_result)
            if self.record["session_index"] + 1 == len(self._sessions_plan):
                metrics = monthly_metrics(broker, journal.performance_entries(), result["curve"])
                if not metrics["reconciliation"]["reconciled"]:
                    raise RuntimeError("Monthly ledger failed reconciliation")
                result.update(state="COMPLETED", metrics=metrics, ending_balance=metrics["ending_balance"], net_pnl=metrics["net_pnl"])
                result["session_index"] = len(self._sessions_plan)
                self._scenario_index += 1
                self._active = None
                if self._scenario_index == len(self._scenario_names):
                    self.record["state"] = "COMPLETED"
                return
            self.record["session_index"] += 1
            day = self._sessions_plan[self.record["session_index"]]
            tape.set_clock(day["open"])
            # A risk/emergency halt never silently resumes on the next day.
            if trader.status.state == PaperSessionState.HALTED:
                raise RuntimeError("Frozen production risk halt remains latched; remaining month not executed")
        for symbol in await tape.list_tradable_symbols():
            if not tape.halted(symbol):
                await tape.get_quote(symbol)
                await tape.get_bars(symbol)
        if fingerprint(evidence_snapshot(alpha)) != self.record["freeze"]["evidence_hash"]:
            raise RuntimeError("Frozen Alpha learning evidence changed")
        await trader.tick()
        if trader.status.state == PaperSessionState.HALTED:
            raise RuntimeError("Frozen production emergency/risk halt reached; remaining month cannot silently resume")
        if trader.status.trades_today > self.record["freeze"]["daily_entry_cap"]:
            raise RuntimeError("Risk violation: daily trade cap exceeded")
        if fingerprint(evidence_snapshot(alpha)) != self.record["freeze"]["evidence_hash"]:
            raise RuntimeError("Frozen Alpha evidence changed during a decision")
        account = await broker.get_account()
        metrics = monthly_metrics(broker, journal.performance_entries(), result["curve"])
        if not metrics["reconciliation"]["reconciled"]:
            raise RuntimeError("Account/fill ledger mismatch")
        result.update(state="RUNNING", account=account.model_dump(mode="json"), positions=[p.model_dump(mode="json") for p in trader.positions.values()], orders=[o.model_dump(mode="json") for o in broker.orders.values()], fills=copy.deepcopy(broker.fills), journal=[e.model_dump(mode="json") for e in await journal.list_journal(limit=30)], risk_events=list(trader.status.risk_events), trades_used=trader.status.trades_today, nancy_state=trader.status.nancy_state.value, risk=trader.risk.snapshot(account, await broker.get_positions(), trader.status.trades_today).model_dump(mode="json"), opportunities=[o.model_dump(mode="json") for o in trader.scanner.latest_snapshot.opportunities], opportunity_accounting=journal.accounting())
        symbol = (await tape.list_tradable_symbols())[0]
        result["chart"] = [b.model_dump(mode="json") for b in await tape.get_bars(symbol)]
        result["chart_symbol"] = symbol
        result["simulated_clock"] = tape.current_time().isoformat()
        result["session_index"] = self.record["session_index"]
        point = {"date": day["date"], "timestamp": tape.current_time().isoformat(), "equity": account.equity}
        if result["curve"] and result["curve"][-1]["timestamp"][:16] == point["timestamp"][:16]:
            result["curve"][-1] = point
        else:
            result["curve"].append(point)
        self.record["simulated_clock"] = tape.current_time().isoformat()
        interval = self._frozen_settings.nancy_paper_loop_interval_seconds
        await broker.advance(min(day["close"], tape.current_time() + timedelta(seconds=interval)))

    def _checkpoint(self):
        if self._active is None:
            state = {"active": False, "scenario_index": self._scenario_index}
            self.record["checkpoint"] = {"version": 2, "state": state, "sha256": fingerprint(state)}
            return
        _, tape, broker, trader, journal, alpha = self._active
        state = {"active": True, "clock": tape.current_time().isoformat(), "scenario_index": self._scenario_index, "session_index": self.record["session_index"], "broker": copy.deepcopy(broker.snapshot_state()), "evidence_hash": fingerprint(evidence_snapshot(alpha))}
        state["journal"] = journal.snapshot()
        for obj, name in ((trader, "trader"), (alpha, "alpha"), (trader.scanner, "scanner")):
            state[name] = capture(obj, name)
        self.record["checkpoint"] = {"version": 2, "state": state, "sha256": fingerprint(state)}

    async def control(self, action):
        async with self._lock:
            if not self.record:
                raise ValueError("No monthly run")
            if action == "pause" and self.record["state"] == "RUNNING":
                self.record["state"] = "PAUSED"
            elif action == "resume" and self.record["state"] == "PAUSED":
                self.record["state"] = "RUNNING"
                if not self._task or self._task.done():
                    self._task = asyncio.create_task(self._loop())
            elif action in {"stop", "halt"} and self.record["state"] in {"RUNNING", "PAUSED"}:
                self.record["state"] = "STOPPED" if action == "stop" else "HALTED"
                self.record["official_validation"] = "INVALID"
                self.record["blockers"].append("Month interrupted by user; no complete-month profitability result")
                if self._active:
                    await self._active[2].cancel_all_orders()
                    self._active[3].status.state = PaperSessionState.HALTED
            else:
                raise ValueError("Action is not valid in current monthly state; emergency halt cannot resume")
            if self._active:
                self._checkpoint()
            await self.repository.save(self.record)
            return self.status()

    async def _loop(self):
        while self.record and self.record["state"] in {"RUNNING", "PAUSED"}:
            if self.record["state"] == "RUNNING":
                await self.step()
            speed = self.record["request"]["speed"]
            delay = .001 if speed == "Instant" else self.settings.nancy_paper_loop_interval_seconds / int(speed[:-1])
            await asyncio.sleep(delay if self.record["state"] == "RUNNING" else .2)

    async def shutdown(self):
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
