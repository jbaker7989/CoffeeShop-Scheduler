"""CS-018a — read-only F14 cover search.

Rank legal replacements for one published, future assignment and return a deterministic
shortlist with bounded exclusion codes. This service performs no writes, creates no posting
and signs no quote: it reuses the canonical open-shift eligibility evaluator so cover never
diverges from what publication and claims already allow. Approval, schedule mutation and staff
outreach belong to a later action (CS-018b).

Call it inside a tenant-scoped ``app_ro`` transaction (ideally ``REPEATABLE READ READ ONLY``)
whose tenant comes from the authenticated context — the same authorization the manager read
endpoints already use. It is the typed entry point CS-018b consumes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from data_access.session import execute_statement

from .open_shift_claims import _candidate, eligible
from .open_shifts import _vacancy, _validate_time
from .schedule_publish import PublicationError, _assignments

DEFAULT_SHORTLIST = 10
DEFAULT_CANDIDATE_CAP = 200
_MAX_SHORTLIST = 100
_MAX_CANDIDATE_CAP = 1000

# Cover search is a manager-facing read. ``app_ro`` scopes the tenant's rows but is not,
# on its own, manager authorization: a staff principal also reads through it. The adapter
# must enforce the managerial role and principal/tenant match before any database read.
MANAGER_ROLES = frozenset({"owner", "manager"})


@dataclass(frozen=True)
class CoverCandidate:
    """An eligible replacement. Carries only the id and bounded, non-sensitive signals."""

    employee_id: int
    signals: tuple[str, ...]


@dataclass(frozen=True)
class CoverExclusion:
    """A rejected candidate and the bounded reason code (never the underlying diagnostics)."""

    employee_id: int
    reason: str


@dataclass(frozen=True)
class CoverSearchResult:
    shift_id: str
    shortlist: tuple[CoverCandidate, ...]
    excluded: tuple[CoverExclusion, ...]
    evaluated: int
    truncated: bool


def _bounded_int(name: str, value: int, low: int, high: int) -> int:
    # Validate type and range before any I/O; reject booleans masquerading as ints.
    if type(value) is not int or not (low <= value <= high):
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


def _forbidden(message: str) -> PublicationError:
    # Carry the bounded ``forbidden`` code the gateway already maps, matching the claim path.
    error = PublicationError(403, message)
    error.detail["code"] = "forbidden"
    return error


def check_access(principal, tenant_id: str) -> None:
    """Fail closed unless a managerial principal is acting on its own tenant.

    Raised before any database read so a denied request performs no I/O. ``app_ro`` alone
    does not distinguish a manager from staff, so the role check lives here, not in the session.
    """
    if getattr(principal, "role", None) not in MANAGER_ROLES:
        raise _forbidden("Cover search is available to managers.")
    if getattr(principal, "tenant_id", None) != tenant_id:
        raise _forbidden("The principal does not match the requested tenant.")


def validate_request(
    shift_id: UUID, absent_employee_id: int, limit: int, candidate_cap: int,
) -> tuple[int, int]:
    """Validate type, identity and range before any I/O; return the accepted bounds."""
    if not isinstance(shift_id, UUID):
        raise TypeError("shift_id must be a UUID")
    if type(absent_employee_id) is not int or not -(2**31) <= absent_employee_id < 2**31:
        raise ValueError("absent_employee_id must be a PostgreSQL integer")
    return (
        _bounded_int("limit", limit, 1, _MAX_SHORTLIST),
        _bounded_int("candidate_cap", candidate_cap, 1, _MAX_CANDIDATE_CAP),
    )


def _signals(row: dict) -> tuple[str, ...]:
    tags = ["home_location" if row["home_location_id"] == row["location_id"] else "cross_location"]
    if row["is_key_holder"]:
        tags.append("key_holder")
    if row["food_protection_cert"]:
        tags.append("food_protection")
    return tuple(tags)


def _week_interval(monday, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC half-open interval for the tenant-local week beginning on ``monday`` (local midnight).

    Built from local midnight to local midnight seven days on, so the elapsed UTC span is exactly
    the week's real length even across a DST transition (167 h spring-forward, 169 h fall-back).
    """
    start_local = datetime.combine(monday, time(), tzinfo=zone)
    end_local = datetime.combine(monday + timedelta(days=7), time(), tzinfo=zone)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def _target_week(start_at: datetime, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """The single tenant-local week interval a valid vacancy belongs to.

    ``_validate_time`` already refuses a shift that falls outside its schedule's one workweek, so a
    valid target lies wholly within a single Monday-to-Monday tenant-local week; a cross-boundary
    (Sunday/Monday) vacancy is the unsupported case and fails closed there, before this is reached.
    The week is derived from the start instant, not the schedule's ``week_start`` label.
    """
    local_date = start_at.astimezone(zone).date()
    return _week_interval(local_date - timedelta(days=local_date.weekday()), zone)


def _overlap_hours(start_at: datetime, end_at: datetime, window_start: datetime, window_end: datetime) -> Decimal:
    """Exact elapsed hours of [start_at, end_at) inside [window_start, window_end), DST-safe."""
    seconds = (min(end_at, window_end) - max(start_at, window_start)).total_seconds()
    return Decimal(max(0.0, seconds)) / Decimal(3600)


def _week_overlap_hours(conn, window_start: datetime, window_end: datetime) -> dict[int, Decimal]:
    """Published hours per employee overlapping a real week interval, across all stores.

    Hours are counted by their actual tenant-local-week overlap, never by the schedule's
    ``week_start`` label, so a shift stored under an adjacent week still contributes the hour that
    truly falls in this week. One aggregate query per affected week (at most two), no per-candidate
    query, so no N+1.
    """
    rows = execute_statement(conn, """
        SELECT a.employee_id,
               COALESCE(SUM(EXTRACT(EPOCH FROM (LEAST(sh.end_at, %(we)s) - GREATEST(sh.start_at, %(ws)s)))), 0)
                   AS seconds
        FROM schedules s
        JOIN shifts sh USING (tenant_id, schedule_id)
        JOIN shift_assignments a USING (tenant_id, shift_id)
        WHERE s.tenant_id = app_current_tenant() AND s.status = 'published'
          AND s.deleted_at IS NULL AND sh.deleted_at IS NULL AND a.deleted_at IS NULL
          AND sh.start_at IS NOT NULL AND sh.end_at IS NOT NULL
          AND sh.start_at < %(we)s AND sh.end_at > %(ws)s
        GROUP BY a.employee_id
    """, {"ws": window_start, "we": window_end}).fetchall()
    return {emp: Decimal(seconds) / Decimal(3600) for emp, seconds in rows}


def _over_weekly_maximum(max_hours_week, scheduled: Decimal, vacancy: Decimal) -> bool:
    """Would the vacancy push the candidate past their stored weekly maximum?

    ``employees.max_hours_week`` is nullable in the roster (the schema CHECK permits NULL), so an
    absent cap is not a stored limit and never excludes — preserving the prior behaviour. A stored
    cap, including a non-positive (malformed) value, fails closed through this projected comparison,
    mirroring the solver's ``sum(week hours) <= max_hours_week`` constraint. The statutory rules stay
    with ``eligible``; this is only the roster headroom the backlog requires.
    """
    if max_hours_week is None:
        return False
    return scheduled + vacancy > Decimal(max_hours_week)


def _rank_key(row: dict, hours: Decimal) -> tuple:
    # Documented precedence (SDD CS-018a): home location, higher skill, fewer hours, ascending id.
    return (
        0 if row["home_location_id"] == row["location_id"] else 1,
        -(row["skill_level"] or 0),
        hours,
        row["employee_id"],
    )


def find_cover(
    conn, *, tenant_id: str, shift_id: UUID, absent_employee_id: int,
    limit: int = DEFAULT_SHORTLIST, candidate_cap: int = DEFAULT_CANDIDATE_CAP,
) -> CoverSearchResult:
    """Return a deterministic cover shortlist for ``shift_id``, replacing ``absent_employee_id``."""
    limit, candidate_cap = validate_request(shift_id, absent_employee_id, limit, candidate_cap)

    target = _vacancy(conn, shift_id)
    if target["status"] != "published" or target["location_id"] != target["shift_location"]:
        raise PublicationError(409, "The shift is not part of a current published schedule.")
    now = execute_statement(conn, "SELECT clock_timestamp()").fetchone()[0]
    _validate_time(target, now)

    existing = _assignments(conn, target["schedule_id"])
    if not any(a["shift_id"] == shift_id and a["employee_id"] == absent_employee_id for a in existing):
        raise PublicationError(409, "The named worker does not hold this shift.")
    # Judge every candidate against the crew with the absent worker's assignment removed.
    crew = [a for a in existing if not (a["shift_id"] == shift_id and a["employee_id"] == absent_employee_id)]

    candidates = execute_statement(conn, """
        SELECT employee_id, max_hours_week FROM employees
        WHERE tenant_id = app_current_tenant() AND deleted_at IS NULL AND employee_id <> %s
        ORDER BY employee_id
        LIMIT %s
    """, (absent_employee_id, candidate_cap + 1)).fetchall()
    truncated = len(candidates) > candidate_cap
    candidates = candidates[:candidate_cap]

    try:
        zone = ZoneInfo(target["timezone"])
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise PublicationError(409, "The tenant timezone is unavailable.") from None
    # Weekly-maximum headroom is measured against the real tenant-local week interval the vacancy
    # belongs to — not the schedule's week_start label — so a prior/next-week-labelled shift still
    # contributes the hour that truly falls in this week (BUG-093). One aggregate query counts
    # overlap across all stores, so there is no per-candidate query and no N+1. _validate_time has
    # already refused a cross-week vacancy, so the target lies wholly within this one week.
    window_start, window_end = _target_week(target["start_at"], zone)
    scheduled_hours = _week_overlap_hours(conn, window_start, window_end)
    vacancy_hours = _overlap_hours(target["start_at"], target["end_at"], window_start, window_end)
    shortlisted: list[tuple[tuple, CoverCandidate]] = []
    excluded: list[CoverExclusion] = []
    for employee_id, max_hours_week in candidates:
        if _over_weekly_maximum(max_hours_week, scheduled_hours.get(employee_id, Decimal(0)), vacancy_hours):
            excluded.append(CoverExclusion(employee_id, "weekly_hours"))
            continue
        row = _candidate(conn, {"shift_id": shift_id}, target, employee_id)
        try:
            eligible(conn, tenant_id, target, crew, row, now)
        except PublicationError as exc:
            excluded.append(CoverExclusion(employee_id, exc.detail.get("code", "compliance")))
            continue
        shortlisted.append((
            _rank_key(row, scheduled_hours.get(employee_id, Decimal(0))),
            CoverCandidate(employee_id, _signals(row)),
        ))

    shortlisted.sort(key=lambda item: item[0])
    shortlist = tuple(candidate for _, candidate in shortlisted[:limit])
    return CoverSearchResult(
        shift_id=str(shift_id),
        shortlist=shortlist,
        excluded=tuple(excluded),
        evaluated=len(candidates),
        truncated=truncated,
    )
