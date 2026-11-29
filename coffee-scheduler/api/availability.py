"""Request and response contracts for employee availability."""

from __future__ import annotations

from datetime import date
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator


class AvailabilityWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day_of_week: int = Field(strict=True, ge=0, le=6)
    start_minute: int = Field(strict=True, ge=0, lt=1440)
    end_minute: int = Field(strict=True, gt=0, le=1440)
    is_available: StrictBool = True

    @model_validator(mode="after")
    def validate_minutes(self) -> Self:
        if self.end_minute <= self.start_minute:
            raise ValueError("end_minute must be greater than start_minute")
        return self


class AvailabilityQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_from: date = Field(default_factory=date.today)
    effective_to: date | None = None

    @field_validator("effective_from", "effective_to", mode="before")
    @classmethod
    def parse_date(cls, value: object) -> date | None:
        if value is None or type(value) is date:
            return value
        if isinstance(value, str) and len(value) == 10:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        raise ValueError("Dates must use YYYY-MM-DD")

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be after effective_from")
        return self


class AvailabilityReplacement(AvailabilityQuery):
    effective_from: date
    windows: list[AvailabilityWindow] = Field(max_length=7 * 1440)

    @model_validator(mode="after")
    def validate_overlaps(self) -> Self:
        previous_end: dict[int, int] = {}
        for window in sorted(self.windows, key=lambda row: (row.day_of_week, row.start_minute)):
            if window.start_minute < previous_end.get(window.day_of_week, 0):
                raise ValueError("availability windows overlap on the same day")
            previous_end[window.day_of_week] = window.end_minute
        return self


class EffectiveAvailabilityWindow(AvailabilityWindow):
    effective_from: date
    effective_to: date | None


class EmployeeAvailability(BaseModel):
    windows: list[EffectiveAvailabilityWindow]
