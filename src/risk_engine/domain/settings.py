"""Validated engine settings. A new immutable version is stored on every change."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Settings(BaseModel):
    """Starting values come from technical-design section 13."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    confidence_levels: list[float] = Field(default_factory=lambda: [0.95, 0.99])
    window: int = Field(250, ge=20, le=2000)
    ewma_lambda: float = Field(0.94, gt=0.5, lt=1.0)
    ewma_init_obs: int = Field(30, ge=5)
    unexplained_move_threshold: float = Field(0.20, gt=0, lt=1)
    source_mismatch_threshold: float = Field(0.005, gt=0, lt=1)
    rounding_tolerance: float = Field(1e-4, ge=0, lt=0.01)
    stale_price_sessions: int = Field(5, ge=2)
    revision_overlap_sessions: int = Field(10, ge=2)
    reference_lookback_sessions: int = Field(5, ge=1, le=60)
    auto_holiday_age_sessions: int = Field(10, ge=1)
    history_start: str = "2016-01-01"
    schedule_time: str = "20:00"
    timezone: str = "Asia/Kolkata"
    schedule_paused: bool = False
    manual_approval: bool = False
    reference_policy: Literal["hold", "warn"] = "hold"
    live_var_model: Literal["historical", "fhs"] = "historical"
    retries: int = Field(3, ge=0, le=10)
    concurrent_fetches: int = Field(4, ge=1, le=16)
    run_time_limit_seconds: int = Field(1800, ge=60)
    watchlist: list[str] = Field(default_factory=list)

    @field_validator("confidence_levels")
    @classmethod
    def _levels(cls, v: list[float]) -> list[float]:
        if not v or any(not 0.5 < c < 1 for c in v):
            raise ValueError("confidence levels must be between 0.5 and 1")
        return sorted(set(v))

    @field_validator("schedule_time")
    @classmethod
    def _time(cls, v: str) -> str:
        if not _HHMM.match(v):
            raise ValueError("schedule_time must be HH:MM (24h)")
        return v

    @field_validator("history_start")
    @classmethod
    def _start(cls, v: str) -> str:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("history_start must be YYYY-MM-DD")
        return v

    @field_validator("watchlist")
    @classmethod
    def _watch(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            s = s.strip().upper()
            if not re.match(r"^[A-Z0-9&-]{1,20}$", s):
                raise ValueError(f"bad symbol in watchlist: {s!r}")
            out.append(s)
        return sorted(set(out))

    # model version string stored with every result; bump when calc changes
    @property
    def model_version(self) -> str:
        return f"baseline-v1/w{self.window}/l{self.ewma_lambda:g}"

    @property
    def fhs_version(self) -> str:
        """Challenger: filtered historical simulation. Runs beside the baseline."""
        return f"fhs-v1/w{self.window}/l{self.ewma_lambda:g}"
