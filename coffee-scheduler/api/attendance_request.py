"""Public attendance request contracts."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

PunchKind = Literal["clock_in", "clock_out", "break_start", "break_end"]


class PunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: PunchKind
    shift_id: UUID | None = None
    request_id: UUID | None = None


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: Annotated[int, Field(strict=True, ge=-(2**31), lt=2**31)]
    punch_id: UUID
    punched_at: AwareDatetime
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
