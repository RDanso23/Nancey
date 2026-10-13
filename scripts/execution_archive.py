"""Acquire/cache a real SIP session or month, convert Parquet, report honest readiness."""

import argparse
import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.domain.monthly import MonthlyRequest
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.execution_archive import MISSING_CAPABILITIES, acquisition_plan, convert_archive
from app.services.historical_ingestion import HistoricalDatasetIngestor, atomic_json
from app.services.historical_requests import resolve_cache_directory
from app.services.monthly_data import AlpacaHistoricalReader
from app.services.monthly_replay import MonthlyHistoricalReplay


async def main(args):
    settings = Settings()
    request = MonthlyRequest(month=args.month, session_date=args.session_date, validation_category="RETROSPECTIVE", scenario="baseline")
    plan = acquisition_plan(settings, request)
    runtime = SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=None)
    replay = MonthlyHistoricalReplay(runtime)
    output = resolve_cache_directory(args.output or settings.nancy_monthly_archive_dir) / request.month
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    summary = {"status": "INCOMPLETE", "request": request.model_dump(mode="json"), "real_simulation_passed": False, "official_validation": "INVALID", "net_pnl": None, "missing_capabilities": MISSING_CAPABILITIES, "datasets": []}
    try:
        async with AlpacaHistoricalReader(settings) as reader:
            ingestor = HistoricalDatasetIngestor(reader, args.datasets)
            queries = []
            for start, end, kinds in plan:
                for symbol in args.symbols.split(","):
                    for kind in kinds:
                        query = ingestor.query(symbol, kind, start, end, "sip")
                        queries.append(query)
                        info = await ingestor.download(symbol, kind, start, end) if args.download else ingestor.inspect(query)
                        summary["datasets"].append({"symbol": symbol, "kind": kind, "start": start.isoformat(), "status": info["status"], "records": info["record_count"]})
                        atomic_json(report_path, summary)  # retain acquisition progress on interruption
            manifest = convert_archive(ingestor, queries, output, request.month)
            settings.nancy_monthly_archive_dir = str(output.parent)
            preflight = await replay.preflight(request)
            summary.update(status=manifest["status"], event_count=manifest["event_count"], coverage=manifest["coverage"], archive_checksums=manifest["files"], ready=preflight["ready"], blockers=preflight["blockers"], request_metrics=dict(reader.manager.metrics), archive_directory=str(output))
    except (OSError, ValueError, RuntimeError) as exc:
        summary["error"] = str(exc)
    finally:
        atomic_json(report_path, summary)
    print({k: v for k, v in summary.items() if k not in {"datasets", "coverage"}})
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--month", default="2026-09")
    parser.add_argument("--session-date", type=date.fromisoformat)
    parser.add_argument("--symbols", default="SPY")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--datasets", default="historical-cache/datasets")
    parser.add_argument("--output")
    parser.add_argument("--report", default="reports/execution-archive/verification.json")
    asyncio.run(main(parser.parse_args()))
