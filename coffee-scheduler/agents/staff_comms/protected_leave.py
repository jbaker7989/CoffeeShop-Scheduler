"""Trusted leave fact for the call-out workflow, pending canonical source approval.

The CS-021h source contract is public.leave_events, scoped by tenant RLS. An
event identifies either one shift or an inclusive range of local calendar days.
"""

from datetime import date, datetime
from uuid import UUID

import psycopg

from compliance.engine import Break, Proposal
from data_access.session import SessionContextError, execute_statement, open_session_context


def is_protected_category(category: str) -> bool:
    """Map a typed source category to the ESSTA applicability fact."""
    match category:
        case "sick" | "safe":
            return True
        case "vacation" | "personal":
            return False
        case _:
            raise ValueError("Unknown leave category")


def derive_protected_leave(
    conn,
    *,
    tenant_id: UUID | str,
    employee_id: int,
    shift_id_or_day: UUID | str | date | tuple[UUID | str, date],
) -> bool | None:
    """Read a shift ID, local day, or both from trusted workflow context.

    Return None if no authoritative row applies or if the fact cannot be
    determined. Use both identifiers when known to detect overlapping events.
    """
    if type(employee_id) is not int or not -(2**31) <= employee_id < 2**31:
        return None

    try:
        if isinstance(shift_id_or_day, tuple):
            shift_id, shift_day = shift_id_or_day
            if shift_id is None or type(shift_day) is not date:
                return None
        elif type(shift_id_or_day) is date:
            shift_id, shift_day = None, shift_id_or_day
        else:
            shift_id, shift_day = shift_id_or_day, None
        if shift_id is not None:
            if not isinstance(shift_id, (UUID, str)):
                return None
            shift_id = UUID(str(shift_id))
        if shift_id is None and shift_day is None:
            return None

        # Rolling back even on success restores the caller's role and GUC,
        # including when this read runs inside an existing transaction.
        with conn.transaction(force_rollback=True):
            open_session_context(conn, role="app_ro", tenant_id=tenant_id)
            if not execute_statement(
                conn, "SELECT pg_catalog.row_security_active('public.leave_events'::pg_catalog.regclass)"
            ).fetchone()[0]:
                return None

            # Skip known non-authoritative statuses. Unknown or missing
            # statuses yield a missing category so schema drift fails closed.
            rows = execute_statement(conn, """
                SELECT DISTINCT CASE WHEN status IN ('recorded', 'approved') THEN category END
                FROM public.leave_events
                WHERE employee_id = %s
                  AND deleted_at IS NULL
                  AND (status IS NULL OR status NOT IN ('pending', 'cancelled', 'rejected'))
                  AND (
                      shift_id = %s
                      OR (shift_id IS NULL AND %s::date BETWEEN starts_on AND ends_on)
                  )
            """, (employee_id, shift_id, shift_day))
            facts = {is_protected_category(category) for (category,) in rows}
    except (psycopg.Error, SessionContextError, ValueError):
        return None

    return facts.pop() if len(facts) == 1 else None


def build_call_out_proposal(
    conn,
    *,
    tenant_id: UUID | str,
    employee_id: int,
    location_id: int,
    role: str,
    start_at: datetime,
    end_at: datetime,
    breaks: list[Break],
    shift_day: date,
    requires_employee_to_find_cover: bool,
    shift_id: UUID | str | None = None,
) -> Proposal:
    """Build a proposal from canonical shift facts and the cover workflow's decision."""
    return Proposal(
        tenant_id=str(tenant_id),
        employee_id=employee_id,
        location_id=location_id,
        role=role,
        start_at=start_at,
        end_at=end_at,
        breaks=breaks,
        shift_id=str(shift_id) if shift_id is not None else None,
        requires_employee_to_find_cover=requires_employee_to_find_cover,
        protected_leave=derive_protected_leave(
            conn,
            tenant_id=tenant_id,
            employee_id=employee_id,
            shift_id_or_day=(shift_id, shift_day) if shift_id is not None else shift_day,
        ),
    )
