"""Passive runtime boundary capture with separate, explicit recording admission."""

import asyncio
import functools
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.domain.enums import PaperSessionState, TradingMode
from app.domain.monthly import canonical, fingerprint
from app.services.forward_store import ForwardStore
from app.services.historical_requests import resolve_cache_directory
from app.services.monthly_checkpoint import EXCLUDED, encode
from app.services.monthly_replay import freeze_production

BOUNDARY = ContextVar("nancy_evidence_boundary", default=None)


def component_state(component, name):
    return encode({k: v for k, v in vars(component).items() if k not in EXCLUDED[name] and not callable(v)})


def semantic(value):
    value = canonical(value)
    if isinstance(value, dict):
        ignored = {"id", "session_id", "journal_id", "client_order_id", "composite_id", "timestamp", "updated_at", "created_at", "checked_at", "first_seen_at", "last_seen_at", "generated_at", "retrieval_timestamp", "as_of_america_new_york"}
        return {k: semantic(v) for k, v in value.items() if k not in ignored}
    if isinstance(value, list):
        return [semantic(v) for v in value]
    return value


def decision_projection(result, alpha, raw):
    return semantic({"decision": result, "features": alpha.features, "assessments": alpha.last_assessments, "raw_signals": raw})


class ForwardRecorder:
    def __init__(self, runtime, root=None):
        self.runtime, self.settings = runtime, runtime.settings
        self.root = Path(root) if root else resolve_cache_directory(self.settings.nancy_phase14_dir)
        self.store = ForwardStore(self.root, self.settings, self._fault_policy)
        self._bound = []
        self._frames = {}
        self._durations = []
        self._loop = None
        self.last_replay = None
        self.recovery_id = None
        self._provider = None
        self.bind()

    @property
    def active(self):
        return bool(self.store.metadata and self.store.metadata["state"] == "RECORDING")

    def _fault_policy(self, reason):
        if self.store.metadata and self.store.metadata["mode"] == "AUTHORIZED_PAPER_CAPTURE" and self._loop:
            def block():
                text = "Forward recorder fault: new entries blocked pending explicit review"
                if text not in self.runtime.paper_session.status.entry_blockers:
                    self.runtime.paper_session.status.entry_blockers.append(text)
            self._loop.call_soon_threadsafe(block)

    def emit(self, kind, payload):
        return self.store.emit(kind, payload, BOUNDARY.get())

    def capture(self, kind, factory):
        try:
            return self.emit(kind, factory())
        except Exception as exc:  # noqa: BLE001 - instrumentation faults must not rewrite behavior
            self.store.fault(f"Recording boundary unavailable: {type(exc).__name__}")
            return None

    def _wrap_async(self, owner, name, category):
        original = getattr(owner, name, None)
        if not callable(original):
            return
        @functools.wraps(original)
        async def wrapped(*args, **kwargs):
            call = str(uuid4())
            metadata = self.store.metadata
            blocked = metadata and (metadata["mode"] == "OBSERVATION_ONLY" and metadata["state"] != "STOPPED" or metadata["state"] == "FAULT")
            if category == "paper" and name == "submit_order" and blocked:
                from app.domain.enums import OrderSide, OrderStatus

                order = args[0] if args else kwargs["order"]
                if metadata["mode"] == "OBSERVATION_ONLY" or order.side == OrderSide.BUY:
                    result = order.model_copy(deep=True)
                    result.status = OrderStatus.REJECTED
                    result.rejection_reason = "OBSERVATION_ONLY_OR_RECORDING_FAULT: no new order authorization"
                    self.capture(category+".result", lambda: {"call_id": call, "method": name, "value": encode(result), "broker_submitted": False})
                    return result
            if not self.active:
                return await original(*args, **kwargs)
            self.capture(category+".call", lambda: {"call_id": call, "method": name, "arguments": encode(args), "keywords": encode(kwargs)})
            try:
                result = await original(*args, **kwargs)
            except Exception as exc:
                self.emit(category+".result", {"call_id": call, "method": name, "error": type(exc).__name__})
                raise
            self.capture(category+".result", lambda: {"call_id": call, "method": name, "value": encode(result)})
            return result
        self._bound.append((owner, name, original))
        setattr(owner, name, wrapped)

    def bind(self):
        if self._provider is self.runtime.market_data:
            return
        if self._provider is not None:
            self.store.fault("Runtime provider/scanner replacement interrupted coverage")
            raise ValueError("Restart backend before binding changed runtime inputs")
        self._provider = self.runtime.market_data
        provider = self.runtime.market_data
        provider.evidence_observer = self.emit
        for name in ("get_quote", "get_quotes_bulk", "get_bars", "_get_bars_rest", "list_tradable_symbols", "capability"):
            self._wrap_async(provider, name, "input")
        for name in ("update_realtime_quote", "update_realtime_trade", "append_realtime_bar", "seed_realtime_bars"):
            original = getattr(provider, name, None)
            if not callable(original):
                continue
            def cache(*args, _original=original, _name=name, **kwargs):
                if self.active:
                    self.capture("cache.update", lambda: {"method": _name, "arguments": encode(args), "keywords": encode(kwargs)})
                return _original(*args, **kwargs)
            self._bound.append((provider, name, original))
            setattr(provider, name, cache)
        scanner = self.runtime.scanner
        original_raw = scanner.scan_raw
        async def raw(*args, **kwargs):
            result = await original_raw(*args, **kwargs)
            frame = self._frames.get(BOUNDARY.get())
            if frame is not None:
                frame["raw"] = canonical(result[0])
                self.emit("strategy.raw_signals", {"signals": result[0], "symbols_scanned": result[1]})
            return result
        self._bound.append((scanner, "scan_raw", original_raw))
        scanner.scan_raw = raw
        original_clock = scanner.composite_engine.now_provider
        def clock():
            value = original_clock()
            if self.active:
                self.emit("clock.read", {"value": value})
            return value
        self._bound.append((scanner.composite_engine, "now_provider", original_clock))
        scanner.composite_engine.now_provider = clock
        original_now = getattr(scanner, "_now", None)
        if callable(original_now):
            def scanner_now():
                value = original_now()
                if self.active:
                    self.emit("clock.scanner", {"value": value})
                return value
            self._bound.append((scanner, "_now", original_now))
            scanner._now = scanner_now
        self._wrap_scan(scanner, "scan_snapshot")
        self._wrap_scan(scanner, "scan_symbol")
        risk = self.runtime.risk
        approve = risk.approve_trade
        def approved(*args, **kwargs):
            if not self.active:
                return approve(*args, **kwargs)
            scope = str(uuid4())
            token = BOUNDARY.set(scope)
            try:
                self.capture("risk.begin", lambda: {"arguments": encode(args), "keywords": encode(kwargs), "alpha": component_state(self.runtime.alpha, "alpha")})
                result = approve(*args, **kwargs)
                self.emit("risk.end", {"value": result})
                return result
            finally:
                BOUNDARY.reset(token)
        self._bound.append((risk, "approve_trade", approve))
        risk.approve_trade = approved
        broker = self.runtime.broker
        broker.evidence_observer = self.emit
        for name in ("submit_order", "get_order", "cancel_order", "cancel_all_orders", "get_account", "get_positions", "list_orders"):
            self._wrap_async(broker, name, "paper")
        trader = self.runtime.paper_session
        original_policy = trader.strategy_policy
        async def policy(opportunity):
            existing = await original_policy(opportunity) if original_policy else None
            if existing:
                return existing
            if self.store.metadata and self.store.metadata["state"] not in {"STOPPED"} and self.store.metadata["mode"] == "OBSERVATION_ONLY":
                return "OBSERVATION_ONLY_RECORDING: no new paper entries authorized"
            return None
        self._bound.append((trader, "strategy_policy", original_policy))
        trader.strategy_policy = policy
        for name in ("tick", "_consider_entry", "_manage_positions", "_save_status"):
            self._wrap_async(trader, name, "decision")
        for name in ("pulse", "verify"):
            self._wrap_async(self.runtime.autonomy, name, "supervisor")
        for name in ("append_journal", "update_journal", "upsert_position", "close_position", "save_eod_report"):
            self._wrap_async(self.runtime.repository, name, "journal")

    def _wrap_scan(self, scanner, name):
        original = getattr(scanner, name, None)
        if not callable(original):
            return
        async def scan(*args, **kwargs):
            if not self.active:
                return await original(*args, **kwargs)
            started = time.monotonic()
            scope = str(uuid4())
            concurrent = bool(self._frames)
            self._frames[scope] = {"raw": [], "concurrent": concurrent}
            if concurrent:
                for frame in self._frames.values():
                    frame["concurrent"] = True
            token = BOUNDARY.set(scope)
            try:
                self.capture("scan.begin", lambda: {"method": name, "arguments": encode(args), "keywords": encode(kwargs), "clock": datetime.now(UTC),
                    "market_session": scanner.market_clock.status(), "alpha": component_state(self.runtime.alpha, "alpha"), "scanner": component_state(scanner, "scanner")})
                result = await original(*args, **kwargs)
                self.capture("scan.end", lambda: {"projection": decision_projection(result, self.runtime.alpha, self._frames[scope]["raw"]), "concurrent": self._frames[scope]["concurrent"]})
                return result
            except Exception as exc:
                self.emit("scan.error", {"type": type(exc).__name__})
                raise
            finally:
                self._frames.pop(scope, None)
                BOUNDARY.reset(token)
                self._durations.append(time.monotonic()-started)
                self._durations = self._durations[-100:]
        self._bound.append((scanner, name, original))
        setattr(scanner, name, scan)

    async def initialize(self):
        manifests = sorted(self.store.root.glob("*/manifest.json"), key=lambda p: p.stat().st_mtime)
        if manifests:
            last = self.store.manifest(manifests[-1].parent.name)
            if last["state"] == "RECORDING":
                await asyncio.to_thread(self.store.verify, last["id"])
                self.recovery_id = last["id"]
            else:
                self.store.metadata = last

    async def start(self, request):
        if self.settings.nancy_live_trading_enabled or self.runtime.trading_mode != TradingMode.PAPER:
            raise ValueError("Forward recording only binds the locked paper runtime")
        if request.mode == "AUTHORIZED_PAPER_CAPTURE" and not request.confirm_paper_capture:
            raise ValueError("Explicit paper capture confirmation required; this does not start paper trading")
        if request.mode == "OBSERVATION_ONLY" and (self.runtime.paper_session.status.state == PaperSessionState.RUNNING or self.runtime.paper_session.positions or self.runtime.autonomy.schedule.enabled):
            raise ValueError("Observation-only requires stopped/paused empty paper and disabled schedule; recorder will not change them")
        if request.mode == "OBSERVATION_ONLY" and await self.runtime.broker.get_positions():
            raise ValueError("Observation-only requires verified empty broker positions")
        self.bind()
        self._loop = asyncio.get_running_loop()
        frozen = freeze_production(self.settings, self.runtime.alpha)
        frozen["model_hash"] = fingerprint(component_state(self.runtime.alpha, "alpha"))
        frozen["feed"] = self.settings.nancy_realtime_market_data_feed
        frozen["broker"] = self.settings.nancy_paper_broker
        frozen["data_source"] = "alpaca" if self.settings.is_paper_configured else "demo_or_unconfigured_provider"
        self.store.start(frozen, request.mode, self.recovery_id)
        self.recovery_id = None
        self.capture("recording.initial_state", lambda: {"paper_status": self.runtime.paper_session.status, "universe_cache": getattr(self.runtime.market_data, "_discovery_symbols", []), "quote_cache": getattr(self.runtime.market_data, "_realtime_quotes", {}), "bar_cache": {k: list(v) for k, v in getattr(self.runtime.market_data, "_realtime_bars", {}).items()}})
        await asyncio.to_thread(self.store.flush)
        if self.active and request.mode == "AUTHORIZED_PAPER_CAPTURE":
            self.runtime.paper_session.status.entry_blockers = [b for b in self.runtime.paper_session.status.entry_blockers if b != "Forward recorder fault: new entries blocked pending explicit review"]
        return self.status()

    async def stop(self):
        if self.recovery_id:
            value = self.store.manifest(self.recovery_id)
            verified = await asyncio.to_thread(self.store.verify, self.recovery_id)
            value.update(state="STOPPED", restart_gap=True, event_count=verified["event_count"], head=verified["head"])
            value["warnings"].append("Recording abandoned after restart; feed continuity not verified")
            self.store.metadata = value
            self.store._save()
            self.recovery_id = None
            return self.status()
        if not self.store.metadata:
            raise ValueError("No active recording")
        self.emit("recorder.stop", {"reason": "explicit_user_stop"})
        await asyncio.to_thread(self.store.flush, True)
        return self.status()

    def status(self):
        if self._provider is not self.runtime.market_data:
            self.store.fault("Runtime input replacement: recording coverage incomplete")
        metadata = self.store.metadata
        if not metadata:
            return {"state": "RECOVERY_REQUIRED" if self.recovery_id else "IDLE", "mode": "OBSERVATION_ONLY", "session_id": self.recovery_id, "event_count": 0, "warnings": [], "official_validation": "INVALID", "last_replay": self.last_replay}
        with self.store._metadata_lock:
            return {"state": metadata["state"], "mode": metadata["mode"], "session_id": metadata["id"], "feed": metadata["frozen"]["feed"], "data_source": metadata["frozen"].get("data_source", "unknown"), "event_count": metadata["event_count"], "queue_depth": self.store._queue.qsize(), "last_received_at": metadata.get("last_received_at"), "warnings": list(metadata["warnings"]), "type_counts": metadata["type_counts"].copy(), "official_validation": "INVALID", "last_replay": self.last_replay,
                "storage_bytes": sum(p.stat().st_size for p in self.store.directory(metadata["id"]).glob("*") if p.is_file()), "coverage": self.coverage(metadata), "maximum_observed_scan_seconds": max(self._durations, default=None), "capture_max_ms": self.store.capture_max_ns/1e6}

    @staticmethod
    def coverage(metadata):
        counts = metadata["type_counts"]
        def present(*names):
            return "PARTIAL" if any(counts.get(name) for name in names) else "MISSING"
        return {"market_data": present("market.raw"), "feed_identity": "VERIFIED" if metadata["frozen"].get("feed") else "MISSING", "snapshot": present("provider.snapshot.response"), "universe_scanner": present("universe.response", "scan.begin"), "decisions": present("scan.end", "risk.end"), "model_configuration": "VERIFIED", "scheduler": present("supervisor.call"), "halt_status": present("market.type.s", "market.type.l"), "corporate_actions": "MISSING", "paper_orders": "NOT_APPLICABLE" if metadata["mode"] == "OBSERVATION_ONLY" else present("paper.http"), "restart_continuity": "PARTIAL", "timestamps": "PARTIAL"}

    async def shutdown(self):
        if self.store._thread and self.store._thread.is_alive():
            self.emit("recorder.shutdown", {"reason": "backend_shutdown"})
            await asyncio.to_thread(self.store.flush, True)
