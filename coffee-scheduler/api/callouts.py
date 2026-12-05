"""Employee call-out intake. A report leaves arranging coverage with the manager."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from data_access.session import execute_statement

from .leave_cover import guard_self_cover
from .open_shift_claims import _authorize
from .open_shifts import _vacancy, _validate_time
from .schedule_publish import PublicationError, lock_store_week


class CalloutReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift_id: UUID
    expected_version: Annotated[int, Field(strict=True, ge=1, lt=2**31)]


class CalloutReceipt(BaseModel):
    id: UUID
    shift_id: UUID
    status: Literal["open", "resolved", "cancelled"]
    coverage_owner: Literal["manager"] = "manager"


def report_callout(conn, tenant_id: str, actor: str, employee_id: int, report: CalloutReport) -> CalloutReceipt:
    _authorize(conn, actor, employee_id)
    observed = _vacancy(conn, report.shift_id)
    lock_store_week(conn, tenant_id, observed)
    target = _vacancy(conn, report.shift_id, lock=True)
    scope = ("schedule_id", "location_id", "week_start")
    if any(target[key] != observed[key] for key in scope):
        raise PublicationError(409, "The schedule changed. Refresh and retry.")
    assigned = execute_statement(conn, """
        SELECT 1 FROM public.shift_assignments
        WHERE tenant_id = public.app_current_tenant() AND shift_id = %s
          AND employee_id = %s AND deleted_at IS NULL
    """, (report.shift_id, employee_id)).fetchone()
    if assigned is None:
        raise PublicationError(404, "Shift not found.")
    if target["status"] != "published" or target["location_id"] != target["shift_location"]:
        raise PublicationError(409, "The assignment is no longer published.")

    existing = execute_statement(conn, """
        SELECT id, status FROM public.shift_cover_requests
        WHERE tenant_id = public.app_current_tenant() AND shift_id = %s AND employee_id = %s
          AND status <> 'cancelled' AND reason = 'call_out'
          AND reported_by = %s AND schedule_version = %s
    """, (report.shift_id, employee_id, actor, report.expected_version)).fetchone()
    if existing is not None:
        return CalloutReceipt(id=existing[0], shift_id=report.shift_id, status=existing[1])

    if target["version"] != report.expected_version:
        raise PublicationError(409, "The schedule changed. Refresh and retry.")
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _validate_time(target, now)
    guard_self_cover(
        conn, tenant_id=tenant_id, location_id=target["location_id"], employee_id=employee_id,
        role=target["role"], shift_start=target["start_at"], shift_end=target["end_at"],
        requires_self_cover=False,
    )
    opened = execute_statement(conn, """
        INSERT INTO public.shift_cover_requests
            (tenant_id, shift_id, employee_id, reason, detected_at, reported_by, schedule_version)
        VALUES (public.app_current_tenant(), %s, %s, 'call_out', %s, %s, %s)
        ON CONFLICT (tenant_id, shift_id, employee_id) WHERE status <> 'cancelled' DO NOTHING
        RETURNING id
    """, (report.shift_id, employee_id, now, actor, report.expected_version)).fetchone()
    if opened is None:
        raise PublicationError(409, "There is already a cover request for this assignment.")
    return CalloutReceipt(id=opened[0], shift_id=report.shift_id, status="open")
