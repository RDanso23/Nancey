"""Research contracts cannot authorize verified execution, paper or live orders."""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.domain.monthly import MonthlyRequest

RESEARCH_MODE = "RETROSPECTIVE_RESEARCH_BACKTEST"
RESEARCH_WARNING = "HYPOTHETICAL RETROSPECTIVE RESEARCH - NOT VERIFIED HISTORICAL EXECUTION OR OFFICIAL VALIDATION."


class ResearchRequest(MonthlyRequest):
    validation_category: Literal["RETROSPECTIVE"] = "RETROSPECTIVE"
    session_date: date | None = date(2026, 9, 1)
    universe_mode: Literal["FIXED", "POINT_IN_TIME"] = "FIXED"
    symbols: list[str] = Field(default_factory=lambda: ["SPY"], min_length=1, max_length=30)
    volume_approximation: Literal["NONE", "RTH_PREVIOUS_SESSION"] = "NONE"
    allow_final_rest_warmup: bool = False
    bar_publication_delay_ms: int = Field(default=500, ge=0, le=60_000)
    data_delivery_delay_ms: int = Field(default=100, ge=0, le=10_000)
    research_feed: Literal["sip", "iex"] = "sip"

    @field_validator("symbols")
    @classmethod
    def safe_symbols(cls, values):
        if len(set(values)) != len(values) or any(not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", v) for v in values):
            raise ValueError("Unique uppercase historical symbols required")
        return values


class RecordingRequest(BaseModel):
    mode: Literal["OBSERVATION_ONLY", "AUTHORIZED_PAPER_CAPTURE"] = "OBSERVATION_ONLY"
    confirm_paper_capture: bool = False


class RecordingReplayRequest(BaseModel):
    session_id: str
    max_boundaries: int = Field(default=100, ge=1, le=1000)
