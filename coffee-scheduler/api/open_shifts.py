"""Post current published vacancies and expose a tenant-scoped employee listing."""

from datetime import UTC, timedelta
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.errors import InsufficientPrivilege
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from data_access.session import execute_statement

from .schedule_edit_request import AssignmentSpan
from .schedule_publish import PublicationError, _target, lock_store_week


class OpenShiftPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    mode: Literal["first_come", "approval"] = "first_come"


class OpenShiftCreate(AssignmentSpan, OpenShiftPost):
    request_id: UUID
    role: Literal["Barista", "Register", "Shift lead"]
    station_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None


def _vacancy(conn, shift_id: UUID, *, lock: bool = False) -> dict:
    with conn.cursor(row_factory=dict_row) as cursor:
        target = execute_statement(cursor, """
            SELECT s.schedule_id, s.location_id, s.week_start, s.version, s.status,
                   sh.location_id AS shift_location, sh.start_at, sh.end_at, sh.role, t.timezone
            FROM shifts sh
            JOIN schedules s USING (tenant_id, schedule_id)
            JOIN tenants t ON t.id = sh.tenant_id
            JOIN stores st ON (st.tenant_id, st.location_id) = (s.tenant_id, s.location_id)
            WHERE sh.tenant_id = app_current_tenant() AND sh.shift_id = %s
              AND sh.deleted_at IS NULL AND s.deleted_at IS NULL AND st.deleted_at IS NULL AND t.status = 'active'
        """ + (" FOR UPDATE OF sh, s FOR SHARE OF st" if lock else ""), (shift_id,)).fetchone()
    if target is None:
        raise PublicationError(404, "Shift not found.")
    if target["week_start"] is None or target["location_id"] is None:
        raise PublicationError(409, "The shift has no store or workweek.")
    return target


def _validate_time(target: dict, now) -> None:
    start, end, week = target["start_at"], target["end_at"], target["week_start"]
    if start is None or end is None or not now < start < end or target["role"] is None:
        raise PublicationError(409, "The shift must be a valid future vacancy.")
    try:
        zone = ZoneInfo(target["timezone"])
        first_day = start.astimezone(zone).date()
        last_day = (end.astimezone(UTC) - timedelta(microseconds=1)).astimezone(zone).date()
        if not week <= first_day <= last_day < week + timedelta(days=7):
            raise PublicationError(409, "The shift falls outside the schedule workweek.")
    except (TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
        raise PublicationError(409, "The shift workweek is invalid.") from None


def post_open_shift(conn, tenant_id: str, actor: str, shift_id: UUID, payload: OpenShiftPost) -> dict:
    target = _vacancy(conn, shift_id)
    lock_store_week(conn, tenant_id, target)
    current = _vacancy(conn, shift_id, lock=True)
    key = ("schedule_id", "location_id", "week_start")
    if (tuple(target[field] for field in key) != tuple(current[field] for field in key)
            or current["version"] != payload.expected_version or current["status"] != "published"):
        raise PublicationError(409, "The published schedule version changed.")
    if current["location_id"] != current["shift_location"]:
        raise PublicationError(409, "The shift has a different store from the schedule.")

    now = execute_statement(conn, "SELECT clock_timestamp()").fetchone()[0]
    _validate_time(current, now)
    if execute_statement(conn, """
        SELECT EXISTS (
            SELECT 1 FROM shift_assignments
            WHERE tenant_id = app_current_tenant() AND shift_id = %s AND deleted_at IS NULL
        )
    """, (shift_id,)).fetchone()[0]:
        raise PublicationError(409, "The shift is no longer a vacancy.")

    args = (shift_id, current["schedule_id"], current["version"])
    with conn.cursor(row_factory=dict_row) as cursor:
        try:
            row = execute_statement(cursor, """
                INSERT INTO open_shift_postings (tenant_id, shift_id, schedule_id, schedule_version, mode, posted_by)
                VALUES (app_current_tenant(), %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, shift_id, schedule_id, schedule_version) DO NOTHING
                RETURNING id, shift_id, schedule_version, mode
            """, (*args, payload.mode, actor)).fetchone()
        except InsufficientPrivilege:
            raise PublicationError(403, "Forbidden.") from None
        if row is not None:
            return row
        existing = execute_statement(cursor, """
            SELECT id, shift_id, schedule_version, mode FROM open_shift_postings
            WHERE tenant_id = app_current_tenant() AND shift_id = %s AND schedule_id = %s
              AND schedule_version = %s AND posted_by = %s AND mode = %s
        """, (*args, actor, payload.mode)).fetchone()
        if existing is None:
            raise PublicationError(409, "The shift was already posted.")
        return existing


def create_open_shift(conn, tenant_id: str, actor: str, schedule_id: UUID, payload: OpenShiftCreate) -> dict:
    target = _target(conn, schedule_id)
    lock_store_week(conn, tenant_id, target)
    current = _target(conn, schedule_id, lock=True)
    if (
        current["location_id"] != target["location_id"] or current["week_start"] != target["week_start"]
        or current["status"] != "published" or current["version"] != payload.expected_version
    ):
        raise PublicationError(409, "The published schedule version changed.")

    location = current["location_id"]
    if payload.station_id is not None and execute_statement(conn, """
        SELECT 1 FROM stations WHERE tenant_id = app_current_tenant() AND location_id = %s
          AND station_id = %s AND deleted_at IS NULL FOR SHARE
    """, (location, payload.station_id)).fetchone() is None:
        raise PublicationError(422, "The station is unavailable at this store.")

    shift_id = uuid5(NAMESPACE_URL, f"open-shift:{tenant_id}:{actor}:{payload.request_id}")
    expected = (schedule_id, location, payload.station_id, payload.role, payload.start_at, payload.end_at)
    inserted = execute_statement(conn, """
        INSERT INTO shifts (tenant_id, shift_id, schedule_id, location_id, station_id, role, start_at, end_at)
        VALUES (app_current_tenant(), %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, shift_id) DO NOTHING RETURNING shift_id
    """, (shift_id, *expected)).fetchone()
    if inserted is None:
        previous = execute_statement(conn, """
            SELECT schedule_id, location_id, station_id, role, start_at, end_at
            FROM shifts WHERE tenant_id = app_current_tenant() AND shift_id = %s AND deleted_at IS NULL
        """, (shift_id,)).fetchone()
        original = execute_statement(conn, """
            SELECT schedule_version, posted_by::text, mode FROM open_shift_postings
            WHERE tenant_id = app_current_tenant() AND shift_id = %s
            ORDER BY schedule_version, id LIMIT 1
        """, (shift_id,)).fetchone()
        if previous != expected or original != (payload.expected_version, actor, payload.mode):
            raise PublicationError(409, "The request ID was already used for a different vacancy.")

    return post_open_shift(conn, tenant_id, actor, shift_id, payload)


def list_open_shifts(conn) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(cursor, "SELECT * FROM public.employee_open_shifts()").fetchall()
