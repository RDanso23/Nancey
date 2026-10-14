"""Zero-download evidence audit and research feature reconstruction; execution fails closed."""

import argparse
import asyncio
import copy
import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.adapters.market_data.alpaca import AlpacaBasicProvider
from app.config import Settings
from app.domain.monthly import MonthlyRequest
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.historical_evidence import cached_session_coverage
from app.services.historical_ingestion import HistoricalDatasetIngestor, atomic_json
from app.services.historical_requests import resolve_cache_directory
from app.services.monthly_replay import MonthlyHistoricalReplay
from app.services.research_features import ResearchFeatureReader, reconstruct_session


async def attempt_verified_session(preflight, request, runtime_url):
    attempt = {"requested": True, "started": False, "starting_balance": 2000, "mode": "RETROSPECTIVE_EXECUTION_REPLAY", "net_pnl": None}
    if not preflight.get("ready") or not (preflight.get("execution_evidence") or {}).get("execution_verified"):
        return {**attempt, "reason": "Required validation gates failed; no session/orders attempted"}
    # A diagnostic fresh brain is not authorization to run a different production model.
    from urllib.parse import urlparse

    import httpx

    url = urlparse(runtime_url)
    if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"} or url.path not in {"", "/"} or url.username or url.password or url.query or url.fragment:
        raise ValueError("Session authorization must target the local Nancy runtime")
    async with httpx.AsyncClient(base_url=runtime_url, timeout=30, follow_redirects=False) as client:
        response = await client.post("/api/monthly-replay/preflight", json=request.model_dump(mode="json"))
        response.raise_for_status()
        actual = response.json()
        if not actual.get("ready") or not (actual.get("execution_evidence") or {}).get("execution_verified"):
            return {**attempt, "reason": "Running production runtime preflight refused execution"}
        for key in ("source_hash", "settings_hash", "data_manifest_sha256"):
            if actual["freeze"].get(key) != preflight["freeze"].get(key):
                raise ValueError("Runtime code/settings/archive differs from audited input")
        started = await client.post("/api/monthly-replay/start", json=request.model_dump(mode="json"))
        started.raise_for_status()
        status = started.json()
        attempt.update(started=status.get("state") == "RUNNING", run_id=status.get("id"), state=status.get("state"))
        for _ in range(3600):
            if status.get("state") not in {"RUNNING", "PAUSED"}:
                break
            if status["state"] == "PAUSED":
                return {**attempt, "state": "PAUSED", "reason": "Explicit Resume required; no automatic recovery/halt override"}
            await asyncio.sleep(1)
            result = await client.get("/api/monthly-replay/status")
            result.raise_for_status()
            status = result.json()
            if status.get("id") != attempt["run_id"]:
                raise ValueError("Historical run identity changed during monitoring")
        else:
            stopped = await client.post("/api/monthly-replay/control/stop")
            stopped.raise_for_status()
            return {**attempt, "state": "STOPPED", "reason": "One-hour monitoring limit; no complete-session result"}
        return {**attempt, "state": status.get("state"), "completed": status.get("state") == "COMPLETED", "net_pnl": status.get("scenarios", {}).get("baseline", {}).get("net_pnl") if status.get("state") == "COMPLETED" else None}


def public_report(report):
    clean = copy.deepcopy(report)
    clean.pop("asof_diagnostic", None)
    if clean.get("research_features"):
        clean["research_features"].pop("file", None)
        clean["research_features"].get("comparison", {}).pop("mismatch_examples", None)
    clean.pop("local_output_directory", None)
    return clean


async def main(args):
    settings = Settings()
    request = MonthlyRequest(month=args.session_date.strftime("%Y-%m"), session_date=args.session_date, starting_balance=2000, scenario="baseline", validation_category="RETROSPECTIVE")
    # Offline preflight only: no app lifecycle, learner writes, paper reset or broker connectivity.
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=AlpacaBasicProvider(settings))
    replay = MonthlyHistoricalReplay(runtime)
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", args.symbol):
        raise ValueError("Invalid historical symbol")
    output = resolve_cache_directory(args.output) / args.session_date.isoformat() / args.symbol
    output.mkdir(parents=True, exist_ok=True)
    report = {"session_date": args.session_date.isoformat(), "symbol": args.symbol, "starting_balance": 2000, "mode": "HISTORICAL_EVIDENCE_AUDIT", "network_requests": 0, "alpaca_requests": 0, "real_simulation_passed": False, "official_validation": "INVALID", "net_pnl": None, "local_output_directory": str(output), "freeze_scope": "Offline diagnostic configuration, not the running production learned state"}
    try:
        archive = resolve_cache_directory(settings.nancy_monthly_archive_dir) / request.month
        ingestor = HistoricalDatasetIngestor(None, args.datasets)
        frozen, sessions, tape, blockers = replay._preflight(request)
        preflight = {"ready": not blockers, "blockers": blockers, "freeze": frozen, "execution_evidence": frozen.get("execution_evidence")}
        if tape is None:
            report.update(ready=False, blockers=blockers)
            raise ValueError("Verified execution archive unavailable; no research fallback")
        features = reconstruct_session(settings, ingestor, archive, args.session_date, args.symbol, output, tape=tape)
        report["research_features"] = features
        report.update(ready=preflight["ready"], blockers=preflight["blockers"], execution_evidence=preflight["execution_evidence"], source_manifest_sha256=preflight["freeze"].get("data_manifest_sha256"))
        report["audited_code"] = {key: frozen[key] for key in ("git_sha", "source_hash", "settings_hash")}
        report["cached_session_coverage"] = cached_session_coverage(tape, sessions)
        if args.asof:
            report["asof_diagnostic"] = ResearchFeatureReader(output).asof(args.symbol, args.asof)
        if args.attempt_session:
            report["session_attempt"] = await attempt_verified_session(preflight, request, args.runtime_url)
            report["real_simulation_passed"] = report["session_attempt"].get("completed", False)
            report["net_pnl"] = report["session_attempt"].get("net_pnl")
        else:
            report["session_attempt"] = {"requested": False, "started": False, "reason": "Diagnostic only; no financial backtest or execution session"}
        report["status"] = "EXECUTION_BLOCKED_RESEARCH_FEATURES_AVAILABLE" if not preflight["ready"] else "PREFLIGHT_READY"
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        report.update(status="EVIDENCE_AUDIT_FAILED_CLOSED", error=str(exc), ready=False)
    finally:
        atomic_json(output / "coverage-report.json", report)
        if args.public_report:
            path = Path(args.public_report)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(path, public_report(report))
    print(json.dumps({k: report.get(k) for k in ("status", "ready", "alpaca_requests", "real_simulation_passed", "net_pnl", "session_attempt", "blockers", "error")}, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-date", type=date.fromisoformat, default=date(2026, 9, 1))
    parser.add_argument("--symbol", default="SPY")
    parser.add_argument("--datasets", default="historical-cache/datasets")
    parser.add_argument("--output", default="historical-archives/evidence")
    parser.add_argument("--asof", help="Aware research clock, e.g. 2026-09-01T10:15:00-04:00")
    parser.add_argument("--attempt-session", action="store_true")
    parser.add_argument("--runtime-url", default="http://127.0.0.1:8000")
    parser.add_argument("--public-report", help="Write sanitized aggregate coverage metadata only")
    asyncio.run(main(parser.parse_args()))
