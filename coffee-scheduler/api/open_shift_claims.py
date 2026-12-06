"""Authorized, versioned awards from posted vacancies."""

import hashlib
import hmac
import json
import os
from datetime import UTC, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agents.scheduler.inputs import SolverInputError, load_shift_rules
from agents.scheduler.shifts import RULE_MIN_REST_HOURS, SolverModelError, find_rule_value
from compliance.engine import age_on
from data_access.session import execute_statement

from . import duty_evidence
from .open_shifts import _vacancy, _validate_time
from .schedule_coverage import check_coverage
from .schedule_publish import PublicationError, _assignments, _check, _snapshot, lock_store_week, write_publication

QUOTE_SECONDS = 300
RESERVATION_DURATION = timedelta(minutes=15)
MAX_RESERVATION_SECONDS = int(timedelta(days=7).total_seconds())
CLAIM_FIELDS = "id, posting_id, status, expires_at, confirmed_version"
Quote = Annotated[str, Field(max_length=86, pattern=r"^[0-9]{1,20}\.[0-9a-f]{64}$")]


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    quote: Quote | None = None


class ClaimQuoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote: Quote | None


class ClaimDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: StrictBool


def _query(conn, statement, args=()):
    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(cursor, statement, args).fetchall()


def _fail(status, code, message, issues=None):
    error = PublicationError(status, message, issues)
    error.detail["code"] = code
    raise error


def _reservation_duration():
    raw = os.environ.get("OPEN_SHIFT_RESERVATION_SECONDS")
    if raw is None:
        return RESERVATION_DURATION
    if raw.isascii() and raw.isdecimal() and len(raw) <= len(str(MAX_RESERVATION_SECONDS)):
        seconds = int(raw)
        if 1 <= seconds <= MAX_RESERVATION_SECONDS:
            return timedelta(seconds=seconds)
    _fail(503, "reservation_unavailable", "The approval reservation duration is unavailable.")


def _authorize(conn, actor, employee):
    authorized, = execute_statement(conn, "SELECT public.open_shift_actor_matches(%s, %s)", (actor, employee)).fetchone()
    if not authorized:
        _fail(403, "forbidden", "This action is unavailable for the account.")


def _opening(conn, tenant_id, posting_id):
    rows = _query(conn, """
        SELECT id, shift_id, schedule_id, schedule_version, mode
        FROM open_shift_postings WHERE tenant_id = app_current_tenant() AND id = %s
    """, (posting_id,))
    if not rows:
        _fail(404, "not_found", "Opening not found.")
    opening, = rows
    target = _vacancy(conn, opening["shift_id"])
    lock_store_week(conn, tenant_id, target)
    current = _vacancy(conn, opening["shift_id"], lock=True)
    if any(current[key] != target[key] for key in ("schedule_id", "location_id", "week_start")):
        _fail(409, "stale_version", "The published schedule changed.")
    return opening, current


def _current(opening, target, now):
    if (opening["schedule_id"], opening["schedule_version"]) != (target["schedule_id"], target["version"]):
        _fail(409, "stale_version", "The published schedule changed.")
    if target["status"] != "published" or target["location_id"] != target["shift_location"]:
        _fail(409, "stale_version", "The schedule is no longer current.")
    _validate_time(target, now)
    if target["version"] >= 2**31 - 1:
        _fail(409, "version_limit", "The schedule version cannot be advanced.")


def _candidate(conn, opening, target, employee):
    rows = _query(conn, """
        SELECT employee_id, role, skill_level, home_location_id, cross_location_eligible,
               food_protection_cert, is_key_holder, cash_authorised, dob
        FROM employees WHERE tenant_id = app_current_tenant() AND employee_id = %s AND deleted_at IS NULL
    """, (employee,))
    if not rows:
        _fail(422, "eligibility", "Employee scheduling evidence is unavailable.")
    person, = rows
    return {
        **person, "shift_id": opening["shift_id"], "location_id": target["location_id"],
        "start_at": target["start_at"], "end_at": target["end_at"], "required_role": target["role"],
        "station_id": target["station_id"], "is_meal_break_covered": None,
    }


def _staff_facts(conn, row, zone, now):
    start, end = row["start_at"].astimezone(zone), row["end_at"].astimezone(zone)
    day, last_day = start.date(), (row["end_at"].astimezone(UTC) - timedelta(microseconds=1)).astimezone(zone).date()
    if (row["role"] != row["required_role"] or not row["skill_level"] or row["dob"] is None
            or (row["home_location_id"] != row["location_id"] and row["cross_location_eligible"] is not True)
            or (row["required_role"] == "Register" and row["cash_authorised"] is not True)):
        _fail(422, "staff_eligibility", "The employee is not eligible for this role and location.")
    employee = row["employee_id"]
    if execute_statement(conn, """
        SELECT EXISTS (SELECT 1 FROM time_off_requests
            WHERE tenant_id = app_current_tenant() AND employee_id = %s AND status = 'approved'
              AND decided_at <= %s AND start_date <= %s AND end_date >= %s)
    """, (employee, now, last_day, day)).fetchone()[0]:
        _fail(422, "availability", "The employee is unavailable for this interval.")
    for offset in range((last_day - day).days + 1):
        current = day + timedelta(days=offset)
        if age_on(row["dob"], current) < 18 and not execute_statement(conn, """
            SELECT EXISTS (SELECT 1 FROM employee_credentials
                WHERE tenant_id = app_current_tenant() AND employee_id = %s AND credential_type = 'minor_work_permit'
                  AND valid_from <= %s AND (valid_to IS NULL OR valid_to > %s))
        """, (employee, current, current)).fetchone()[0]:
            _fail(422, "minor_work_permit", "A valid work permit is required.")
        windows = execute_statement(conn, """
            SELECT day_of_week, start_minute, end_minute, is_available FROM employee_availability
            WHERE tenant_id = app_current_tenant() AND employee_id = %s
              AND effective_from <= %s AND (effective_to IS NULL OR effective_to > %s)
            ORDER BY start_minute, end_minute
        """, (employee, current, current)).fetchall()
        if windows:
            if start.utcoffset() != end.utcoffset():
                _fail(409, "availability_unavailable", "Explicit availability across a timezone transition needs review.")
            low = start.hour * 60 + start.minute if current == day else 0
            high = end.hour * 60 + end.minute if current == end.date() else 1440
            high += int(current == end.date() and bool(end.second or end.microsecond))
            # Round boundaries outward. Adjacent positive rows form one window.
            for weekday, lower, upper, allowed in windows:
                if weekday == current.weekday() and allowed and lower <= low < upper:
                    low = upper
            if low < high:
                _fail(422, "availability", "The employee's available time does not cover the interval.")


def eligible(conn, tenant_id, target, existing, row, now, entitlements=None):
    zone = ZoneInfo(target["timezone"])
    _staff_facts(conn, row, zone, now)
    if row["station_id"] is not None:
        if execute_statement(conn, """
            SELECT 1 FROM stations WHERE tenant_id = app_current_tenant() AND location_id = %s
              AND station_id = %s AND staffed_by_role = %s AND deleted_at IS NULL
        """, (row["location_id"], row["station_id"], row["required_role"])).fetchone() is None:
            _fail(422, "station_unavailable", "The station is unavailable for this role.")
        if any(peer["station_id"] == row["station_id"] and
               (peer["start_at"] is None or peer["end_at"] is None or
                (peer["start_at"] < row["end_at"] and row["start_at"] < peer["end_at"])) for peer in existing):
            _fail(422, "station_occupied", "The station has an overlapping assignment.")
    try:
        rest = find_rule_value(load_shift_rules(conn), RULE_MIN_REST_HOURS)
        if not rest.is_finite() or rest < 0 or rest > 168:
            raise ValueError
    except (ValueError, TypeError, SolverInputError, SolverModelError):
        _fail(409, "compliance_unavailable", "The minimum rest policy is unavailable.")
    buffer = timedelta(microseconds=int(rest * Decimal(3_600_000_000)))
    if execute_statement(conn, """
        SELECT EXISTS (
            SELECT 1 FROM shift_assignments a
            JOIN shifts sh USING (tenant_id, shift_id)
            JOIN schedules s USING (tenant_id, schedule_id)
            WHERE a.tenant_id = app_current_tenant() AND a.employee_id = %s
              AND s.status = 'published' AND s.deleted_at IS NULL
              AND sh.deleted_at IS NULL AND a.deleted_at IS NULL
              AND (sh.start_at IS NULL OR sh.end_at IS NULL OR (sh.start_at < %s AND sh.end_at > %s))
        )
    """, (row["employee_id"], row["end_at"] + buffer, row["start_at"] - buffer)).fetchone()[0]:
        _fail(422, "rest_or_overlap", "The position conflicts with an existing assignment.",
              [{"rule_id": RULE_MIN_REST_HOURS}])
    first_day = row["start_at"].astimezone(zone).date()
    last_day = (row["end_at"].astimezone(UTC) - timedelta(microseconds=1)).astimezone(zone).date()
    if execute_statement(conn, """
        SELECT EXISTS (
            SELECT 1 FROM generate_series(0, %s) AS day(offset_days)
            JOIN coverage_rules c ON c.tenant_id = app_current_tenant()
              AND c.rule_id = 'COV-FPC' AND c.deleted_at IS NULL
              AND (c.location_id IS NULL OR c.location_id = %s)
              AND (c.validity IS NULL OR (%s::date + day.offset_days) <@ c.validity)
              AND 'LAW' = ANY(regexp_split_to_array(upper(c.basis), '[^A-Z0-9]+'))
            WHERE NOT EXISTS (
                SELECT 1 FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
                WHERE r.tenant_id = c.tenant_id AND r.rule_id = 'NYC-FPC-COVERAGE'
                  AND r.metric = 'supervising_certified_staff_on_site' AND r.verification_status = 'VERIFIED'
                  AND r.deleted_at IS NULL AND r.jurisdiction = ANY(string_to_array(t.jurisdiction, '+'))
                  AND r.effective_from <= (%s::date + day.offset_days)
                  AND (r.effective_to IS NULL OR r.effective_to > (%s::date + day.offset_days))
            )
        )
    """, ((last_day - first_day).days, target["location_id"], first_day, first_day, first_day)).fetchone()[0]:
        _fail(409, "compliance_unavailable", "Verified supervising coverage is unavailable.",
              [{"rule_id": "NYC-FPC-COVERAGE"}])
    premiums = []
    proposed = [*existing, row]
    issues = _check(
        conn, tenant_id, target, proposed, now, changed_assignment=(row["shift_id"], row["employee_id"]),
        premiums=premiums, entitlements=entitlements, require_verified=True,
    )
    coverage, _ = check_coverage(conn, target, zone, proposed, [row])
    if issues or coverage:
        # Domain diagnostics can name other employees or show pay data.
        _fail(422, "compliance", "The position could not be confirmed under scheduling rules.",
              [{"rule_id": issue.get("rule_id"), "group": issue["group"]} for issue in issues + coverage])
    if any(cost == "None" or not Decimal(cost).is_finite() or Decimal(cost) < 0 for _, cost in premiums):
        _fail(409, "quote_unavailable", "The premium cannot be calculated.")
    return sorted(premiums)


def _identity(entitlements):
    """The typed entitlement identity to bind into the quote fingerprint, or None when none applies.

    The list is populated by the SHARED compliance evaluation (engine.spread_entitlements via _check),
    so it cannot diverge from the priced premium. Sorted for a stable fingerprint. None (empty) keeps
    the pre-authority result-only fingerprint, so a tenant that never provisioned a spread entitlement
    is unchanged."""
    return sorted(entitlements) if entitlements else None


def _price_fingerprint(opening, employee, premiums, identity=None):
    payload = [str(opening["id"]), opening["schedule_version"], employee, premiums]
    # Bind the typed entitlement identity into what is signed and acknowledged. Appended only when an
    # authority supplies one, so a tenant without the CS-021e authority keeps its exact prior
    # fingerprint and quote/claim behavior; when present, a changed workday/employer/eligibility set
    # changes the identity and invalidates a stale acknowledgement.
    if identity is not None:
        payload.append(identity)
    text = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _sign_quote(actor, fingerprint, deadline):
    secret = os.environ.get("OPEN_SHIFT_QUOTE_SECRET", "").encode()
    if len(secret) < 32:
        _fail(503, "quote_unavailable", "The premium preview is unavailable.")
    return hmac.digest(secret, f"{actor}:{fingerprint}:{deadline}".encode(), "sha256").hex()


def _verify_quote(opening, actor, employee, premiums, quote, now, identity=None):
    current = _price_fingerprint(opening, employee, premiums, identity)
    if quote:
        try:
            deadline, digest = quote.split(".", 1)
            remaining = int(deadline) - now.timestamp()
            if 0 < remaining <= QUOTE_SECONDS and hmac.compare_digest(digest, _sign_quote(actor, current, deadline)):
                return current
        except (AttributeError, ValueError):
            pass
        _fail(409, "new_quote_required", "The price preview changed or expired.")
    if any(Decimal(price) != 0 for _, price in premiums):
        _fail(409, "new_quote_required", "Preview and acknowledge the premium before confirming.")
    return current


def preview(conn, tenant_id, actor, employee, posting_id):
    opening, target = _opening(conn, tenant_id, posting_id)
    _authorize(conn, actor, employee)
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    _ensure_available(conn, posting_id, opening["shift_id"], now)
    row = _candidate(conn, opening, target, employee)
    entitlements = []
    premiums = eligible(conn, tenant_id, target, _assignments(conn, target["schedule_id"]), row, now, entitlements)
    identity = _identity(entitlements)
    # Eligibility runs several queries, so the pre-eligibility clock is stale. Re-read the
    # database clock and recheck the shift cutoff with the same guard the route uses before
    # signing, so a quote is never issued against an instant that has since crossed the
    # authoritative database-time shift start.
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    return _quote_preview(opening, actor, employee, premiums, now, target["start_at"], identity)


def _quote_preview(opening, actor, employee, premiums, now, cutoff, identity=None):
    # The signed offer cannot advertise (or, once bound, outlast) an expiry past the
    # authoritative claim cutoff: the database-time shift start, and the reservation
    # expiry when repricing a pending claim. The deadline is bound into the signature,
    # so capping it here is enforced by _verify_quote at award/approval time.
    deadline = min(int(now.timestamp()) + QUOTE_SECONDS, int(cutoff.timestamp()))
    quote = None
    if any(Decimal(price) != 0 for _, price in premiums):
        if deadline <= now.timestamp():
            # Integer-second signing floors the cutoff downward, so no valid integer
            # deadline exists inside the final second before the authoritative cutoff.
            # Refuse rather than hand back a born-expired offer (one _verify_quote would
            # reject at once) when the cutoff shares the current second or has been
            # crossed during eligibility evaluation.
            _fail(409, "new_quote_required", "The opening is too close to its cutoff to confirm a premium.")
        digest = _sign_quote(actor, _price_fingerprint(opening, employee, premiums, identity), deadline)
        quote = f"{deadline}.{digest}"
    return {"opening_id": opening["id"], "schedule_version": opening["schedule_version"], "premiums": premiums,
            "quote": quote, "expires_at": deadline if quote else None}


def review_pending_quote(conn, tenant_id, actor, employee, claim_id, update: ClaimQuoteUpdate | None):
    _authorize(conn, actor, employee)
    rows = _query(conn, f"""
        SELECT {CLAIM_FIELDS} FROM open_shift_claims
        WHERE tenant_id=app_current_tenant() AND claimant=%s AND employee_id=%s AND id=%s
    """, (actor, employee, claim_id))
    if not rows:
        _fail(404, "not_found", "Claim not found.")
    opening, target = _opening(conn, tenant_id, rows[0]["posting_id"])
    record, = _query(conn, f"""
        SELECT {CLAIM_FIELDS} FROM open_shift_claims
        WHERE tenant_id=app_current_tenant() AND id=%s FOR UPDATE
    """, (claim_id,))
    if record["status"] != "pending":
        _fail(409, "stale_claim", "This claim is no longer pending.")
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    if record["expires_at"] <= now:
        _fail(409, "expired", "This reservation has expired.")
    existing = _assignments(conn, target["schedule_id"])
    if any(row["shift_id"] == opening["shift_id"] for row in existing):
        _fail(409, "already_taken", "This opening is already taken.")
    candidate = _candidate(conn, opening, target, employee)
    entitlements = []
    premiums = eligible(conn, tenant_id, target, existing, candidate, now, entitlements)
    identity = _identity(entitlements)
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    if record["expires_at"] <= now:
        _fail(409, "expired", "This reservation has expired.")
    if update is None:
        cutoff = min(target["start_at"], record["expires_at"])
        return _quote_preview(opening, actor, employee, premiums, now, cutoff, identity)
    accepted = _verify_quote(opening, actor, employee, premiums, update.quote, now, identity)
    execute_statement(conn, """
        UPDATE open_shift_claims SET quote=%s
        WHERE tenant_id=app_current_tenant() AND id=%s
    """, (accepted, claim_id))
    return record


def _ensure_available(conn, posting_id, shift_id, now):
    in_use, = execute_statement(conn, """
        SELECT EXISTS (SELECT 1 FROM shift_assignments WHERE tenant_id = app_current_tenant()
                       AND shift_id = %s AND deleted_at IS NULL)
            OR EXISTS (SELECT 1 FROM open_shift_claims WHERE tenant_id = app_current_tenant() AND posting_id = %s
                       AND (status = 'confirmed' OR (status = 'pending' AND expires_at > %s)))
    """, (shift_id, posting_id, now)).fetchone()
    if in_use:
        _fail(409, "already_taken", "This opening is already taken or reserved.")


def claim(conn, tenant_id, actor, employee, posting_id, request_id, quote):
    opening, target = _opening(conn, tenant_id, posting_id)
    _authorize(conn, actor, employee)
    replay = _query(conn, f"""
        SELECT {CLAIM_FIELDS}, submitted_quote FROM open_shift_claims
        WHERE tenant_id = app_current_tenant() AND claimant = %s AND request_id = %s
    """, (actor, request_id))
    if replay:
        previous, = replay
        if previous["posting_id"] != posting_id or previous.pop("submitted_quote") != quote:
            _fail(409, "request_key_conflict", "The request key was already used.")
        return previous
    duration = _reservation_duration() if opening["mode"] == "approval" else RESERVATION_DURATION
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _ensure_available(conn, posting_id, opening["shift_id"], now)
    _current(opening, target, now)
    existing = _assignments(conn, target["schedule_id"])
    row = _candidate(conn, opening, target, employee)
    entitlements = []
    premiums = eligible(conn, tenant_id, target, existing, row, now, entitlements)
    identity = _identity(entitlements)
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    accepted = _verify_quote(opening, actor, employee, premiums, quote, now, identity)
    execute_statement(conn, """
        UPDATE open_shift_claims SET status = 'expired'
        WHERE tenant_id = app_current_tenant() AND posting_id = %s AND status = 'pending' AND expires_at <= %s
    """, (posting_id, now))
    record, = _query(conn, f"""
        INSERT INTO open_shift_claims
            (tenant_id, posting_id, claimant, employee_id, request_id, quote, submitted_quote, status, expires_at)
        VALUES (app_current_tenant(), %s, %s, %s, %s, %s, %s, 'pending', %s)
        RETURNING {CLAIM_FIELDS}
    """, (posting_id, actor, employee, request_id, accepted, quote,
          min(now + duration, target["start_at"])))
    if opening["mode"] == "approval":
        return record
    return _confirm(conn, target, actor, record["id"], existing, row, now)


def _confirm(conn, target, actor, claim_id, existing, row, now):
    execute_statement(conn, """
        INSERT INTO shift_assignments (tenant_id, shift_id, employee_id)
        VALUES (app_current_tenant(), %s, %s)
    """, (row["shift_id"], row["employee_id"]))
    # CS-021i: the claimed assignment now exists, so record which canonical duty source version and
    # catalog records it was judged on. Evidence that changed since the judgement refuses the claim.
    try:
        duty_evidence.record_assignment_provenance(conn, row["shift_id"], row["employee_id"])
    except duty_evidence.DutyEvidenceUnavailable as exc:
        if exc.reason != "unscoped_session":
            _fail(409, "compliance_unavailable", "Duty evidence changed while confirming. Retry the claim.")
    version = target["version"] + 1
    ordered = sorted([*existing, row], key=lambda shift: (shift["start_at"], shift["shift_id"], shift["employee_id"]))
    write_publication(conn, target, actor, now, version, _snapshot(existing), _snapshot(ordered))
    updated, = _query(conn, f"""
        UPDATE open_shift_claims SET status = 'confirmed', decided_by = %s, schedule_id = %s, confirmed_version = %s
        WHERE tenant_id = app_current_tenant() AND id = %s AND status = 'pending'
        RETURNING {CLAIM_FIELDS}
    """, (actor, target["schedule_id"], version, claim_id))
    return updated


def decide(conn, tenant_id, actor, claim_id, approve):
    _authorize(conn, actor, None)
    rows = _query(conn, "SELECT posting_id FROM open_shift_claims WHERE tenant_id = app_current_tenant() AND id = %s",
                  (claim_id,))
    if not rows:
        _fail(404, "not_found", "Claim not found.")
    opening, target = _opening(conn, tenant_id, rows[0]["posting_id"])
    record, = _query(conn, f"""
        SELECT {CLAIM_FIELDS}, claimant, employee_id, quote FROM open_shift_claims
        WHERE tenant_id = app_current_tenant() AND id = %s FOR UPDATE
    """, (claim_id,))
    if record["status"] != "pending":
        if record["status"] == ("confirmed" if approve else "rejected"):
            return {key: record[key] for key in CLAIM_FIELDS.split(", ")}
        _fail(409, "stale_claim", "This claim is no longer pending.")
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    if record["expires_at"] <= now:
        _fail(409, "expired", "This reservation has expired.")
    if not approve:
        updated, = _query(conn, f"""
            UPDATE open_shift_claims SET status = 'rejected', decided_by = %s
            WHERE tenant_id = app_current_tenant() AND id = %s RETURNING {CLAIM_FIELDS}
        """, (actor, claim_id))
        return updated
    _authorize(conn, record["claimant"], record["employee_id"])
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    if record["expires_at"] <= now:
        _fail(409, "expired", "This reservation has expired.")
    existing = _assignments(conn, target["schedule_id"])
    if any(row["shift_id"] == opening["shift_id"] for row in existing):
        _fail(409, "already_taken", "This opening is already taken.")
    row = _candidate(conn, opening, target, record["employee_id"])
    entitlements = []
    premiums = eligible(conn, tenant_id, target, existing, row, now, entitlements)
    identity = _identity(entitlements)
    if record["quote"] != _price_fingerprint(opening, record["employee_id"], premiums, identity):
        _fail(409, "new_quote_required", "The price changed since the claim was submitted.")
    now, = execute_statement(conn, "SELECT clock_timestamp()").fetchone()
    _current(opening, target, now)
    if record["expires_at"] <= now:
        _fail(409, "expired", "This reservation has expired.")
    return _confirm(conn, target, actor, claim_id, existing, row, now)


def own_claims(conn, actor, employee):
    _authorize(conn, actor, employee)
    return _query(conn, """
        SELECT c.id, c.posting_id,
               CASE WHEN c.status = 'pending' AND c.expires_at <= statement_timestamp()
                    THEN 'expired' ELSE c.status END AS status,
               c.expires_at, c.confirmed_version, sh.start_at, sh.end_at, sh.location_id, s.week_start
        FROM open_shift_claims c
        JOIN open_shift_postings p ON (p.tenant_id, p.id) = (c.tenant_id, c.posting_id)
        JOIN schedules s ON (s.tenant_id, s.schedule_id) = (p.tenant_id, p.schedule_id)
        JOIN shifts sh ON (sh.tenant_id, sh.shift_id) = (p.tenant_id, p.shift_id)
        WHERE c.tenant_id = app_current_tenant() AND c.claimant = %s AND c.employee_id = %s
        ORDER BY c.expires_at DESC, c.id LIMIT 100
    """, (actor, employee))


def outcome_notices(conn, actor, employee):
    _authorize(conn, actor, employee)
    return _query(conn, """
        SELECT n.claim_id AS id, n.outcome, n.created_at, n.read_at
        FROM open_shift_outcome_notifications n
        JOIN open_shift_claims c ON (c.tenant_id,c.id)=(n.tenant_id,n.claim_id)
        WHERE n.tenant_id=app_current_tenant() AND c.claimant=%s AND c.employee_id=%s
        ORDER BY n.created_at DESC,n.claim_id LIMIT 100
    """, (actor, employee))


def read_outcome_notice(conn, actor, employee, claim_id):
    _authorize(conn, actor, employee)
    rows = _query(conn, """
        UPDATE open_shift_outcome_notifications n SET read_at=COALESCE(n.read_at,clock_timestamp())
        FROM open_shift_claims c
        WHERE (c.tenant_id,c.id)=(n.tenant_id,n.claim_id)
          AND n.tenant_id=app_current_tenant() AND c.claimant=%s AND c.employee_id=%s AND n.claim_id=%s
        RETURNING n.claim_id AS id, n.outcome, n.created_at, n.read_at
    """, (actor, employee, claim_id))
    if not rows:
        _fail(404, "not_found", "Notification not found.")
    return rows[0]


def manager_queue(conn, actor):
    _authorize(conn, actor, None)
    return _query(conn, """
        SELECT c.id, c.posting_id, c.employee_id, c.expires_at, sh.start_at, sh.end_at, sh.location_id
        FROM open_shift_claims c
        JOIN open_shift_postings p ON (p.tenant_id, p.id) = (c.tenant_id, c.posting_id)
        JOIN schedules s ON (s.tenant_id, s.schedule_id, s.version) = (p.tenant_id, p.schedule_id, p.schedule_version)
        JOIN shifts sh ON (sh.tenant_id, sh.shift_id, sh.schedule_id) = (p.tenant_id, p.shift_id, p.schedule_id)
        WHERE c.tenant_id = app_current_tenant() AND c.status = 'pending' AND c.expires_at > statement_timestamp()
          AND s.status = 'published' AND s.deleted_at IS NULL AND sh.deleted_at IS NULL
          AND sh.start_at > statement_timestamp()
        ORDER BY c.expires_at, c.id LIMIT 100
    """)


def withdraw(conn, tenant_id, actor, employee, claim_id):
    _authorize(conn, actor, employee)
    rows = _query(conn, """
        SELECT posting_id FROM open_shift_claims WHERE tenant_id = app_current_tenant()
          AND claimant = %s AND id = %s
    """, (actor, claim_id))
    if not rows:
        _fail(404, "not_found", "Claim not found.")
    _opening(conn, tenant_id, rows[0]["posting_id"])
    updated = _query(conn, f"""
        UPDATE open_shift_claims SET status = 'withdrawn', decided_by = %s
        WHERE tenant_id = app_current_tenant() AND claimant = %s AND id = %s AND status = 'pending'
          AND expires_at > clock_timestamp()
        RETURNING {CLAIM_FIELDS}
    """, (actor, actor, claim_id))
    if updated:
        return updated[0]
    replay = _query(conn, f"""
        SELECT {CLAIM_FIELDS} FROM open_shift_claims
        WHERE tenant_id = app_current_tenant() AND claimant = %s AND id = %s AND status = 'withdrawn'
    """, (actor, claim_id))
    if replay:
        return replay[0]
    _fail(409, "stale_claim", "This reservation is no longer pending.")
