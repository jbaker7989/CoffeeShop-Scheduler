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
    # Chosen approver for an UNSCHEDULED clock-in (manager/owner tenant_users.id). Routes the punch
    # for approval; ignored for scheduled shifts and non-clock-in punches.
    manager_id: UUID | None = None


class UnscheduledApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: Annotated[int, Field(strict=True, ge=-(2**31), lt=2**31)]
    punch_id: UUID
    punched_at: AwareDatetime
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    review_revision: Annotated[str | None, StringConstraints(pattern=r"^[0-9a-f]{64}$")] = None
