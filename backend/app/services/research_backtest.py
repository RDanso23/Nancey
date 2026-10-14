"""Independent frozen research engine; missing execution evidence yields diagnostics only."""

import asyncio
import copy
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from app.adapters.market_data.monthly import MonthlyTapeProvider
from app.adapters.market_data.research import ResearchTape, research_trade_index
from app.domain.enums import TradingMode
from app.domain.monthly import SCENARIOS, canonical, fingerprint
from app.domain.research import RESEARCH_MODE, RESEARCH_WARNING, ResearchRequest
from app.domain.schemas import AccountSnapshot
from app.persistence.evidence import IsolatedResearchRepository
from app.services.alpha_profit_v4 import AlphaProfitV4RiskManager, build_v4_alpha_scanner
from app.services.alpha_profit_v4_validation import WalkForwardAlphaProfitV4Brain
from app.services.historical_ingestion import HistoricalDatasetIngestor
from app.services.historical_requests import resolve_cache_directory
from app.services.market_clock import EASTERN
from app.services.monthly_checkpoint import capture, restore
from app.services.monthly_replay import (
    MonthlyHistoricalReplay,
    freeze_production,
)
from app.services.research_features import reconstruct_session


class ResearchBacktest(MonthlyHistoricalReplay):
    def __init__(self, runtime, root=None):
        self.root = Path(root) if root else resolve_cache_directory(runtime.settings.nancy_phase14_dir)
        super().__init__(runtime, IsolatedResearchRepository(self.root))
        self._prepared = None
        self._tape = None

    def _preflight(self, request, alpha=None):
        frozen = freeze_production(self.settings, alpha or self.runtime.alpha)
        frozen.update(validation_category="RETROSPECTIVE", model_provenance={"historically_out_of_sample": False, "warning": "Today's frozen learned state; post-period training may exist"})
        sessions = self._sessions(request)
        if not sessions:
            raise ValueError("No research exchange session")
        root = resolve_cache_directory(self.settings.nancy_monthly_archive_dir) / request.month
        ingestor = HistoricalDatasetIngestor(None, "historical-cache/datasets")
        blockers, artifacts, coverage = [], {}, []
        self.root.mkdir(parents=True, exist_ok=True)
        used = sum(p.stat().st_size for p in (self.root / "research").rglob("*") if p.is_file())
        if used >= self.settings.nancy_research_disk_budget_mb*1024**2 or shutil.disk_usage(self.root).free < self.settings.nancy_forward_min_free_mb*1024**2:
            raise ValueError("Research storage budget/free-space limit")
        if request.dates()[1] >= datetime.now(EASTERN).date():
            blockers.append("RESEARCH_RANGE_NOT_PAST")
        if request.universe_mode != "FIXED":
            blockers.append("POINT_IN_TIME_RESEARCH_UNIVERSE_UNAVAILABLE")
        tape = None
        try:
            raw = MonthlyTapeProvider.load(self.settings, root, sessions[0]["open"])
            if raw.manifest.get("real_data") is not True or raw.manifest.get("source") != "alpaca" or raw.manifest.get("feed") != request.research_feed:
                raise ValueError("Actual declared research feed required; no demo/substitution")
            frozen["data_manifest_sha256"] = fingerprint(raw.manifest)
            for day in sessions:
                for symbol in request.symbols:
                    directory = self.root / "research" / "features" / day["date"] / symbol
                    try:
                        feature = reconstruct_session(self.settings, ingestor, root, datetime.fromisoformat(day["date"]).date(), symbol, directory, tape=raw, feed=request.research_feed)
                        query = ingestor.query(symbol, "trades", day["open"], day["close"], request.research_feed)
                        estimated = ingestor.inspect(query)["record_count"]*800
                        if shutil.disk_usage(self.root).free < estimated+self.settings.nancy_forward_min_free_mb*1024**2:
                            raise ValueError("Insufficient free space for bounded research print index")
                        prints = research_trade_index(ingestor, query, directory)
                        quote_report = ingestor.inspect(ingestor.query(symbol, "quotes", day["open"], day["close"], request.research_feed))
                        if quote_report["status"] != "DOWNLOAD_COMPLETE" or quote_report["record_count"] == 0:
                            raise ValueError("Complete real quotes missing")
                        artifacts[(day["date"], symbol)] = {"date": day["date"], "directory": str(directory), "features": feature, "prints": prints, "quotes_sha256": quote_report["dataset_sha256"]}
                        coverage.append({"date": day["date"], "symbol": symbol, "features": feature["comparison"], "trade_records": prints["records"], "price_eligible_research_prints": prints["eligible"], "quotes": quote_report["record_count"], "hashes": {"features": feature["file"]["sha256"], "prints": prints["sha256"], "quotes": quote_report["dataset_sha256"]}})
                    except (OSError, ValueError, KeyError, RuntimeError) as exc:
                        blockers.append(f"{day['date']} {symbol}: {type(exc).__name__}: {exc}")
            if len(artifacts) == len(sessions)*len(request.symbols) and request.universe_mode == "FIXED":
                tape = ResearchTape(raw, request, artifacts, sessions[0]["open"])
            for benchmark in ("SPY", "QQQ"):
                if any((day["date"], benchmark) not in artifacts for day in sessions):
                    blockers.append(f"MISSING_{benchmark}_BENCHMARK_DATA: production relative-strength paths limited")
        except (OSError, ValueError, KeyError) as exc:
            blockers.append(f"REAL_RESEARCH_DATA_UNAVAILABLE: {type(exc).__name__}: {exc}")
        # Neither existing manifest assertions nor request controls enroll reference coverage.
        blockers.extend(["MISSING_HALT_LULD_COVERAGE: unsupported sessions cannot execute", "UNSUPPORTED_CORPORATE_ACTION_COVERAGE: no enrolled reference/entitlement adapter"])
        if request.volume_approximation == "NONE":
            blockers.append("MISSING_PRODUCTION_SNAPSHOT_VOLUMES: no research approximation authorized")
        if not request.allow_final_rest_warmup:
            blockers.append("FINAL_REST_WARMUP_NOT_AUTHORIZED")
        frozen.update(research_feed=request.research_feed.upper(), production_feed=self.settings.nancy_realtime_market_data_feed.upper(), production_feed_parity=request.research_feed == self.settings.nancy_realtime_market_data_feed,
            research_universe={"mode": request.universe_mode, "symbols": request.symbols, "production_universe_parity": False, "survivorship_bias": "User-selected symbols; no historical listing/delisting membership proof"},
            research_assumptions={"bar_publication_delay_ms": request.bar_publication_delay_ms, "data_delivery_delay_ms": request.data_delivery_delay_ms, "volume_approximation": request.volume_approximation, "final_rest_warmup": request.allow_final_rest_warmup, "rules_asof_session_proven": False},
            coverage=coverage, financial_eligibility=False,
            strategy_controls={"disabled": copy.deepcopy(getattr(getattr(getattr(self.runtime, "autonomy", None), "guard", None), "disabled", {})), "schedule": canonical(getattr(getattr(self.runtime, "autonomy", None), "schedule", None))})
        self._prepared = (frozen, sessions, tape, list(dict.fromkeys(blockers)))
        return self._prepared

    async def preflight(self, request):
        frozen, sessions, tape, blockers = await asyncio.to_thread(self._preflight, request, copy.deepcopy(self.runtime.alpha))
        return {"mode": RESEARCH_MODE, "warning": RESEARCH_WARNING, "official_validation": "INVALID", "ready": False, "diagnostics_available": tape is not None, "blockers": blockers, "freeze": self._public_freeze(frozen), "sessions": canonical(sessions), "alpaca_download_requests": 0}

    async def start(self, request, auto_loop=True):
        async with self._lock:
            if self.record and self.record["state"] in {"RUNNING", "PAUSED", "DIAGNOSTIC_RUNNING"}:
                raise ValueError("Stop current research before starting another")
            self._frozen_alpha = copy.deepcopy(self.runtime.alpha)
            await asyncio.to_thread(self._preflight, request, self._frozen_alpha)
            frozen, sessions, tape, blockers = self._prepared
            from uuid import uuid4

            self.record = {"id": str(uuid4()), "mode": RESEARCH_MODE, "state": "DIAGNOSTIC_RUNNING" if tape else "INCOMPLETE", "request": request.model_dump(mode="json"), "warning": RESEARCH_WARNING, "official_validation": "INVALID", "freeze": frozen,
                "sessions": canonical(sessions), "blockers": blockers, "starting_balance": request.starting_balance, "ending_balance": None, "net_pnl": None, "financial_run_completed": False, "diagnostic_complete": False, "session_index": 0,
                "diagnostics": {"attempted": 0, "evaluated": 0, "blocked": 0, "approximated": 0, "raw_strategy_detections": 0, "composites": 0, "input_failure_counts": {}, "decision_digest": "0"*64},
                "scenarios": {name: {"state": "INCOMPLETE", "assumptions": SCENARIOS[name].model_dump(), "ending_balance": None, "net_pnl": None, "metrics": None, "fills": [], "curve": []} for name in (SCENARIOS if request.scenario == "all" else [request.scenario])},
                "limitations": ["No complete halt/LULD or corporate-action reference coverage; all financial execution blocked", "Missing QQQ disables production relative-strength paths; never substituted with SPY", "Exchange-time delays and final-REST warmup are approximations, not original receipts", "RTH/prior-RTH volume approximation is not production dailyBar/prevDailyBar", "Equities only; no option/catalyst/news/SEC/macro proxies", "Diagnostic scans sample each completed minute, not the production realtime/scheduler driver", "Execution scenarios would run the frozen pipeline independently; downstream risk decisions may differ", "Fees are scenario assumptions, not quoted regulatory rates"]}
            self._tape, self._sessions_plan, self._active = tape, sessions, None
            self._frozen_settings = self.settings.model_copy(deep=True)
            frozen["initial_alpha"] = capture(self._frozen_alpha, "alpha")
            if tape:
                self._build_diagnostic()
                self._checkpoint_diagnostic()
            await self.repository.save(self.record)
            if tape and auto_loop:
                self._task = asyncio.create_task(self._loop())
            return self.status()

    def _build_diagnostic(self):
        alpha = WalkForwardAlphaProfitV4Brain(self._frozen_settings)
        alpha.__dict__.update(copy.deepcopy(self._frozen_alpha.__dict__))
        alpha.features.clear()
        alpha.last_assessments.clear()
        alpha.catalysts.clear()
        alpha._seen_events.clear()
        alpha.freeze_learning()
        self._diagnostic_alpha = alpha
        self._diagnostic_scanner = build_v4_alpha_scanner(self._tape, self._frozen_settings, alpha)
        self._diagnostic_scanner.market_clock = self._tape
        self._diagnostic_scanner.composite_engine.now_provider = self._tape.current_time
        self._diagnostic_account = AccountSnapshot(account_id="research-diagnostic-only", mode=TradingMode.RESEARCH_BACKTEST, equity=self.record["starting_balance"], cash=self.record["starting_balance"], buying_power=self.record["starting_balance"])
        self._diagnostic_risk = AlphaProfitV4RiskManager(self._frozen_settings, alpha)
        self._next_minute = 1

    async def step(self):
        async with self._lock:
            if not self.record or self.record["state"] not in {"DIAGNOSTIC_RUNNING", "PAUSED"} or not self._tape:
                return self.status()
            day = self._sessions_plan[self.record["session_index"]]
            request = ResearchRequest.model_validate(self.record["request"])
            clock = day["open"] + timedelta(minutes=self._next_minute, milliseconds=request.bar_publication_delay_ms)
            try:
                self._tape.set_clock(clock)
                before = sum(self._tape.failures.values())
                snapshot = await self._diagnostic_scanner.scan_snapshot(self._diagnostic_account, [], self._diagnostic_risk.snapshot(self._diagnostic_account, []).score, len(request.symbols))
                counts = self.record["diagnostics"]
                failed = sum(self._tape.failures.values()) > before
                counts["attempted"] += len(request.symbols)
                counts["blocked" if failed else "evaluated"] += len(request.symbols)
                counts["approximated"] += len(request.symbols) if not failed and request.volume_approximation != "NONE" else 0
                counts["raw_strategy_detections"] += snapshot.metrics.raw_strategy_signals
                counts["composites"] += len(snapshot.opportunities)
                counts["input_failure_counts"] = self._tape.failures.copy()
                decisions = [{"symbol": o.symbol, "score": o.score, "confidence": o.confidence, "raw_signals": canonical(o.raw_strategy_signals), "decision": "EXECUTION_BLOCKED", "reasons": ["MISSING_HALT_LULD_COVERAGE", "UNSUPPORTED_CORPORATE_ACTION_COVERAGE"]} for o in snapshot.opportunities]
                counts["decision_digest"] = fingerprint({"prior": counts["decision_digest"], "clock": clock, "decisions": decisions, "input_failure_counts": counts["input_failure_counts"]})
                self.record["last_decisions"] = decisions
                self.record["pending_decision"] = {"tick": counts["attempted"], "clock": clock.isoformat(), "decisions": decisions, "raw_detection_count": snapshot.metrics.raw_strategy_signals, "feature_failures": self._tape.failures.copy(), "execution_allowed": False, "mode": RESEARCH_MODE}
                self.record["simulated_clock"] = clock.isoformat()
                self._next_minute += 1
                if self._next_minute > int((day["close"]-day["open"]).total_seconds()/60):
                    self.record["session_index"] += 1
                    self._next_minute = 1
                    if self.record["session_index"] == len(self._sessions_plan):
                        self.record.update(state="INCOMPLETE", diagnostic_complete=True)
            except Exception as exc:  # noqa: BLE001 - uncertain data/state fails closed
                self.record["state"] = "INCOMPLETE"
                self.record["blockers"].append(f"DIAGNOSTIC_FAILURE: {type(exc).__name__}: {exc}")
            self._checkpoint_diagnostic()
            await self.repository.save(self.record)
            return self.status()

    def _checkpoint_diagnostic(self):
        state = {"clock": self._tape.clock.isoformat(), "next_minute": self._next_minute, "failures": self._tape.failures, "alpha": capture(self._diagnostic_alpha, "alpha"), "scanner": capture(self._diagnostic_scanner, "scanner")}
        self.record["checkpoint"] = {"version": 1, "state": state, "sha256": fingerprint(state)}

    async def initialize(self):
        self.record = await self.repository.latest()
        if self.record and self.record["state"] in {"DIAGNOSTIC_RUNNING", "PAUSED"}:
            try:
                request = ResearchRequest.model_validate(self.record["request"])
                stored = copy.deepcopy(self.record)
                frozen, sessions, tape, _ = await asyncio.to_thread(self._preflight, request)
                for key in ("source_hash", "settings_hash", "data_manifest_sha256"):
                    if frozen[key] != stored["freeze"][key]:
                        raise ValueError("Research source/settings/data changed")
                state = stored["checkpoint"]["state"]
                if fingerprint(state) != stored["checkpoint"]["sha256"]:
                    raise ValueError("Research state checksum failed")
                self.record = stored
                self._frozen_settings = self.settings.model_copy(deep=True)
                self._frozen_alpha = copy.deepcopy(self.runtime.alpha)
                restore(self._frozen_alpha, "alpha", stored["freeze"]["initial_alpha"])
                self._tape, self._sessions_plan = tape, sessions
                self._build_diagnostic()
                self._tape.set_clock(datetime.fromisoformat(state["clock"]))
                self._tape.failures = state["failures"]
                self._next_minute = state["next_minute"]
                restore(self._diagnostic_alpha, "alpha", state["alpha"])
                restore(self._diagnostic_scanner, "scanner", state["scanner"])
                self.record.update(state="PAUSED", recovery="Restored diagnostics; explicit Resume required")
            except Exception as exc:  # noqa: BLE001 - never silently resume uncertain state
                self.record["state"] = "INCOMPLETE"
                self.record["blockers"].append(f"RESEARCH_RECOVERY_FAILED: {type(exc).__name__}: {exc}")
            await self.repository.save(self.record)

    async def control(self, action):
        async with self._lock:
            if not self.record:
                raise ValueError("No research run")
            if action == "pause" and self.record["state"] == "DIAGNOSTIC_RUNNING":
                self.record["state"] = "PAUSED"
            elif action == "resume" and self.record["state"] == "PAUSED":
                self.record["state"] = "DIAGNOSTIC_RUNNING"
                if not self._task or self._task.done():
                    self._task = asyncio.create_task(self._loop())
            elif action in {"stop", "halt"} and self.record["state"] in {"DIAGNOSTIC_RUNNING", "PAUSED"}:
                self.record["state"] = "STOPPED" if action == "stop" else "HALTED"
            else:
                raise ValueError("Research control is invalid in current state")
            if self._tape:
                self._checkpoint_diagnostic()
            await self.repository.save(self.record)
            return self.status()

    async def _loop(self):
        while self.record and self.record["state"] in {"DIAGNOSTIC_RUNNING", "PAUSED"}:
            if self.record["state"] == "DIAGNOSTIC_RUNNING":
                await self.step()
            await asyncio.sleep(.01 if self.record["request"]["speed"] == "Instant" else .5)

    @staticmethod
    def _public_freeze(frozen):
        return {k: v for k, v in frozen.items() if k not in {"initial_alpha", "settings", "source_files", "evidence"}}

    def status(self):
        if not self.record:
            return {"mode": RESEARCH_MODE, "state": "IDLE", "warning": RESEARCH_WARNING, "official_validation": "INVALID", "net_pnl": None, "scenarios": {}, "blockers": []}
        value = copy.deepcopy(self.record)
        value.pop("checkpoint", None)
        value["freeze"] = self._public_freeze(value["freeze"])
        return canonical(value)
