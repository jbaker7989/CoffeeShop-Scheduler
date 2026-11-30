"""Validated request bodies for the CS-074 time-off endpoints."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, field_validator


class TimeOffCreate(BaseModel):
    start_date: date
    end_date: date
    reason: str | None = None

    @field_validator("reason")
    @classmethod
    def _trim(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class TimeOffDecision(BaseModel):
    note: str | None = None
