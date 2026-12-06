"""Request schema and revision precondition for manual schedule edits."""

import re
from datetime import UTC
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

EmployeeId = Annotated[int, Field(strict=True, ge=-(2**31), lt=2**31)]
Revision = re.compile(r'"([1-9][0-9]{0,9})"')
AssignmentId = re.compile(r"([a-f0-9-]{36}):(-?[0-9]{1,10})")


class AssignmentSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_at: AwareDatetime
    end_at: AwareDatetime

    @field_validator("start_at", "end_at", mode="before")
    @classmethod
    def require_iso_timestamp(cls, value):
        if not isinstance(value, str) or not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T", value):
            raise ValueError("Use an ISO 8601 timestamp with a timezone offset.")
        return value

    @model_validator(mode="after")
    def normalize_span(self):
        try:
            self.start_at = self.start_at.astimezone(UTC)
            self.end_at = self.end_at.astimezone(UTC)
        except OverflowError:
            raise ValueError("The shift is outside the supported date range.") from None
        if not 2 <= self.start_at.year <= self.end_at.year <= 9998 or self.end_at <= self.start_at:
            raise ValueError("The shift must have a valid start and a later end.")
        return self


class AssignmentAdd(AssignmentSpan):
    employee_id: EmployeeId
    role: Literal["Barista", "Register", "Shift lead"]
    station_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None


def canonical_assignment_id(value) -> tuple[UUID, int] | None:
    """``(shift, employee)`` for the one canonical ``"<lowercase uuid>:<signed int32>"`` spelling, else None.

    Shared by the draft-edit route and the CS-021i duty producer so both accept exactly the same
    identifiers: no uppercase/braced/hex UUID aliases, no zero-padded, signed-zero or out-of-range
    employee IDs, and bounded digit counts (so huge input never reaches ``int``).
    """
    match = AssignmentId.fullmatch(value) if type(value) is str else None
    if match:
        try:
            shift, employee = UUID(match[1]), int(match[2])
            if -(2**31) <= employee < 2**31 and f"{shift}:{employee}" == value:
                return shift, employee
        except ValueError:
            pass
    return None


def parse_assignment_id(value: str) -> tuple[UUID, int]:
    parsed = canonical_assignment_id(value)
    if parsed is None:
        raise HTTPException(400, detail="Invalid assignment ID.")
    return parsed


def parse_revision(value: str | None) -> int:
    if value is None:
        raise HTTPException(428, detail="If-Match is required for a draft edit.")
    match = Revision.fullmatch(value)
    if match and int(match[1]) < 2**31:
        return int(match[1])
    raise HTTPException(400, detail="If-Match must be a quoted draft revision.")
