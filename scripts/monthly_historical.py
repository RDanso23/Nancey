"""Acquire historical raw data or generate an honest September availability report."""

import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.domain.monthly import MonthlyRequest, canonical
from app.services.alpha_profit_v4 import AlphaProfitV4Brain
from app.services.monthly_data import AlpacaHistoricalReader
from app.services.monthly_replay import MonthlyHistoricalReplay


async def main(args):
    settings = Settings()
    replay = MonthlyHistoricalReplay(SimpleNamespace(settings=settings, alpha=AlphaProfitV4Brain(settings), market_data=None))
    request = MonthlyRequest(month=args.month)
    sessions = replay._sessions(request)
    reader = AlpacaHistoricalReader(settings)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    if args.probe:
        report = await reader.probe(sessions, args.symbols.split(","))
        report["freeze"] = (await replay.preflight(request))["freeze"]
        (output / "availability.json").write_text(json.dumps(report, indent=2))
        print(json.dumps({"status": report["status"], "credentials_available": report["credentials_available"], "sampled_symbol_sessions": len(report["coverage"]), "output": str(output / "availability.json")}))
        return
    if not args.universe:
        raise SystemExit("Full ingestion requires --universe with real past-only production membership snapshots")
    universe = json.loads(Path(args.universe).read_text())
    files = []
    for day in sessions:
        membership = universe.get(day["date"])
        if not membership:
            raise SystemExit(f"Missing real membership for {day['date']}")
        for symbol in membership["symbols"]:
            if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", symbol):
                raise SystemExit("Invalid universe symbol; unsafe filenames prohibited")
            for kind in ("bars", "quotes", "trades"):
                rows = await reader.rows(symbol, kind, day["open"], day["close"])
                if not rows:
                    raise SystemExit(f"No {kind} for {day['date']} {symbol}; incomplete")
                path = output / f"{day['date']}-{symbol}-{kind}.jsonl"
                raw = "\n".join(reader.event(symbol, kind, row).model_dump_json() for row in rows).encode() + b"\n"
                path.write_bytes(raw)
                files.append({"path": path.name, "sha256": hashlib.sha256(raw).hexdigest()})
    # API final bars lack revision history. Never manufacture an executable manifest.
    manifest = {"month": args.month, "source": "alpaca", "real_data": True, "feed": "sip", "files": files, "universe": universe, "quality": {"raw_unadjusted": True, "point_in_time_bars": False, "historical_halts_complete": False, "corporate_actions_complete": False}, "status": "INCOMPLETE_RAW_INGESTION", "limitations": ["Add 20 complete previous exchange sessions for warmup", "Verify quote sizes using historical round-lot metadata", "Supplier timestamps are not recorded reception/revision times", "Add real universe selection rules, corporate-action and halt logs, model evidence proof"]}
    (output / "manifest.json").write_text(json.dumps(canonical(manifest), indent=2))
    print("Real raw data acquired; integrity preflight remains blocked until missing provenance is supplied.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--month", default="2026-09")
    parser.add_argument("--output", default="reports/september-2026-availability")
    parser.add_argument("--symbols", default="SPY")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--universe")
    asyncio.run(main(parser.parse_args()))
