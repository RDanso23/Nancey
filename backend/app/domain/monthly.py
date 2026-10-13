"""Monthly replay contracts, immutable fingerprints and execution assumptions."""

import calendar
import hashlib
import json
import re
from collections import deque
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def canonical(value):
    if isinstance(value, BaseModel):
        return canonical(value.model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return canonical(asdict(value))
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, set):
        return sorted(canonical(v) for v in value)
    if isinstance(value, (list, tuple, deque)):
        return [canonical(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(canonical(value), sort_keys=True, allow_nan=False).encode()).hexdigest()


class MonthlyRequest(BaseModel):
    month: str = "2026-09"
    starting_balance: float = Field(default=2000, ge=100, le=1_000_000, allow_inf_nan=False)
    speed: Literal["1x", "5x", "20x", "Instant"] = "Instant"
    scenario: Literal["baseline", "adverse", "favorable", "all"] = "all"
    validation_category: Literal["HISTORICAL_AS_OF", "RETROSPECTIVE"] = "HISTORICAL_AS_OF"
    session_date: date | None = None

    @field_validator("month")
    @classmethod
    def valid_month(cls, value):
        if len(value) != 7:
            raise ValueError("Expected YYYY-MM")
        date.fromisoformat(value + "-01")
        return value

    def dates(self) -> tuple[date, date]:
        start = date.fromisoformat(self.month + "-01")
        if self.session_date:
            if self.session_date.strftime("%Y-%m") != self.month:
                raise ValueError("Single session date must belong to requested month")
            return self.session_date, self.session_date
        return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])


class ExecutionAssumptions(BaseModel):
    name: Literal["baseline", "adverse", "favorable"]
    latency_ms: int
    slippage_bps: float
    spread_multiplier: float
    participation: float
    queue_ahead_multiplier: float
    fee_per_share: float = 0.001
    sell_fee_bps: float = 0.2
    wait_seconds: float = 5
    randomness: str = "None: chronological event order and deterministic volume allocation"
    settlement: str = "T+1 exchange session; unsettled sale proceeds cannot fund purchases"
    queue_model: str = "Displayed size ahead plus qualifying prints; no candles or midpoint fills"


SCENARIOS = {
    "baseline": ExecutionAssumptions(name="baseline", latency_ms=250, slippage_bps=2, spread_multiplier=1, participation=0.05, queue_ahead_multiplier=1),
    "adverse": ExecutionAssumptions(name="adverse", latency_ms=1000, slippage_bps=8, spread_multiplier=1.5, participation=0.01, queue_ahead_multiplier=2),
    "favorable": ExecutionAssumptions(name="favorable", latency_ms=100, slippage_bps=0.5, spread_multiplier=1, participation=0.10, queue_ahead_multiplier=0.5),
}


class HistoricalEvent(BaseModel):
    kind: Literal["quote", "trade", "bar", "halt", "resume", "news", "corporate_action"]
    symbol: str
    timestamp: datetime
    available_at: datetime
    payload: dict

    @field_validator("symbol")
    @classmethod
    def safe_symbol(cls, value):
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", value):
            raise ValueError("Invalid historical equity symbol")
        return value

    @field_validator("timestamp", "available_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Historical timestamps must include a timezone")
        return value

    @field_validator("available_at")
    @classmethod
    def publication_after_event(cls, value, info):
        if info.data.get("timestamp") and value < info.data["timestamp"]:
            raise ValueError("Availability cannot precede the event")
        return value
