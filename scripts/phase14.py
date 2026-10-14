"""Local Phase 14 controls. No downloader, live broker or automatic paper-start action."""

import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.domain.research import ResearchRequest


async def main(args):
    parsed = urlparse(args.url)
    if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.path not in {"", "/"} or parsed.username or parsed.password:
        raise ValueError("CLI controls must target the local Nancey API")
    token = Settings().nancy_phase14_control_token
    headers = {"Authorization": "Bearer "+token.get_secret_value()} if token else {}
    async with httpx.AsyncClient(base_url=args.url, headers=headers, timeout=180, follow_redirects=False) as client:
        if args.system == "research":
            request = ResearchRequest(month=args.date[:7], session_date=None if args.whole_month else args.date, symbols=args.symbols.split(","), starting_balance=args.balance,
                scenario=args.scenario, research_feed=args.feed, volume_approximation="RTH_PREVIOUS_SESSION" if args.rth_volume else "NONE", allow_final_rest_warmup=args.final_rest_warmup)
            response = await client.post("/api/phase14/research/"+("preflight" if args.preflight else "start"), json=request.model_dump(mode="json"))
            response.raise_for_status()
            report = response.json()
            if not args.preflight:
                for _ in range(1800):
                    if report["state"] != "DIAGNOSTIC_RUNNING":
                        break
                    await asyncio.sleep(.25)
                    status = await client.get("/api/phase14/research/status")
                    status.raise_for_status()
                    report = status.json()
                export = await client.get("/api/phase14/research/export")
                export.raise_for_status()
                report = export.json()
        else:
            path = "/api/phase14/forward/"+args.action
            if args.action == "start":
                response = await client.post(path, json={"mode": "OBSERVATION_ONLY"})
            elif args.action == "replay":
                if not args.session_id:
                    status = await client.get("/api/phase14/forward/status")
                    status.raise_for_status()
                    args.session_id = status.json()["session_id"]
                response = await client.post(path, json={"session_id": args.session_id, "max_boundaries": 100})
            elif args.action == "stop":
                response = await client.post(path)
            else:
                response = await client.get("/api/phase14/forward/"+("export" if args.action == "report" else "status"))
            response.raise_for_status()
            report = response.json()
        if args.output:
            target = Path(args.output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        public = {k: report.get(k) for k in ("mode", "state", "diagnostic_complete", "financial_run_completed", "starting_balance", "ending_balance", "net_pnl", "official_validation", "diagnostics", "event_count", "session_id", "match_rate", "matched", "diverged", "unsupported", "first_divergence", "blockers") if k in report}
        print(json.dumps(public, indent=2, allow_nan=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("system", choices=["research", "forward"])
    parser.add_argument("action", nargs="?", choices=["start", "stop", "status", "replay", "report"], default="status")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--date", default="2026-09-01")
    parser.add_argument("--whole-month", action="store_true")
    parser.add_argument("--symbols", default="SPY")
    parser.add_argument("--balance", type=float, default=2000)
    parser.add_argument("--scenario", choices=["baseline", "adverse", "favorable", "all"], default="all")
    parser.add_argument("--feed", choices=["sip", "iex"], default="sip")
    parser.add_argument("--rth-volume", action="store_true")
    parser.add_argument("--final-rest-warmup", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--session-id")
    parser.add_argument("--output")
    asyncio.run(main(parser.parse_args()))
