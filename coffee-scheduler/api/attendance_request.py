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


class CorrectionProposal(BaseModel):
    """The correction a manager reviews. The preview route accepts exactly these fields."""

    model_config = ConfigDict(extra="forbid")

    employee_id: Annotated[int, Field(strict=True, ge=-(2**31), lt=2**31)]
    punch_id: UUID
    punched_at: AwareDatetime
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class CorrectionRequest(CorrectionProposal):
    # The preview revision the manager approved (CS-111). The service requires it and recomputes
    # it under lock; the model keeps it optional so a missing value gets a coded 428, not a 422.
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
