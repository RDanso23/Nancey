"""Sensitive Phase 14 controls: direct loopback only or explicit bearer authorization."""

import asyncio
import hmac
import ipaddress
import json
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.routes import runtime_dep
from app.domain.research import RecordingReplayRequest, RecordingRequest, ResearchRequest
from app.services.forward_recorder import ForwardRecorder
from app.services.forward_replay import replay_recording
from app.services.research_backtest import ResearchBacktest

router = APIRouter(prefix="/api/phase14", tags=["Isolated research and forward evidence"])


def authorize(request: Request, runtime=Depends(runtime_dep)):
    token = runtime.settings.nancy_phase14_control_token
    supplied = request.headers.get("authorization", "")
    if token and token.get_secret_value():
        if not hmac.compare_digest(supplied, "Bearer "+token.get_secret_value()):
            raise HTTPException(403, "Phase 14 control token required")
        return runtime
    try:
        local = ipaddress.ip_address(request.client.host).is_loopback
    except (ValueError, AttributeError):
        local = False
    proxied = any(request.headers.get(key) for key in ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-nancy-proxy"))
    origin = request.headers.get("origin")
    if origin and urlparse(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
        local = False
    if not local or proxied:
        raise HTTPException(403, "Direct local controls only; configure Phase 14 token for proxy/LAN access")
    return runtime


def research_dep(runtime=Depends(authorize)):
    if not getattr(runtime, "research_backtest", None):
        runtime.research_backtest = ResearchBacktest(runtime)
    return runtime.research_backtest


def recorder_dep(runtime=Depends(authorize)):
    if not getattr(runtime, "forward_recorder", None):
        runtime.forward_recorder = ForwardRecorder(runtime)
    return runtime.forward_recorder


@router.get("/research/status")
async def research_status(service=Depends(research_dep)):
    return service.status()


@router.post("/research/preflight")
async def research_preflight(body: ResearchRequest, service=Depends(research_dep)):
    try:
        return await service.preflight(body)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/research/start")
async def research_start(body: ResearchRequest, service=Depends(research_dep)):
    try:
        return await service.start(body)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/research/tick")
async def research_tick(service=Depends(research_dep)):
    return await service.step()


@router.post("/research/control/{action}")
async def research_control(action: str, service=Depends(research_dep)):
    try:
        return await service.control(action)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/research/export")
async def research_export(service=Depends(research_dep)):
    if not service.record:
        raise HTTPException(404, "No research report")
    value = service.status()
    def stream():
        header = json.dumps(value, allow_nan=False)
        yield header[:-1]+',"decision_journal":['
        for index, row in enumerate(service.repository.decisions(value["id"])):
            yield ("," if index else "")+json.dumps(row, allow_nan=False)
        yield "]}"
    return StreamingResponse(stream(), media_type="application/json", headers={"Content-Disposition": "attachment; filename=nancey-research.json"})


@router.get("/forward/status")
async def forward_status(service=Depends(recorder_dep)):
    return service.status()


@router.post("/forward/start")
async def forward_start(body: RecordingRequest, service=Depends(recorder_dep)):
    try:
        return await service.start(body)
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/forward/stop")
async def forward_stop(service=Depends(recorder_dep)):
    try:
        return await service.stop()
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/forward/replay")
async def forward_replay(body: RecordingReplayRequest, service=Depends(recorder_dep)):
    try:
        # Offline recomputation must not block the live runtime's event loop.
        return await asyncio.to_thread(lambda: asyncio.run(replay_recording(service, body.session_id, body.max_boundaries)))
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/forward/export")
async def forward_export(service=Depends(recorder_dep)):
    status = service.status()
    if not status.get("session_id"):
        raise HTTPException(404, "No recording report")
    if service.active:
        await asyncio.to_thread(service.store.flush)
    try:
        integrity = await asyncio.to_thread(service.store.verify, status["session_id"])
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc
    # Never export raw market payloads, account snapshots or model contents through HTTP.
    return JSONResponse({"report": service.status(), "integrity": integrity, "raw_payloads_included": False}, headers={"Content-Disposition": "attachment; filename=nancey-forward-coverage.json"})


@router.post("/forward/retention/{session_id}")
async def forward_retention(session_id: str, service=Depends(recorder_dep)):
    try:
        await asyncio.to_thread(service.store.retain, session_id)
        return {"state": "EXPIRED", "session_id": session_id}
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc
