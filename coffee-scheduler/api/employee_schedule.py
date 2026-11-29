"""Request and response contracts for a staff member's schedule."""

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator


class ScheduleWeekQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week_start: date

    @field_validator("week_start", mode="before")
    @classmethod
    def parse_week_start(cls, value: object) -> date:
        if type(value) is date:
            return value
        if isinstance(value, str) and len(value) == 10:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        raise ValueError("week_start must use YYYY-MM-DD")


class EmployeeShift(BaseModel):
    shift_id: UUID
    location_id: int | None
    date: date
    start_at: datetime
    end_at: datetime
    role: str | None
    station_id: str | None
    is_meal_break_covered: bool | None


class EmployeeSchedule(BaseModel):
    tenant_id: str
    employee_id: int
    week_start: date
    timezone: str
    shifts: list[EmployeeShift]
