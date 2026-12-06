"""CS-021i — trusted producer of minor duty/equipment evidence.

``FED-MINOR-1415-OCCUPATION`` judges a 14–15-year-old's assignment on the duties and equipment of the
assignment's station (CS-021c, migration 0050). This module is the trusted runtime path that
populates that evidence. It never accepts duty content from a caller:

* The request carries only a canonical assignment identifier (``"<shift uuid>:<employee id>"``,
  parsed by the same canonical parser as the draft-edit route). Every other field, including duties,
  equipment, tenant, employee, source and classification claims, is rejected before any database access.
* The tenant comes from the scoped ``app_rw`` session (RLS plus ``app_current_tenant()``); the
  employee, store, station and venue-local date come from the canonical assignment row.
* The duties come from the canonical ``station_duty_roster`` version in force on that date
  (migration 0058), bound to the station's canonical store. A duty may reference several devices.
* Every equipment key is resolved through the approved CS-021j catalog on the assignment date and
  reported in the typed result. The engine resolves the catalog again when it judges.
* The write goes through the ``refresh_minor_duty_evidence`` database function, which serializes on
  the tenant evidence lock BEFORE reading the source, re-reads the canonical lines itself and accepts
  only the station, version and expected digest. ``record_minor_duty_assignment_provenance`` then
  records which assignment/employee was judged on which source version and catalog record.

Failures raise :class:`DutyEvidenceUnavailable` with a typed reason, roll back to a savepoint so the
previous trusted state remains and the caller's transaction stays usable, and are logged and recorded
as span events. A **known** canonical source never falls back to the role title: a source that could not
be evaluated (refresh failure, conflict, evidence not current, persisted facts that drifted from the source)
is reported to the judge as ``unevaluated`` and FAILs the minor-occupation rule; a current source that is
incomplete or empty is reported as ``known`` and FAILs unless its evidence is complete, non-empty and fully
permitted. Only a truly absent source (schema not provisioned, or no version in force) keeps the existing
``Register``-only allow-list. The rule stays VERIFY (docs/sdd-cs021i.md).

Lock order: every refresh takes the tenant schedule-evidence advisory lock BEFORE it reads the assignment
or the source. Every writer of ``shifts``, ``shift_assignments``, ``employees``, ``stations``, the roster,
the catalog and the evidence takes the same lock in its BEFORE-row trigger (after PostgreSQL has locked the
row it changes), so a refresh never takes a row lock after the advisory lock (that would invert the
writers' order) and still reads one committed assignment/source state that cannot change until it commits.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from opentelemetry import trace

from compliance import engine
from compliance.equipment_catalog import resolve_equipment
from data_access.session import execute_statement

from .schedule_edit_request import canonical_assignment_id

REQUEST_FIELDS = frozenset({"assignment_id"})
_WRITER_ROLE = "app_rw"
_READER_ROLE = "app_ro"
_LOG = logging.getLogger("coffee.duty_evidence")
_SCHEMA_ERRORS = (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedFunction,
                  psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedObject)
_TIMEOUT_ERRORS = (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)
_PROVENANCE_FUNCTION = "public.record_minor_duty_assignment_provenance(uuid,integer)"
_IDENTIFIER = "assignment_id must be the canonical '<shift uuid>:<employee id>'"


class ForgedClaimRejected(ValueError):
    """The request carried something other than a well-formed canonical assignment identifier."""

    def __init__(self, message: str, fields=()):
        super().__init__(message)
        self.fields = tuple(sorted(fields))


class AssignmentNotFound(LookupError):
    """The assignment is not visible to the scoped tenant (absent, deleted or another tenant's)."""


class DutyEvidenceUnavailable(RuntimeError):
    """A refresh could not complete. Nothing was written; the previous trusted state remains."""

    REASONS = frozenset({"unscoped_session", "schema_unavailable", "timeout", "resolver_failed",
                         "source_changed", "source_conflict", "database_error"})

    def __init__(self, reason: str):
        if reason not in self.REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(f"minor duty evidence unavailable: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class ResolvedDuty:
    """One canonical (duty, device) line with its classification on the assignment date.

    ``verdict`` is the engine's PERMITTED/RESTRICTED/UNKNOWN classification. ``equipment_status`` and
    ``equipment_reason`` are the CS-021j catalog resolution of ``equipment_key`` (None without a key).
    A duty that uses several devices appears once per device.
    """

    duty_code: str
    equipment_key: str | None
    verdict: str
    citation: str | None
    equipment_status: str | None
    equipment_reason: str | None


@dataclass(frozen=True)
class DutyEvidenceRefresh:
    """The typed outcome of one refresh.

    ``status``: ``current`` (evidence for the in-force source is current), ``no_source`` (no canonical
    source is in force), ``unsupported_station`` (not a live station of the store) or ``no_station``
    (the assignment names no station). ``outcome`` is ``created`` or ``unchanged`` when current.
    ``provenance_id`` is the persisted per-assignment provenance row (assignment refreshes only).
    """

    status: str
    location_id: int
    station_id: str | None
    local_date: date
    source_version: int | None = None
    source_digest: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    complete: bool = False
    duties: tuple[ResolvedDuty, ...] = ()
    evidence_id: UUID | None = None
    outcome: str | None = None
    shift_id: UUID | None = None
    employee_id: int | None = None
    provenance_id: UUID | None = None


@dataclass(frozen=True)
class DutyEvidenceGate:
    """What the lifecycle check learned before judging.

    ``outcomes`` are the station refresh results and typed failures (never discarded). ``unevaluated``
    maps ``(str(shift_id), employee_id)`` to the reason a KNOWN canonical source for that assignment
    could not be evaluated; the judge FAILs the minor-occupation rule for those assignments instead
    of using the role-title fallback. ``known`` holds the assignments whose KNOWN canonical source is
    current: the judge may PASS them only on complete, non-empty, fully permitted evidence and never
    falls back to the role title for them (an incomplete or empty roster FAILs). Assignments whose
    source is truly absent are in neither.
    """

    outcomes: tuple = ()
    unevaluated: dict = field(default_factory=dict)
    known: frozenset = frozenset()


@dataclass(frozen=True)
class AssignmentJudgement:
    """The refresh result fed into the canonical judge for one assignment."""

    refresh: DutyEvidenceRefresh | None
    error: DutyEvidenceUnavailable | None
    rule_result: engine.RuleResult | None
    evaluation: engine.Evaluation


def _record(outcome: str, reason: str) -> None:
    """Log a refresh outcome and add it as a span event. Carries no duty, employee or tenant data."""
    event = "minor_duty_evidence.refresh_failed" if outcome == "failed" else "minor_duty_evidence.refresh"
    # A span event on the caller's active span (the CS-041 trace-only convention; no metrics proxy
    # instrument is created, so a meter provider installed later by the bootstrap is unaffected).
    with suppress(Exception):  # telemetry must never change the refresh outcome
        trace.get_current_span().add_event(event, {"outcome": outcome, "reason": reason})
    level = logging.WARNING if outcome == "failed" else logging.INFO
    _LOG.log(level, event, extra={"outcome": outcome, "reason": reason})


@contextmanager
def _typed_failures():
    """Map every database failure of the enclosed block to a typed, observable reason.

    Callers open their savepoint INSIDE this block, so the savepoint is rolled back before the error
    is mapped and the caller's transaction stays usable.
    """
    try:
        yield
    except DutyEvidenceUnavailable as exc:
        _record("failed", exc.reason)
        raise
    except _SCHEMA_ERRORS:
        _record("failed", "schema_unavailable")
        raise DutyEvidenceUnavailable("schema_unavailable") from None
    except _TIMEOUT_ERRORS:
        _record("failed", "timeout")
        raise DutyEvidenceUnavailable("timeout") from None
    except psycopg.errors.SerializationFailure:
        _record("failed", "source_changed")
        raise DutyEvidenceUnavailable("source_changed") from None
    except psycopg.Error:
        _record("failed", "database_error")
        raise DutyEvidenceUnavailable("database_error") from None


def parse_assignment_request(request) -> tuple[UUID, int]:
    """Return ``(shift_id, employee_id)`` from a request holding only ``assignment_id``.

    The identifier is parsed by ``api.schedule_edit_request.canonical_assignment_id`` (the draft-edit
    route's parser): canonical lowercase UUID, canonical signed int32 employee id, bounded length.
    """
    if not isinstance(request, Mapping):
        raise ForgedClaimRejected("request must be a mapping")
    extra = set(request) - REQUEST_FIELDS
    if extra:
        raise ForgedClaimRejected("only the canonical assignment identifier is accepted", extra)
    parsed = canonical_assignment_id(request.get("assignment_id"))
    if parsed is None:
        raise ForgedClaimRejected(_IDENTIFIER)
    return parsed


def _sorted_lines(lines):
    return sorted(lines, key=lambda line: (line[0], line[1] or ""))


def source_digest(source_version: int, complete: bool, valid_from: date, valid_to: date | None, lines) -> str:
    """The canonical roster digest; equal to ``public.station_duty_roster_digest`` in migration 0058.

    One body line per ``(duty_code, equipment_key)`` in byte order (no device sorts first).
    """
    header = (f"v{source_version}|{'complete' if complete else 'incomplete'}|{valid_from.isoformat()}|"
              f"{valid_to.isoformat() if valid_to is not None else ''}")
    body = "\n".join(f"{duty}|{equipment or ''}" for duty, equipment in _sorted_lines(lines))
    return hashlib.sha256(f"{header}\n{body}".encode()).hexdigest()


def _require_transaction(conn) -> None:
    """Refuse (without I/O) a connection that is not inside an open transaction."""
    if getattr(conn, "autocommit", False) or getattr(getattr(conn, "info", None), "transaction_status", None) != 2:
        raise DutyEvidenceUnavailable("unscoped_session")


def _session(conn) -> tuple[str, str | None]:
    role, tenant = execute_statement(
        conn, "SELECT current_user, current_setting('app.tenant_id', true)"
    ).fetchone()
    return role, tenant


def _require_writer(conn) -> str:
    role, tenant = _session(conn)
    if role != _WRITER_ROLE or not tenant:
        raise DutyEvidenceUnavailable("unscoped_session")
    return tenant


def _scoped_tenant(conn) -> str:
    """The session's tenant, or raise if this is not a tenant-scoped app_rw transaction."""
    _require_transaction(conn)
    return _require_writer(conn)


def _classify(lines, catalog, on_date, resolver) -> tuple[ResolvedDuty, ...]:
    resolved = []
    for duty_code, equipment_key in lines:
        verdict, citation = engine.classify_duty(engine.DutyFact(
            tenant_id="", location_id=0, station_id="", duty_code=duty_code, device_class=equipment_key,
            valid_from=on_date, valid_to=None, provenance="canonical",
        ), catalog, on_date)
        status = reason = None
        if equipment_key is not None:
            resolution = resolver(catalog, equipment_key, on_date)
            status, reason = resolution.status, resolution.reason
        resolved.append(ResolvedDuty(duty_code, equipment_key, verdict, citation, status, reason))
    return tuple(resolved)


def _in_force_versions(conn, location_id: int, station_id: str, on_date: date):
    return execute_statement(conn, """
        SELECT r.source_version, r.complete, r.valid_from, r.valid_to
        FROM station_duty_roster_versions r
        JOIN stations s ON (s.tenant_id, s.station_id, s.location_id) = (r.tenant_id, r.station_id, r.location_id)
        WHERE r.tenant_id = app_current_tenant() AND r.station_id = %s AND r.location_id = %s
          AND s.deleted_at IS NULL AND r.valid_from <= %s AND (r.valid_to IS NULL OR %s < r.valid_to)
    """, (station_id, location_id, on_date, on_date)).fetchall()


def _lines(conn, station_id: str, version: int) -> list[tuple[str, str | None]]:
    return [tuple(row) for row in execute_statement(conn, """
        SELECT duty_code, equipment_key FROM station_duty_roster_lines
        WHERE tenant_id = app_current_tenant() AND station_id = %s AND source_version = %s
        ORDER BY duty_code COLLATE "C", equipment_key COLLATE "C" NULLS FIRST
    """, (station_id, version)).fetchall()]


def _station_refresh(conn, location_id: int, station_id: str, on_date: date, resolver) -> DutyEvidenceRefresh:
    # Serialize with every roster/catalog/evidence writer BEFORE reading, so the source read here is
    # the one the write function materializes (it takes the same lock again, re-entrantly).
    execute_statement(conn, "SELECT public.lock_schedule_evidence(app_current_tenant())")
    station = execute_statement(conn, """
        SELECT location_id FROM stations
        WHERE tenant_id = app_current_tenant() AND station_id = %s AND deleted_at IS NULL
    """, (station_id,)).fetchone()
    if station is None or station[0] != location_id:
        return DutyEvidenceRefresh("unsupported_station", location_id, station_id, on_date)
    versions = _in_force_versions(conn, location_id, station_id, on_date)
    if not versions:
        return DutyEvidenceRefresh("no_source", location_id, station_id, on_date)
    if len(versions) != 1:
        raise DutyEvidenceUnavailable("source_conflict")
    version, complete, valid_from, valid_to = versions[0]
    lines = _lines(conn, station_id, version)
    catalog = engine._read_equipment_catalog(conn)
    try:
        duties = _classify(lines, catalog, on_date, resolver)
    except Exception:  # noqa: BLE001 — any resolver fault aborts the refresh before a write
        raise DutyEvidenceUnavailable("resolver_failed") from None
    digest = source_digest(version, bool(complete), valid_from, valid_to, lines)
    written = execute_statement(
        conn, "SELECT evidence_id, outcome FROM public.refresh_minor_duty_evidence(%s, %s, %s)",
        (station_id, version, digest),
    ).fetchone()
    if written is None:
        raise DutyEvidenceUnavailable("database_error")
    return DutyEvidenceRefresh(
        "current", location_id, station_id, on_date, version, digest, valid_from, valid_to,
        bool(complete), duties, written[0], written[1],
    )


def refresh_station_evidence(conn, location_id: int, station_id: str, on_date: date, *,
                             resolver=resolve_equipment) -> DutyEvidenceRefresh:
    """Make the station's evidence for ``on_date`` current from the canonical roster.

    Runs in a savepoint of the caller's scoped ``app_rw`` transaction: on any failure nothing is
    written and the previous trusted evidence stays as it was. ``resolver`` exists for failure
    testing; it only affects the reported classification, never the persisted content.
    """
    with _typed_failures():
        _require_transaction(conn)
        with conn.transaction():
            _require_writer(conn)
            result = _station_refresh(conn, location_id, station_id, on_date, resolver)
    _record("refreshed", result.outcome or result.status)
    return result


@dataclass(frozen=True)
class _Provenance:
    provenance_id: UUID | None
    outcome: str
    evidence_id: UUID | None = None
    station_id: str | None = None
    local_date: date | None = None


def _provenance(conn, shift_id, employee_id: int) -> _Provenance:
    """Call the provenance function; it re-derives station/date from the persisted assignment itself."""
    row = execute_statement(
        conn, "SELECT provenance_id, outcome, evidence_id, station_id, local_date "
              "FROM public.record_minor_duty_assignment_provenance(%s, %s)",
        (shift_id, employee_id),
    ).fetchone()
    if row is None or len(row) != 5:
        raise DutyEvidenceUnavailable("database_error")
    return _Provenance(*row)


def _producer_schema_absent(conn) -> bool:
    """True only when NEITHER the provenance function NOR the canonical roster is provisioned (0057).

    Then no canonical duty source can exist, so there is nothing to record. A partial schema, or a
    probe that fails, is NOT absent: the caller stays fail closed.
    """
    try:
        with conn.transaction():
            row = execute_statement(conn, """
                SELECT to_regprocedure(%s) IS NULL AND to_regclass('public.station_duty_roster_versions') IS NULL
            """, (_PROVENANCE_FUNCTION,)).fetchone()
    except psycopg.Error:
        return False
    return bool(row and row[0] is True)


def record_assignment_provenance(conn, shift_id, employee_id: int) -> tuple[UUID | None, str]:
    """Persist which source version and catalog records one persisted assignment was judged on.

    Returns ``(provenance_id, outcome)``; outcome is ``created``/``unchanged``, or ``no_source``,
    ``no_station`` or ``assignment_absent`` with no row, or ``schema_absent`` when the database predates
    migration 0058 (no provenance function AND no canonical roster, so no known source can exist).
    Evidence that is not current for the in-force source raises ``DutyEvidenceUnavailable("source_changed")``;
    every other failure, including a partially provisioned schema, is raised typed. Runs in a savepoint.
    """
    try:
        with _typed_failures():
            _require_transaction(conn)
            with conn.transaction():
                _require_writer(conn)
                recorded = _provenance(conn, shift_id, employee_id)
    except DutyEvidenceUnavailable as exc:
        if exc.reason == "schema_unavailable" and _producer_schema_absent(conn):
            _record("skipped", "schema_absent")
            return None, "schema_absent"
        raise
    return recorded.provenance_id, recorded.outcome


def _local_date(start_at: datetime, timezone: str) -> date:
    try:
        return start_at.astimezone(ZoneInfo(timezone)).date()
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise DutyEvidenceUnavailable("database_error") from None


def _assignment(conn, shift_id: UUID, employee_id: int):
    return execute_statement(conn, """
        SELECT sh.shift_id, a.employee_id, sh.location_id, sh.station_id, sh.start_at, t.timezone,
               sh.role, sh.end_at
        FROM shift_assignments a
        JOIN shifts sh ON (sh.tenant_id, sh.shift_id) = (a.tenant_id, a.shift_id)
        JOIN employees e ON (e.tenant_id, e.employee_id) = (a.tenant_id, a.employee_id)
        JOIN tenants t ON t.id = a.tenant_id
        WHERE a.tenant_id = app_current_tenant() AND a.shift_id = %s AND a.employee_id = %s
          AND a.deleted_at IS NULL AND sh.deleted_at IS NULL AND e.deleted_at IS NULL
    """, (shift_id, employee_id)).fetchone()


def _lock_evidence(conn) -> None:
    execute_statement(conn, "SELECT public.lock_schedule_evidence(app_current_tenant())")


def refresh_assignment_evidence(conn, request, *, resolver=resolve_equipment) -> DutyEvidenceRefresh:
    """Refresh the duty evidence (and provenance) for one canonical assignment.

    The session check, the assignment lookup, the station refresh and the provenance write all run in
    ONE savepoint under the typed failure mapping: either all of it is current or nothing changed.

    The tenant evidence lock is taken BEFORE the assignment is read (see the module lock order), so a
    concurrent station/date move either commits first and is read here, or waits for this transaction.
    The assignment is re-read after the refresh, and the provenance function's own station, date and
    evidence must equal what was refreshed; any disagreement raises ``source_changed`` (nothing kept).
    """
    shift_id, employee_id = parse_assignment_request(request)
    with _typed_failures():
        _require_transaction(conn)
        with conn.transaction():
            _require_writer(conn)
            _lock_evidence(conn)
            row = _assignment(conn, shift_id, employee_id)
            if row is None or row[2] is None or row[4] is None:
                raise AssignmentNotFound("assignment not found")
            shift, employee, location_id, station_id, start_at, timezone = row[:6]
            on_date = _local_date(start_at, timezone)
            provenance_id = None
            if station_id is None:
                result = DutyEvidenceRefresh("no_station", location_id, None, on_date)
            else:
                result = _station_refresh(conn, location_id, station_id, on_date, resolver)
                if result.status == "current":
                    recorded = _provenance(conn, shift, employee)
                    if (recorded.provenance_id is None
                            or (recorded.evidence_id, recorded.station_id, recorded.local_date)
                            != (result.evidence_id, station_id, on_date)):
                        raise DutyEvidenceUnavailable("source_changed")
                    provenance_id = recorded.provenance_id
            again = _assignment(conn, shift_id, employee_id)
            if again is None or tuple(again[:6]) != tuple(row[:6]):
                raise DutyEvidenceUnavailable("source_changed")
    _record("refreshed", result.outcome or result.status)
    return replace(result, shift_id=shift, employee_id=employee, provenance_id=provenance_id)


# Current producer evidence for one source version: the header columns AND the facts must equal the
# canonical roster (the same test the write functions apply), so out-of-band fact drift is not current.
_CURRENT_EVIDENCE = """
    SELECT e.evidence_id FROM minor_duty_evidence e
    JOIN station_duty_roster_versions r
      ON (r.tenant_id, r.station_id, r.source_version) = (e.tenant_id, e.station_id, e.source_version)
    WHERE e.tenant_id = app_current_tenant() AND e.station_id = %(station)s AND e.location_id = %(location)s
      AND NOT e.archived AND e.source_version = %(version)s AND e.source_digest = %(digest)s
      AND e.location_id = r.location_id AND e.complete = r.complete
      AND e.valid_from = r.valid_from AND e.valid_to IS NOT DISTINCT FROM r.valid_to
      AND NOT EXISTS (
          (SELECT f.duty_code, f.device_class FROM minor_duty_fact f
           WHERE f.tenant_id = e.tenant_id AND f.evidence_id = e.evidence_id
           EXCEPT ALL
           SELECT l.duty_code, l.equipment_key FROM station_duty_roster_lines l
           WHERE l.tenant_id = e.tenant_id AND l.station_id = e.station_id AND l.source_version = e.source_version)
          UNION ALL
          (SELECT l.duty_code, l.equipment_key FROM station_duty_roster_lines l
           WHERE l.tenant_id = e.tenant_id AND l.station_id = e.station_id AND l.source_version = e.source_version
           EXCEPT ALL
           SELECT f.duty_code, f.device_class FROM minor_duty_fact f
           WHERE f.tenant_id = e.tenant_id AND f.evidence_id = e.evidence_id))
"""


def _source_state(conn, location_id: int, station_id: str, on_date: date) -> tuple[str, str | None]:
    """Whether a canonical source is in force and its producer evidence is current (read only).

    ``("absent", None)`` only when the roster schema is not provisioned or no live source version is
    in force; ``("current", None)`` when exactly one producer row equals the source in header AND
    facts; ``("not_current", "evidence_not_current")`` otherwise (unmaterialized, stale or drifted); or
    ``("error", reason)`` when the state could not be read (never treated as absent).
    """
    try:
        with conn.transaction():
            provisioned = execute_statement(
                conn, "SELECT to_regclass('public.station_duty_roster_versions') IS NOT NULL").fetchone()
            if not provisioned or not provisioned[0]:
                return "absent", None
            versions = _in_force_versions(conn, location_id, station_id, on_date)
            if not versions:
                return "absent", None
            if len(versions) != 1:
                return "error", "source_conflict"
            version, complete, valid_from, valid_to = versions[0]
            digest = source_digest(version, bool(complete), valid_from, valid_to, _lines(conn, station_id, version))
            current = execute_statement(conn, _CURRENT_EVIDENCE, {
                "station": station_id, "location": location_id, "version": version, "digest": digest,
            }).fetchall()
            return ("current", None) if len(current) == 1 else ("not_current", "evidence_not_current")
    except _TIMEOUT_ERRORS:
        return "error", "timeout"
    except _SCHEMA_ERRORS:
        return "error", "schema_unavailable"
    except psycopg.Error:
        return "error", "database_error"


def _assignment_key(row) -> tuple[str, int]:
    return str(row["shift_id"]), row["employee_id"]


def refresh_for_assignments(conn, location_id: int, rows, zone, *, resolver=resolve_equipment,
                            refresh=True, known_failures=None) -> DutyEvidenceGate:
    """Lifecycle hook: refresh every station/date of ``rows`` and report what could not be evaluated.

    Called by the draft-edit, publication and claim checks (``api.schedule_publish._check``) and by
    :func:`judge_assignment`. In an ``app_rw`` transaction each station is refreshed once per in-force
    source version and provenance is recorded for every persisted assignment. In a read-only ``app_ro``
    transaction nothing is written. In both, the persisted state is then checked: an assignment whose
    station has a KNOWN canonical source that failed to refresh, or whose producer evidence is not
    current for that source (including persisted facts that drifted from it), is returned in
    ``unevaluated`` with the typed reason, so the judge fails closed instead of using the role-title
    fallback. Every assignment whose known source IS current is returned in ``known``: the judge never
    uses the role title for it either, so an incomplete or empty roster cannot clear a minor. In an
    ``app_rw`` transaction the recorded provenance must name the same station and venue-local date the
    assignment was judged on, else it is ``unevaluated`` (``source_changed``). Failures are logged,
    traced and returned, never raised into the judge. ``refresh=False`` skips the station refresh (the caller already ran it);
    ``known_failures`` maps ``(station, date)`` to a refresh failure the caller already observed.
    """
    outcomes, unevaluated, known = [], {}, set()
    by_station: dict = {}
    for row in rows:
        station, start = row.get("station_id"), row.get("start_at")
        if station and start is not None:
            by_station.setdefault((str(station), start.astimezone(zone).date()), []).append(row)
    if not by_station:
        return DutyEvidenceGate()
    try:
        _require_transaction(conn)
        with _typed_failures(), conn.transaction():
            role, tenant = _session(conn)
    except DutyEvidenceUnavailable as exc:
        if exc.reason == "unscoped_session":
            _record("skipped", "unscoped_session")
            return DutyEvidenceGate()
        # The session could not even be read: nothing is known, so nothing may fall back.
        return DutyEvidenceGate((exc,), {_assignment_key(r): exc.reason for rs in by_station.values() for r in rs})
    if role not in (_WRITER_ROLE, _READER_ROLE) or not tenant:
        _record("skipped", "unscoped_session")
        return DutyEvidenceGate()
    writer = role == _WRITER_ROLE
    if not writer:
        _record("skipped", "read_only_session")
    failures = dict(known_failures or {})
    covered = []
    for (station, on_date), station_rows in by_station.items():
        if writer and refresh and (station, on_date) not in failures and not any(
            s == station and r.valid_from <= on_date and (r.valid_to is None or on_date < r.valid_to)
            for s, r in covered
        ):
            try:
                result = refresh_station_evidence(conn, location_id, station, on_date, resolver=resolver)
            except DutyEvidenceUnavailable as exc:
                outcomes.append(exc)
                failures[(station, on_date)] = exc.reason
            else:
                outcomes.append(result)
                if result.status == "current":
                    covered.append((station, result))
        state, reason = _source_state(conn, location_id, station, on_date)
        if state == "absent":
            continue  # truly no canonical source: the conservative role-title fallback applies
        reason = failures.get((station, on_date)) or reason
        if reason is not None:
            if (station, on_date) not in failures:  # refresh failures were already recorded
                _record("failed", reason)
            unevaluated.update({_assignment_key(row): reason for row in station_rows})
            continue
        known.update(_assignment_key(row) for row in station_rows)
        if writer:
            for row in station_rows:
                try:
                    _record_matching_provenance(conn, row, station, on_date)
                except DutyEvidenceUnavailable as exc:
                    outcomes.append(exc)
                    unevaluated[_assignment_key(row)] = exc.reason
    return DutyEvidenceGate(tuple(outcomes), unevaluated, frozenset(known))


def _record_matching_provenance(conn, row, station: str, on_date: date) -> None:
    """Record provenance for a persisted assignment and require it to name the judged station/date.

    The function re-derives station and date from the persisted row under the evidence lock. A draft
    row that is not persisted yet (``assignment_absent``) defers its provenance to publication, which
    re-runs this gate; any other disagreement means the assignment changed: ``source_changed``.
    """
    with _typed_failures():
        _require_transaction(conn)
        with conn.transaction():
            _require_writer(conn)
            recorded = _provenance(conn, row["shift_id"], row["employee_id"])
            if recorded.outcome == "assignment_absent":
                return
            if recorded.provenance_id is None or (recorded.station_id, recorded.local_date) != (station, on_date):
                raise DutyEvidenceUnavailable("source_changed")


def judge_assignment(conn, request, *, resolver=resolve_equipment) -> AssignmentJudgement:
    """Refresh one assignment's evidence and judge the minor-occupation rule on it.

    A refresh failure is returned as ``error``. If the assignment's station has a known canonical
    source, the failure makes the judge FAIL the rule (no role-title fallback); only a truly absent
    source keeps the conservative ``Register``-only allow-list.
    """
    refresh = error = None
    try:
        refresh = refresh_assignment_evidence(conn, request, resolver=resolver)
    except DutyEvidenceUnavailable as exc:
        error = exc
    shift_id, employee_id = parse_assignment_request(request)
    with _typed_failures(), conn.transaction():
        row = _assignment(conn, shift_id, employee_id)
        tenant = execute_statement(conn, "SELECT app_current_tenant()").fetchone()[0]
    if row is None or row[2] is None or row[4] is None:
        raise AssignmentNotFound("assignment not found")
    _, _, location_id, station_id, start_at, timezone, role, end_at = row
    zone = ZoneInfo(timezone)
    on_date = _local_date(start_at, timezone)
    gate_row = {"shift_id": shift_id, "employee_id": employee_id, "station_id": station_id, "start_at": start_at}
    known = {(station_id, on_date): error.reason} if error is not None and station_id else None
    # The refresh already ran (or failed) above; the gate only checks the persisted state now.
    gate = refresh_for_assignments(conn, location_id, [gate_row], zone, resolver=resolver, refresh=False,
                                   known_failures=known) if station_id else DutyEvidenceGate()
    proposal = engine.Proposal(
        tenant_id=str(tenant), location_id=location_id, employee_id=employee_id, role=role,
        start_at=start_at, end_at=end_at, breaks=[], shift_id=str(shift_id),
        assignment_stations=(station_id,) if station_id else None,
    )
    snapshot = replace(engine.load_scoped_snapshot(conn, proposal), unevaluated_duty=dict(gate.unevaluated),
                       known_duty_source=frozenset(gate.known))
    evaluation = engine.evaluate(proposal, snapshot=snapshot)
    rule_result = next((r for r in evaluation.results if r.rule_id == engine.MINOR_OCCUPATION_RULE_ID), None)
    return AssignmentJudgement(refresh, error, rule_result, evaluation)
