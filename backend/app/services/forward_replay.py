"""Recompute captured scan/risk boundaries offline; never submit broker orders."""

import json
from collections import defaultdict, deque
from datetime import datetime
from heapq import merge

from app.config import Settings
from app.domain.monthly import canonical, fingerprint
from app.domain.schemas import MarketSessionStatus
from app.services.alpha_profit_v4 import (
    AlphaProfitV4Brain,
    AlphaProfitV4RiskManager,
    build_v4_alpha_scanner,
)
from app.services.forward_recorder import decision_projection, semantic
from app.services.monthly_checkpoint import decode, restore


class RecordedInputs:
    def __init__(self, rows, clock, market):
        self.clock, self.market = clock, market
        self.results = defaultdict(deque)
        self.clocks = deque()
        self.scanner_clocks = deque()
        calls = {}
        for row in rows:
            payload = row["payload"]
            if row["kind"] == "clock.read":
                self.clocks.append(datetime.fromisoformat(payload["value"]))
            if row["kind"] == "clock.scanner":
                self.scanner_clocks.append(datetime.fromisoformat(payload["value"]))
            if row["kind"] == "input.call":
                calls[payload["call_id"]] = payload
            if row["kind"] == "input.result":
                call = calls.get(payload["call_id"])
                if call:
                    key = self.key(call["method"], decode(call["arguments"]), decode(call["keywords"]))
                    self.results[key].append((payload, row["received_at"]))

    @staticmethod
    def key(method, args, kwargs):
        return fingerprint({"method": method, "args": canonical(args), "kwargs": canonical(kwargs)})

    def current_time(self):
        if self.clocks:
            self.clock = self.clocks.popleft()
        return self.clock

    def status(self):
        return MarketSessionStatus.model_validate(self.market)

    def scanner_now(self):
        if not self.scanner_clocks:
            raise RuntimeError("Recorded scanner clock unavailable")
        return self.scanner_clocks.popleft()

    async def call(self, method, *args, **kwargs):
        key = self.key(method, args, kwargs)
        if not self.results[key]:
            raise RuntimeError("Recorded input call unavailable; no REST/demo fallback")
        payload, received = self.results[key].popleft()
        self.clock = datetime.fromisoformat(received)
        if payload.get("error"):
            raise RuntimeError("Recorded provider error: "+payload["error"])
        return decode(payload["value"])

    async def get_quote(self, *args, **kwargs):
        return await self.call("get_quote", *args, **kwargs)

    async def get_bars(self, *args, **kwargs):
        return await self.call("get_bars", *args, **kwargs)

    async def get_quotes_bulk(self, *args, **kwargs):
        return await self.call("get_quotes_bulk", *args, **kwargs)

    async def list_tradable_symbols(self, *args, **kwargs):
        return await self.call("list_tradable_symbols", *args, **kwargs)


def divergence(expected, actual, path="decision"):
    if isinstance(expected, dict) and isinstance(actual, dict):
        if expected.keys() != actual.keys():
            return path+".keys"
        for key in expected:
            found = divergence(expected[key], actual[key], path+"."+key)
            if found:
                return found
        return None
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return path+".length"
        for index, (left, right) in enumerate(zip(expected, actual)):
            found = divergence(left, right, path+f"[{index}]")
            if found:
                return found
        return None
    return None if expected == actual else path


async def replay_recording(recorder, session_id, max_boundaries=100):
    import asyncio

    if recorder.active and recorder.store.metadata["id"] == session_id:
        raise ValueError("Stop recording before deterministic verification/replay")
    verification = await asyncio.to_thread(recorder.store.verify, session_id)
    metadata = recorder.store.manifest(session_id)
    current = recorder.runtime.settings
    from app.services.monthly_replay import freeze_production
    if freeze_production(current, recorder.runtime.alpha)["source_hash"] != metadata["frozen"]["source_hash"]:
        raise ValueError("Recorded strategy source differs; no silent version substitution")
    values = metadata["frozen"]["settings"]
    settings = Settings(_env_file=None, **{k: v for k, v in values.items() if k in Settings.model_fields})
    settings.alpaca_paper_api_key = settings.alpaca_paper_secret_key = None
    settings.alpaca_live_api_key = settings.alpaca_live_secret_key = None
    report = {"mode": "FORWARD_DECISION_BOUNDARY_REPLAY", "session_id": session_id, "integrity": verification, "tested": 0, "matched": 0, "diverged": 0, "unsupported": 0, "match_rate": None, "first_divergence": None, "official_validation": "INVALID", "broker_orders_submitted": 0,
        "limitations": ["Captured decision-boundary replay, not full scheduler/event-queue replay", "Ephemeral IDs/audit timestamps excluded from comparison; original prices/features retained", "Paper lifecycle is recorded evidence, not independent fill/queue reproduction", "Only selected complete non-overlapping boundaries are evaluated"]}
    starts = merge(recorder.store.events(session_id, kind="scan.begin"), recorder.store.events(session_id, kind="risk.begin"), key=lambda row: row["sequence"])
    report["available_boundaries"] = 0
    for begin in starts:
        report["available_boundaries"] += 1
        if report["available_boundaries"] > max_boundaries:
            continue
        rows, size = [], 0
        iterator = recorder.store.events(session_id, scope=begin["scope"], sequence_start=begin["sequence"])
        try:
            for row in iterator:
                rows.append(row)
                size += len(json.dumps(row["payload"]))
                if len(rows) > 4096 or size > 32*1024**2:
                    raise ValueError("Recorded decision boundary exceeds bounded replay budget")
                if row["kind"] in {"scan.end", "risk.end"}:
                    break
        finally:
            iterator.close()
        payload = begin["payload"]
        alpha = AlphaProfitV4Brain(settings)
        restore(alpha, "alpha", payload["alpha"])
        alpha.settings = settings
        ends = [r for r in rows if r["kind"] in {"scan.end", "risk.end"}]
        if not ends or ends[-1]["payload"].get("concurrent"):
            report["unsupported"] += 1
            continue
        try:
            args, kwargs = decode(payload["arguments"]), decode(payload["keywords"])
            if begin["kind"] == "risk.begin":
                result = AlphaProfitV4RiskManager(settings, alpha).approve_trade(*args, **kwargs)
                expected, actual = semantic(ends[-1]["payload"]["value"]), semantic(result)
            else:
                provider = RecordedInputs(rows, datetime.fromisoformat(payload["clock"]), payload["market_session"])
                provider.settings = settings
                scanner = build_v4_alpha_scanner(provider, settings, alpha)
                scanner.market_clock = provider
                scanner.composite_engine.now_provider = provider.current_time
                restore(scanner, "scanner", payload["scanner"])
                scanner._now = provider.scanner_now
                raw = []
                original = scanner.scan_raw
                async def capture_raw(*a, _original=original, _raw=raw, **kw):
                    result = await _original(*a, **kw)
                    _raw.extend(canonical(result[0]))
                    return result
                scanner.scan_raw = capture_raw
                result = await getattr(scanner, payload["method"])(*args, **kwargs)
                expected = ends[-1]["payload"]["projection"]
                actual = decision_projection(result, alpha, raw)
                feature_inputs = [r for r in rows if r["kind"] == "feature.input"]
                feature_outputs = [r for r in rows if r["kind"] == "feature.output"]
                for inputs, outputs in zip(feature_inputs, feature_outputs, strict=True):
                    arguments = decode(inputs["payload"]["arguments"])
                    keywords = decode(inputs["payload"]["keywords"])
                    alpha.observe_market(*arguments, **keywords)
                    report["feature_transforms_tested"] = report.get("feature_transforms_tested", 0)+1
                    match = alpha.features[outputs["payload"]["symbol"]] == outputs["payload"]["values"]
                    report["feature_transforms_matched"] = report.get("feature_transforms_matched", 0)+int(match)
            path = divergence(expected, actual)
            report["tested"] += 1
            report["diverged" if path else "matched"] += 1
            if path and report["first_divergence"] is None:
                report["first_divergence"] = {"sequence": begin["sequence"], "boundary": begin["scope"], "path": path, "expected_sha256": fingerprint(expected), "recomputed_sha256": fingerprint(actual), "likely_cause": "Recorded inputs/model/clock differ from recomputed semantics; inspect private local boundary evidence"}
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            report["unsupported"] += 1
            if report["first_divergence"] is None:
                report["first_divergence"] = {"sequence": begin["sequence"], "error": type(exc).__name__, "likely_cause": str(exc)}
    report["match_rate"] = report["matched"]/report["tested"] if report["tested"] else None
    report["state"] = "COMPARED" if report["tested"] else "INSUFFICIENT_REPLAY_EVIDENCE"
    recorder.last_replay = report
    from app.services.historical_ingestion import atomic_json
    atomic_json(recorder.store.directory(session_id)/"replay-report.json", json.loads(json.dumps(canonical(report), allow_nan=False)))
    return report
