"""Read-only recovery, coverage inventory and model audit; no broker construction."""

import argparse
import asyncio
import json
from datetime import UTC, datetime, time
from pathlib import Path

from app.config import Settings
from app.domain.monthly import MonthlyRequest, canonical
from app.services.alpha_discovery import DISCOVERY_SYMBOLS
from app.services.historical_ingestion import HistoricalDatasetIngestor, atomic_json
from app.services.market_clock import EASTERN, MarketClock
from app.services.model_provenance import audit_git_history
from app.services.monthly_data import AlpacaHistoricalReader

ROOT = Path(__file__).resolve().parents[1]


def session_plan(settings, month):
    request = MonthlyRequest(month=month)
    calendar = MarketClock(settings).calendar
    dates = calendar.sessions_in_range(*request.dates())
    first = calendar.sessions.get_loc(dates[0])
    warmup = calendar.sessions[first - 20:first]
    return [{"date": day.date().isoformat(), "open": calendar.session_open(day).to_pydatetime(), "close": calendar.session_close(day).to_pydatetime(), "warmup": day in warmup} for day in [*warmup, *dates]]


async def main(args):
    settings = Settings()
    async with AlpacaHistoricalReader(settings) as reader:
        await run_recovery(args, settings, reader)


async def run_recovery(args, settings, reader):
    if datetime.fromisoformat(args.month + "-01").date() >= datetime.now(UTC).date():
        raise ValueError("Only past historical periods are permitted")
    ingestor = HistoricalDatasetIngestor(reader, args.datasets or Path(settings.nancy_historical_cache_dir) / "datasets")
    sessions = session_plan(settings, args.month)
    symbols = args.symbols.split(",") if args.symbols else list(DISCOVERY_SYMBOLS)
    kinds = args.kinds.split(",")
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    coverage = []
    for day in sessions:
        for symbol in symbols:
            for kind in kinds:
                query = ingestor.query(symbol, kind, day["open"], day["close"], args.feed)
                error = None
                try:
                    if args.download and reader.configured:
                        report = await ingestor.download(symbol, kind, day["open"], day["close"], args.feed)
                    else:
                        report = ingestor.inspect(query)
                except (OSError, RuntimeError, ValueError) as exc:
                    report = {"status": "INCOMPLETE", "record_count": 0}
                    error = str(exc)
                coverage.append({"date": day["date"], "warmup": day["warmup"], "symbol": symbol, "kind": kind, "start": day["open"].isoformat(), "end": day["close"].isoformat(), "status": report["status"], "record_count": report["record_count"], "dataset_sha256": report.get("dataset_sha256"), "downloaded_at": report.get("downloaded_at"), "error": error or ("Local credentials unavailable" if args.download and not reader.configured else None)})
    missing = [row for row in coverage if row["status"] != "DOWNLOAD_COMPLETE"]
    inventory = {"status": "INCOMPLETE", "month": args.month, "source": "alpaca", "feed": args.feed, "credentials_available": reader.configured, "checked_at": datetime.now(UTC).isoformat(), "regular_sessions": sum(not day["warmup"] for day in sessions), "warmup_sessions": sum(day["warmup"] for day in sessions), "symbol_membership": "CANDIDATE LIST ONLY - historical production membership not established", "covered_datasets": len(coverage) - len(missing), "missing_datasets": len(missing), "coverage": coverage, "unavailable_capabilities": ["Historical production universe membership and selection timestamps", "Supplier-verified quote-size units and security identifiers", "As-of minute-bar revisions and production snapshot volumes", "Historical halt/resumption tape", "Historical options contracts", "Pre-period model creation/training provenance"], "news_policy": "Raw created/updated timestamps retained if requested; revised contents never assumed available at original publication", "corporate_actions_policy": "Reference records may expose CUSIP/ISIN, but publication history and portfolio entitlements are not inferred", "executable_archive": False, "broker_orders_transmitted": 0}
    atomic_json(output / "coverage.json", inventory)
    model = audit_git_history(ROOT, datetime.combine(MonthlyRequest(month=args.month).dates()[0], time.min, tzinfo=EASTERN))
    atomic_json(output / "model-provenance.json", model)
    if args.probe:
        probe = await reader.probe([day for day in sessions if not day["warmup"]], symbols)
        atomic_json(output / "availability.json", canonical(probe))
    print(json.dumps({key: inventory[key] for key in ("status", "regular_sessions", "warmup_sessions", "covered_datasets", "missing_datasets", "credentials_available")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--month", default="2026-09")
    parser.add_argument("--symbols", help="Acquisition candidates, not proof of historical universe")
    parser.add_argument("--kinds", default="bars,quotes,trades")
    parser.add_argument("--feed", choices=["sip", "iex"], default="sip")
    parser.add_argument("--datasets")
    parser.add_argument("--output", default="reports/historical-recovery")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--probe", action="store_true")
    asyncio.run(main(parser.parse_args()))
