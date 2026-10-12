from datetime import time
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class TradingSchedule(BaseModel):
    enabled: bool = False
    start_time: time = time(9, 30)
    end_time: time = time(16)
    close_buffer_minutes: int = Field(default=5, ge=1, le=30)
    analysis_extended_hours: bool = True
    timezone: Literal["America/New_York"] = "America/New_York"

    @model_validator(mode="after")
    def valid_window(self):
        if not time(4) <= self.start_time < self.end_time <= time(20):
            raise ValueError("Schedule must be within 04:00-20:00 America/New_York")
        return self


class ModeRequest(BaseModel):
    mode: Literal["paper_auto", "live_manual", "live_auto"]


RISK_PROFILES = {
    "conservative": {"risk_per_trade": 0.0025, "daily_loss": 0.01},
    "balanced": {"risk_per_trade": 0.005, "daily_loss": 0.02},
    "aggressive": {"risk_per_trade": 0.0075, "daily_loss": 0.03},
}
