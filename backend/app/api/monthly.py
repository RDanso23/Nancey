import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response

from app.api.routes import runtime_dep
from app.domain.monthly import MonthlyRequest
from app.services.monthly_replay import MonthlyHistoricalReplay

router = APIRouter(prefix="/api/monthly-replay", tags=["Monthly Historical Replay"])


def monthly_dep(runtime=Depends(runtime_dep)):
    if not getattr(runtime, "monthly_replay", None):
        runtime.monthly_replay = MonthlyHistoricalReplay(runtime)
    return runtime.monthly_replay


@router.get("/status")
async def status(monthly=Depends(monthly_dep)):
    return monthly.status()


@router.post("/preflight")
async def preflight(request: MonthlyRequest, monthly=Depends(monthly_dep)):
    try:
        return await monthly.preflight(request)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/start")
async def start(request: MonthlyRequest, monthly=Depends(monthly_dep)):
    try:
        return await monthly.start(request)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/tick")
async def tick(monthly=Depends(monthly_dep)):
    return await monthly.step()


@router.post("/control/{action}")
async def control(action: str, monthly=Depends(monthly_dep)):
    try:
        return await monthly.control(action)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/export")
async def export(format: str = Query("json", pattern="^(json|csv)$"), monthly=Depends(monthly_dep)):
    if not monthly.record:
        raise HTTPException(404, "No monthly report")
    if format == "json":
        return JSONResponse(monthly.record, headers={"Content-Disposition": "attachment; filename=nancy-monthly-replay.json"})
    buffer = io.StringIO()
    fields = ["scenario", "sequence", "symbol", "side", "qty", "price", "fees", "slippage", "timestamp", "source_event"]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for name, scenario in monthly.record["scenarios"].items():
        for fill in scenario.get("fills", []):
            writer.writerow({"scenario": name, **fill})
    return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=nancy-monthly-fills.csv"})
