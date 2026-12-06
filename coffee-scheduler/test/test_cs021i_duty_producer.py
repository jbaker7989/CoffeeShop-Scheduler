"""CS-021i — trusted duty/equipment evidence producer (offline unit tests).

The producer (``api/duty_evidence.py``) takes only a canonical assignment identifier, derives the
tenant from the scoped session and the employee/station/date from the canonical assignment row,
reads the canonical station duty roster, resolves every equipment key through the CS-021j catalog
on the assignment date, and asks the trusted database function to materialize the evidence. These
tests use a scripted fake connection; the real PostgreSQL behavior is in
``test_cs021i_duty_producer_db.py``. ``FED-MINOR-1415-OCCUPATION`` stays VERIFY (F19.ac4).

Run: python3 -m pytest test/test_cs021i_duty_producer.py -q
"""

import hashlib
import logging
import sys
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import duty_evidence  # noqa: E402
from api.duty_evidence import (  # noqa: E402
    AssignmentNotFound,
    DutyEvidenceUnavailable,
    ForgedClaimRejected,
    parse_assignment_request,
    refresh_assignment_evidence,
    refresh_for_assignments,
    refresh_station_evidence,
    source_digest,
)
from compliance.equipment_catalog import EquipmentClassification  # noqa: E402

TENANT = "00000000-0000-0000-0000-000000000001"
SHIFT = UUID("11111111-2222-3333-4444-555555555555")
STATION = "5:REGISTER-1"
DAY = date(2026, 11, 18)
SOURCE_URL = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
              "subpart-C/section-570.34")


def _catalog_row(key="automatic_coffee_machine", classification="PERMITTED"):
    cite = "29 CFR 570.34(i)" if classification == "PERMITTED" else "29 CFR 570.33(e)"
    return EquipmentClassification(
        tenant_id=TENANT, classification_id=str(uuid4()), equipment_key=key,
        operation_code="operate_coffee_equipment", classification=classification, cfr_citation=cite,
        source_url=SOURCE_URL, approval_reference="TEST-FIXTURE-NOT-APPROVED",
        approved_on=date(2026, 1, 1), effective_from=date(2026, 1, 1), effective_to=None,
    )


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Info:
    transaction_status = 2  # psycopg INTRANS


class FakeConn:
    """A scripted connection: every statement is recorded and answered from ``self.answers``.

    ``answers`` maps a distinctive SQL fragment to rows (or to an exception to raise). The fake
    models the savepoint contract: statements executed inside ``transaction()`` are discarded when
    the block raises, so tests can assert that a failed refresh leaves no write behind.
    """

    def __init__(self, answers=None, *, role="app_rw", tenant=TENANT, autocommit=False):
        self.answers = dict(answers or {})
        self.role, self.tenant, self.autocommit = role, tenant, autocommit
        self.info = _Info()
        self.statements = []
        self.committed_writes = []
        self._pending = None

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if "current_user" in sql and "app.tenant_id" in sql:
            return _Result([(self.role, self.tenant)])
        for fragment, answer in self.answers.items():
            if fragment in sql:
                if isinstance(answer, BaseException):
                    raise answer
                if callable(answer):
                    answer = answer(sql, params)
                if "refresh_minor_duty_evidence" in sql:
                    target = self._pending if self._pending is not None else self.committed_writes
                    target.append(params)
                return _Result(answer)
        return _Result([])

    @contextmanager
    def transaction(self):
        outer, self._pending = self._pending, []
        try:
            yield self
        except BaseException:
            self._pending = outer
            raise
        pending, self._pending = self._pending, outer
        (self._pending if self._pending is not None else self.committed_writes).extend(pending)


EVIDENCE = UUID("99999999-8888-7777-6666-555555555555")


def _provenance_answer(station=STATION, day=DAY, evidence=EVIDENCE):
    """The provenance function's row: it reports the station/date/evidence it derived itself."""
    return [(uuid4(), "created", evidence, station, day)]


def _answers(lines, *, catalog=(), complete=True, station_location=5, versions=None, write=None, current=False,
             provenance=None):
    version_rows = versions if versions is not None else [(3, complete, date(2026, 1, 1), None)]
    return {
        # The read-only currency check (header AND facts equal the source); listed first so the
        # roster fragments below do not answer it.
        "FROM minor_duty_evidence e": [(EVIDENCE,)] if current else [],
        "FROM stations": [(station_location,)] if station_location is not None else [],
        "FROM station_duty_roster_versions": version_rows,
        "FROM station_duty_roster_lines": list(lines),
        "FROM minor_equipment_classifications": [
            (r.tenant_id, r.classification_id, r.equipment_key, r.operation_code, r.classification,
             r.cfr_citation, r.source_url, r.approval_reference, r.approved_on, r.effective_from,
             r.effective_to) for r in catalog
        ],
        "refresh_minor_duty_evidence": write if write is not None else [(EVIDENCE, "created")],
        "record_minor_duty_assignment_provenance": provenance if provenance is not None else _provenance_answer(),
        "to_regclass": [(True,)],  # the roster schema is provisioned
    }


# ---------------------------------------------------------------- request boundary (forged claims)

# spec: F19.ac38 — only the canonical assignment identifier is accepted.
def test_parse_accepts_only_canonical_assignment_identifier():
    assert parse_assignment_request({"assignment_id": f"{SHIFT}:1001"}) == (SHIFT, 1001)


# spec: F19.ac38 — duty, equipment, tenant, employee, source and classification claims are rejected.
@pytest.mark.parametrize("field", [
    "duties", "duty_code", "equipment", "equipment_key", "device_class", "tenant_id", "employee_id",
    "location_id", "station_id", "source", "source_version", "classification", "complete",
    "approval_reference",
])
def test_forged_request_fields_are_rejected(field):
    conn = FakeConn(_answers([("cashiering", None)]))
    with pytest.raises(ForgedClaimRejected) as caught:
        refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001", field: "forged"})
    assert field in caught.value.fields
    assert conn.statements == []  # rejected before any database access
    assert conn.committed_writes == []


# spec: F19.ac38 — malformed identifiers and non-mapping requests are rejected, never coerced.
@pytest.mark.parametrize("request_value", [
    {}, {"assignment_id": None}, {"assignment_id": 7}, {"assignment_id": "not-a-uuid:1"},
    {"assignment_id": f"{SHIFT}"}, {"assignment_id": f"{SHIFT}:x"}, {"assignment_id": f"{SHIFT}:1:2"},
    {"assignment_id": f"{SHIFT}:99999999999"}, {"assignment_id": f" {SHIFT}:1"}, [("assignment_id", "x")],
])
def test_malformed_assignment_identifier_rejected(request_value):
    with pytest.raises(ForgedClaimRejected):
        parse_assignment_request(request_value)


# spec: F19.ac38 — the producer exposes no parameter through which a caller can supply duty content.
def test_producer_signatures_accept_no_duty_content():
    import inspect
    forbidden = {"duties", "equipment", "classification", "tenant_id", "employee_id", "source", "complete"}
    for fn in (refresh_assignment_evidence, refresh_station_evidence, refresh_for_assignments):
        assert forbidden.isdisjoint(inspect.signature(fn).parameters), fn.__name__


# ---------------------------------------------------------------- session scope

# spec: F19.ac43 — refresh requires a tenant-scoped app_rw transaction; tenant comes from the session.
@pytest.mark.parametrize("kwargs", [
    {"role": "app_ro"}, {"role": "minor_duty_ops"}, {"role": "coffeeshop"}, {"tenant": None},
    {"tenant": ""}, {"autocommit": True},
])
def test_unscoped_session_refused(kwargs):
    conn = FakeConn(_answers([("cashiering", None)]), **kwargs)
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_station_evidence(conn, 5, STATION, DAY)
    assert caught.value.reason == "unscoped_session"
    assert conn.committed_writes == []


# spec: F19.ac37 — an assignment invisible to the scoped tenant (absent or cross-tenant) is not found.
def test_unknown_or_cross_tenant_assignment_not_found():
    conn = FakeConn({"FROM shift_assignments": []})
    with pytest.raises(AssignmentNotFound):
        refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    assert conn.committed_writes == []


# spec: F19.ac37 — tenant, employee, station and date are derived from the canonical assignment row.
def test_assignment_facts_derived_from_canonical_row():
    start = datetime(2026, 11, 18, 3, 30, tzinfo=UTC)  # 22:30 on Nov 17 in New York
    answers = _answers([("cashiering", None)], provenance=_provenance_answer(day=date(2026, 11, 17)))
    answers["FROM shift_assignments"] = [(SHIFT, 1001, 5, STATION, start, "America/New_York")]
    conn = FakeConn(answers)
    result = refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    assert (result.shift_id, result.employee_id, result.location_id, result.station_id) == (
        SHIFT, 1001, 5, STATION)
    assert result.local_date == date(2026, 11, 17)  # venue-local date, not the UTC date
    assert result.provenance_id is not None  # per-assignment provenance recorded (F19.ac49)
    provenance = next(params for sql, params in conn.statements if "record_minor_duty_assignment_provenance" in sql)
    assert provenance == (SHIFT, 1001)  # only the canonical assignment key reaches the write
    assignment_sql = next(sql for sql, _ in conn.statements if "FROM shift_assignments" in sql)
    assert "app_current_tenant()" in assignment_sql


# spec: F19.ac37 — an assignment with no station produces nothing (the judge keeps the role path).
def test_assignment_without_station_produces_nothing():
    answers = _answers([("cashiering", None)])
    answers["FROM shift_assignments"] = [(SHIFT, 1001, 5, None, datetime(2026, 11, 18, 15, tzinfo=UTC),
                                          "America/New_York")]
    conn = FakeConn(answers)
    result = refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    assert result.status == "no_station"
    assert conn.committed_writes == []


# ---------------------------------------------------------------- canonical source → typed result

# spec: F19.ac37 — a register-only source produces only the Register (cashiering) duty.
def test_register_only_source():
    conn = FakeConn(_answers([("cashiering", None)]))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    assert result.status == "current" and result.outcome == "created"
    assert [(d.duty_code, d.equipment_key, d.verdict) for d in result.duties] == [
        ("cashiering", None, "PERMITTED")]
    assert result.complete is True
    assert len(conn.committed_writes) == 1


# spec: F19.ac39 — a mixed cashier/coffee-equipment source resolves equipment via the catalog.
def test_mixed_duty_resolves_equipment_through_catalog():
    lines = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]
    conn = FakeConn(_answers(lines, catalog=[_catalog_row()]))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    verdicts = {d.duty_code: (d.verdict, d.equipment_status) for d in result.duties}
    assert verdicts == {"cashiering": ("PERMITTED", None),
                        "operate_coffee_equipment": ("PERMITTED", "APPROVED")}


# spec: F19.ac39 — restricted and unknown equipment are reported as such (and recorded faithfully).
@pytest.mark.parametrize("catalog, verdict, status", [
    ([], "UNKNOWN", "UNKNOWN"),
    ([_catalog_row(classification="RESTRICTED")], "RESTRICTED", "APPROVED"),
])
def test_restricted_or_unknown_equipment_reported(catalog, verdict, status):
    lines = [("operate_coffee_equipment", "automatic_coffee_machine")]
    conn = FakeConn(_answers(lines, catalog=catalog))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    (duty,) = result.duties
    assert (duty.verdict, duty.equipment_status) == (verdict, status)
    assert result.status == "current"  # the restriction is persisted so it binds at judge time
    assert len(conn.committed_writes) == 1


# spec: F19.ac39 — the equipment resolution uses the assignment date, not today.
def test_equipment_resolved_on_assignment_date():
    expired = _catalog_row()
    expired = EquipmentClassification(**{**expired.__dict__, "effective_to": date(2026, 6, 1)})
    lines = [("operate_coffee_equipment", "automatic_coffee_machine")]
    before = refresh_station_evidence(FakeConn(_answers(lines, catalog=[expired])), 5, STATION,
                                      date(2026, 5, 31))
    after = refresh_station_evidence(FakeConn(_answers(lines, catalog=[expired])), 5, STATION,
                                     date(2026, 6, 1))
    assert before.duties[0].verdict == "PERMITTED"
    assert after.duties[0].verdict == "UNKNOWN" and after.duties[0].equipment_reason == "not_in_force"


# spec: F19.ac37 — no canonical source in force writes nothing (conservative fallback).
def test_no_source_in_force_writes_nothing():
    conn = FakeConn(_answers([], versions=[]))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    assert result.status == "no_source"
    assert conn.committed_writes == []


# spec: F19.ac37 — a station that is not a canonical station of the assignment's store is refused.
@pytest.mark.parametrize("station_location", [None, 18])
def test_unsupported_station_writes_nothing(station_location):
    conn = FakeConn(_answers([("cashiering", None)], station_location=station_location))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    assert result.status == "unsupported_station"
    assert conn.committed_writes == []


# spec: F19.ac37 — an incomplete source is reported incomplete (it can never broaden at judge time).
def test_incomplete_source_reported():
    conn = FakeConn(_answers([("cashiering", None)], complete=False))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    assert result.complete is False


# spec: F19.ac40 — the source digest is deterministic, order-independent and covers the header.
def test_source_digest_contract():
    lines = [("operate_coffee_equipment", "automatic_coffee_machine"), ("cashiering", None)]
    digest = source_digest(3, True, date(2026, 1, 1), None, lines)
    assert digest == source_digest(3, True, date(2026, 1, 1), None, list(reversed(lines)))
    expected = hashlib.sha256(
        b"v3|complete|2026-01-01|\ncashiering|\noperate_coffee_equipment|automatic_coffee_machine"
    ).hexdigest()
    assert digest == expected
    assert digest != source_digest(4, True, date(2026, 1, 1), None, lines)
    assert digest != source_digest(3, False, date(2026, 1, 1), None, lines)
    assert digest != source_digest(3, True, date(2026, 1, 1), date(2026, 2, 1), lines)
    assert digest != source_digest(3, True, date(2026, 1, 1), None, lines[:1])


# spec: F19.ac38 — the write call carries only identifiers and the expected version/digest.
def test_write_call_carries_no_duty_content():
    lines = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]
    conn = FakeConn(_answers(lines))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    (params,) = conn.committed_writes
    assert params == (STATION, 3, result.source_digest)


# spec: F19.ac40 — a replay reports the database's idempotent outcome.
def test_replay_reports_unchanged():
    evidence = uuid4()
    conn = FakeConn(_answers([("cashiering", None)], write=[(evidence, "unchanged")]))
    result = refresh_station_evidence(conn, 5, STATION, DAY)
    assert (result.outcome, result.evidence_id) == ("unchanged", evidence)


# ---------------------------------------------------------------- failure modes (fail closed, observable)

@pytest.mark.parametrize("error, reason", [
    (psycopg.errors.UndefinedTable("relation does not exist"), "schema_unavailable"),
    (psycopg.errors.UndefinedFunction("function does not exist"), "schema_unavailable"),
    (psycopg.errors.QueryCanceled("statement timeout"), "timeout"),
    (psycopg.errors.LockNotAvailable("lock timeout"), "timeout"),
    (psycopg.errors.SerializationFailure("canonical duty source changed"), "source_changed"),
    (psycopg.errors.InsufficientPrivilege("permission denied"), "database_error"),
    (psycopg.OperationalError("server closed the connection"), "database_error"),
])
# spec: F19.ac41 — operational failures raise a typed reason, write nothing and are observable.
def test_database_failures_are_typed_and_observable(error, reason, caplog, monkeypatch):
    recorded = []
    monkeypatch.setattr(duty_evidence, "_record", lambda outcome, why: recorded.append((outcome, why)))
    answers = _answers([("cashiering", None)])
    answers["refresh_minor_duty_evidence"] = error
    conn = FakeConn(answers)
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_station_evidence(conn, 5, STATION, DAY)
    assert caught.value.reason == reason
    assert conn.committed_writes == []
    assert recorded == [("failed", reason)]


# spec: F19.ac41 — an unprovisioned source table is schema_unavailable, not "no evidence".
def test_source_table_unavailable():
    answers = _answers([("cashiering", None)])
    answers["FROM station_duty_roster_versions"] = psycopg.errors.UndefinedTable("missing")
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_station_evidence(FakeConn(answers), 5, STATION, DAY)
    assert caught.value.reason == "schema_unavailable"


# spec: F19.ac41 — a resolver failure aborts the refresh before any write.
def test_resolver_failure_aborts_before_write():
    def broken(*_args, **_kwargs):
        raise RuntimeError("resolver exploded")

    lines = [("operate_coffee_equipment", "automatic_coffee_machine")]
    conn = FakeConn(_answers(lines, catalog=[_catalog_row()]))
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_station_evidence(conn, 5, STATION, DAY, resolver=broken)
    assert caught.value.reason == "resolver_failed"
    assert not any("refresh_minor_duty_evidence" in sql for sql, _ in conn.statements)
    assert conn.committed_writes == []


# spec: F19.ac41 — successes and failures emit a structured, PII-free log event.
def test_refresh_logs_outcome_without_duty_content(caplog):
    caplog.set_level(logging.INFO, logger="coffee.duty_evidence")
    refresh_station_evidence(FakeConn(_answers([("cashiering", None)])), 5, STATION, DAY)
    answers = _answers([("cashiering", None)])
    answers["refresh_minor_duty_evidence"] = psycopg.errors.QueryCanceled("timeout")
    with pytest.raises(DutyEvidenceUnavailable):
        refresh_station_evidence(FakeConn(answers), 5, STATION, DAY)
    events = [(r.getMessage(), getattr(r, "reason", None)) for r in caplog.records]
    assert ("minor_duty_evidence.refresh", "created") in events
    assert ("minor_duty_evidence.refresh_failed", "timeout") in events
    assert all("cashiering" not in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- lifecycle helper

def _row(station, start, shift=None, employee=1001):
    return {"shift_id": shift or uuid4(), "employee_id": employee, "station_id": station,
            "start_at": start, "location_id": 5}


# spec: F19.ac42 — the lifecycle refresh handles each station once per in-force source version.
def test_lifecycle_refresh_dedupes_station_versions():
    from zoneinfo import ZoneInfo
    conn = FakeConn(_answers([("cashiering", None)]))
    rows = [_row(STATION, datetime(2026, 11, d, 15, tzinfo=UTC)) for d in (16, 17, 18)]
    rows.append(_row(None, datetime(2026, 11, 18, 15, tzinfo=UTC)))
    gate = refresh_for_assignments(conn, 5, rows, ZoneInfo("America/New_York"))
    assert len(gate.outcomes) == 1 and gate.outcomes[0].status == "current"
    assert len(conn.committed_writes) == 1


# spec: F19.ac42 — a lifecycle refresh failure never raises into the judge (it stays conservative).
def test_lifecycle_refresh_failure_is_contained():
    from zoneinfo import ZoneInfo
    answers = _answers([("cashiering", None)])
    answers["refresh_minor_duty_evidence"] = psycopg.errors.QueryCanceled("timeout")
    conn = FakeConn(answers)
    row = _row(STATION, datetime(2026, 11, 18, 15, tzinfo=UTC))
    gate = refresh_for_assignments(conn, 5, [row], ZoneInfo("America/New_York"))
    assert len(gate.outcomes) == 1 and isinstance(gate.outcomes[0], DutyEvidenceUnavailable)
    assert conn.committed_writes == []
    # F19.ac45: the failure is not discarded; the known source's assignment is reported unevaluated.
    assert gate.unevaluated == {(str(row["shift_id"]), row["employee_id"]): "timeout"}


# spec: F19.ac42 — outside an app_rw session the lifecycle refresh is skipped, not forced.
# spec: F19.ac45 — read-only app_ro still checks currency: a known, unmaterialized source is unevaluated.
def test_lifecycle_refresh_skips_unscoped_session():
    from zoneinfo import ZoneInfo
    conn = FakeConn(_answers([("cashiering", None)]), role="app_ro")
    row = _row(STATION, datetime(2026, 11, 18, 15, tzinfo=UTC))
    gate = refresh_for_assignments(conn, 5, [row], ZoneInfo("America/New_York"))
    assert gate.outcomes == ()
    assert conn.committed_writes == []
    assert gate.unevaluated == {(str(row["shift_id"]), row["employee_id"]): "evidence_not_current"}
    other = FakeConn(_answers([("cashiering", None)]), role="minor_duty_ops")
    assert refresh_for_assignments(other, 5, [row], ZoneInfo("America/New_York")).unevaluated == {}


# spec: F19.ac42 — the real draft/publish/claim check runs the lifecycle refresh before judging.
def test_check_runs_lifecycle_refresh_before_judging(monkeypatch):
    from api import schedule_publish
    calls = []
    monkeypatch.setattr(schedule_publish.duty_evidence, "refresh_for_assignments",
                        lambda conn, location, rows, zone: calls.append(("refresh", location))
                        or duty_evidence.DutyEvidenceGate(unevaluated={("s", 1): "timeout"}))
    monkeypatch.setattr(schedule_publish.site_supervision, "issues_for_week", lambda *a, **k: [])
    monkeypatch.setattr(schedule_publish, "check_assignments",
                        lambda *a, **k: calls.append(("judge", k["duty_unevaluated"])) or [])

    class _Conn:
        def execute(self, sql, params=None):
            return _Result([("America/New_York",)] if "timezone" in sql else [])

    target = {"location_id": 5, "week_start": date(2026, 11, 16), "schedule_id": uuid4()}
    schedule_publish._check(_Conn(), TENANT, target, [], datetime(2026, 11, 10, tzinfo=UTC))
    assert calls == [("refresh", 5), ("judge", {("s", 1): "timeout"})]  # failures reach the judge



# ---------------------------------------------------------------- revalidation regressions (Codex CS-021i)

# spec: F19.ac48 — the identifier parser is the canonical schedule-edit parser: aliases are refused.
@pytest.mark.parametrize("value", [
    f"{SHIFT}:0001", f"{SHIFT}:01", "ABCDEF12-3456-7890-ABCD-EF1234567890:1001",
    "abcdef12-3456-7890-ABCD-ef1234567890:1001", f"{SHIFT}:-0", f"{SHIFT}:+1",
    f"{SHIFT}:" + "9" * 5000, f"{SHIFT}:2147483648", f"{SHIFT}:-2147483649", f"{SHIFT.hex}:1",
    f"{{{SHIFT}}}:1", f"urn:uuid:{SHIFT}:1", f"{SHIFT}:1\n", f"{SHIFT}:１",
])
def test_identifier_aliases_and_huge_input_are_typed_rejections(value):
    with pytest.raises(ForgedClaimRejected):
        parse_assignment_request({"assignment_id": value})


# spec: F19.ac48 — canonical signed int32 employee ids, including negatives, match the edit parser.
@pytest.mark.parametrize("employee", [0, 1, -1, 2**31 - 1, -(2**31)])
def test_identifier_accepts_canonical_signed_int32(employee):
    from api.schedule_edit_request import parse_assignment_id
    value = f"{SHIFT}:{employee}"
    assert parse_assignment_request({"assignment_id": value}) == parse_assignment_id(value) == (SHIFT, employee)


# spec: F19.ac48 — an assignment-lookup timeout is typed, observable and rolled back to a savepoint.
@pytest.mark.parametrize("error, reason", [
    (psycopg.errors.QueryCanceled("statement timeout"), "timeout"),
    (psycopg.errors.UndefinedTable("no shifts"), "schema_unavailable"),
    (psycopg.errors.AdminShutdown("terminating"), "database_error"),
])
def test_assignment_lookup_failure_is_typed(error, reason, caplog):
    caplog.set_level(logging.INFO, logger="coffee.duty_evidence")
    conn = FakeConn({"FROM shift_assignments": error})
    savepoints = []
    original = conn.transaction

    @contextmanager
    def tracked():
        savepoints.append("open")
        with original():
            yield conn

    conn.transaction = tracked
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    assert caught.value.reason == reason
    assert savepoints, "the assignment lookup must run inside a savepoint"
    assert any(getattr(r, "reason", None) == reason for r in caplog.records)



# spec: F19.ac49 — a confirmed claim records provenance for the new assignment, and refuses stale evidence.
@pytest.mark.parametrize("reason, refused", [(None, False), ("source_changed", True), ("unscoped_session", False)])
def test_claim_confirm_records_assignment_provenance(monkeypatch, reason, refused):
    from api import open_shift_claims
    from api.schedule_publish import PublicationError
    calls = []

    def record(conn, shift_id, employee_id):
        calls.append(("provenance", shift_id, employee_id))
        if reason:
            raise DutyEvidenceUnavailable(reason)
        return uuid4(), "created"

    monkeypatch.setattr(open_shift_claims.duty_evidence, "record_assignment_provenance", record)
    monkeypatch.setattr(open_shift_claims, "execute_statement",
                        lambda conn, sql, params=None: calls.append(("sql", sql.split()[0])) or _Result([]))
    monkeypatch.setattr(open_shift_claims, "write_publication", lambda *a, **k: calls.append(("publish",)))
    monkeypatch.setattr(open_shift_claims, "_query", lambda *a, **k: [{"id": "claim"}])
    monkeypatch.setattr(open_shift_claims, "_snapshot", lambda rows: rows)
    row = {"shift_id": SHIFT, "employee_id": 1001, "start_at": datetime(2026, 11, 18, 15, tzinfo=UTC)}
    target = {"version": 1, "schedule_id": uuid4()}
    if refused:
        with pytest.raises(PublicationError) as caught:
            open_shift_claims._confirm(object(), target, "actor", "claim", [], row, None)
        assert caught.value.status == 409
    else:
        open_shift_claims._confirm(object(), target, "actor", "claim", [], row, None)
    assert calls[0] == ("sql", "INSERT") and calls[1] == ("provenance", SHIFT, 1001)
    assert (("publish",) in calls) is not refused



# ---------------------------------------------------------------- second revalidation regressions (Codex 97d0)

def _engine_case(duties, *, complete=True, known=True, unevaluated=None, role="Register"):
    """Judge the canonical rule for one Register-titled minor at ST-1 with the trusted gate's signals."""
    from dataclasses import replace as _replace

    sys.path.insert(0, str(ROOT / "test"))
    from test_cs021c_minor_duty import _evidence, _minor_result, _proposal, _rule, _snapshot

    from compliance.engine import evaluate
    proposal = _proposal(role=role, shift_id=str(SHIFT), assignment_stations=("ST-1",))
    snapshot = _snapshot([_rule()], station_duties=[_evidence(duties, complete=complete)] if duties is not None else [],
                         station_location={"ST-1": 5})
    key = (str(SHIFT), 1001)
    snapshot = _replace(snapshot, known_duty_source=frozenset({key}) if known else frozenset(),
                        unevaluated_duty={key: unevaluated} if unevaluated else {})
    return _minor_result(evaluate(proposal, snapshot=snapshot))


# spec: F19.ac45 — a KNOWN current source that is incomplete or empty never falls back to the Register title.
@pytest.mark.parametrize("duties, complete", [
    (["cashiering"], False), ([], True), ([], False),
], ids=["incomplete", "complete_empty", "incomplete_empty"])
def test_known_partial_source_never_uses_role_title(duties, complete):
    from test_cs021c_minor_duty import _duty
    result = _engine_case([_duty(d) for d in duties], complete=complete)
    assert result.result == "FAIL"
    assert "never falls back to the role title" in result.reason
    absent = _engine_case([_duty(d) for d in duties], complete=complete, known=False)
    assert absent.result == "PASS"  # the same evidence with NO known source keeps the Register fallback


# spec: F19.ac45 — a known complete, non-empty, permitted source still PASSes; a recorded restriction is cited.
def test_known_complete_source_passes_and_restriction_is_cited():
    from test_cs021c_minor_duty import _duty
    assert _engine_case([_duty("cashiering")]).result == "PASS"
    restricted = _engine_case([_duty("baking_cooking")], complete=False)
    assert restricted.result == "FAIL" and "570.33" in restricted.reason


# spec: F19.ac45 — the gate reports a current known source as ``known`` and drifted/unmaterialized as unevaluated.
def test_gate_reports_known_current_and_drifted_sources():
    from zoneinfo import ZoneInfo
    row = _row(STATION, datetime(2026, 11, 18, 15, tzinfo=UTC))
    key = (str(row["shift_id"]), row["employee_id"])
    current = refresh_for_assignments(FakeConn(_answers([], current=True), role="app_ro"), 5, [row],
                                      ZoneInfo("America/New_York"))
    assert current.known == frozenset({key}) and current.unevaluated == {}
    drifted = refresh_for_assignments(FakeConn(_answers([], current=False), role="app_ro"), 5, [row],
                                      ZoneInfo("America/New_York"))
    assert drifted.known == frozenset() and drifted.unevaluated == {key: "evidence_not_current"}


# spec: F19.ac45 — the read-only currency check compares persisted FACTS and header to the source.
def test_currency_check_compares_facts_not_only_header():
    sql = duty_evidence._CURRENT_EVIDENCE
    assert "minor_duty_fact" in sql and "EXCEPT ALL" in sql and "station_duty_roster_lines" in sql
    assert "e.complete = r.complete" in sql and "e.valid_to IS NOT DISTINCT FROM r.valid_to" in sql


# spec: F19.ac46 — the evidence lock is taken BEFORE the assignment is read, and the assignment is re-read.
def test_assignment_refresh_locks_before_reading_assignment():
    answers = _answers([("cashiering", None)])
    answers["FROM shift_assignments"] = [(SHIFT, 1001, 5, STATION, datetime(2026, 11, 18, 15, tzinfo=UTC),
                                          "America/New_York")]
    conn = FakeConn(answers)
    refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    order = [i for i, (sql, _) in enumerate(conn.statements)
             if "lock_schedule_evidence" in sql or "FROM shift_assignments" in sql]
    kinds = ["lock" if "lock_schedule_evidence" in conn.statements[i][0] else "read" for i in order]
    assert kinds[0] == "lock" and kinds.count("read") == 2


# spec: F19.ac46 — provenance naming another station/date/evidence than the refresh, or a changed re-read, is refused.
@pytest.mark.parametrize("provenance, reread", [
    (_provenance_answer(station="5:BARISTA-1"), None),
    (_provenance_answer(day=date(2026, 11, 19)), None),
    (_provenance_answer(evidence=uuid4()), None),
    ([(None, "no_source", None, STATION, DAY)], None),
    (None, "5:BARISTA-1"),
])
def test_assignment_refresh_refuses_mismatched_provenance(provenance, reread):
    start = datetime(2026, 11, 18, 15, tzinfo=UTC)
    reads = iter([[(SHIFT, 1001, 5, STATION, start, "America/New_York")],
                  [(SHIFT, 1001, 5, reread or STATION, start, "America/New_York")]])
    answers = _answers([("cashiering", None)], provenance=provenance)
    answers["FROM shift_assignments"] = lambda sql, params: next(reads)
    conn = FakeConn(answers)
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        refresh_assignment_evidence(conn, {"assignment_id": f"{SHIFT}:1001"})
    assert caught.value.reason == "source_changed"
    assert conn.committed_writes == []


# spec: F19.ac46 — the lifecycle gate refuses provenance for another station/date; an unpersisted draft defers.
@pytest.mark.parametrize("provenance, expected", [
    (_provenance_answer(day=date(2026, 11, 19)), "source_changed"),
    (_provenance_answer(station="5:BARISTA-1"), "source_changed"),
    ([(None, "assignment_absent", None, None, None)], None),
    (_provenance_answer(), None),
])
def test_gate_requires_provenance_for_the_judged_station_and_date(provenance, expected):
    from zoneinfo import ZoneInfo
    row = _row(STATION, datetime(2026, 11, 18, 15, tzinfo=UTC))
    gate = refresh_for_assignments(FakeConn(_answers([], current=True, provenance=provenance)), 5, [row],
                                   ZoneInfo("America/New_York"))
    key = (str(row["shift_id"]), row["employee_id"])
    assert gate.unevaluated == ({key: expected} if expected else {})


# spec: F19.ac50 — on a 0057 schema (no provenance function AND no roster) recording is skipped, not refused.
def test_provenance_skipped_only_when_producer_schema_wholly_absent():
    missing = psycopg.errors.UndefinedFunction("record_minor_duty_assignment_provenance does not exist")
    conn = FakeConn({"record_minor_duty_assignment_provenance": missing, "to_regprocedure": [(True,)]})
    assert duty_evidence.record_assignment_provenance(conn, SHIFT, 1001) == (None, "schema_absent")
    partial = FakeConn({"record_minor_duty_assignment_provenance": missing, "to_regprocedure": [(False,)]})
    with pytest.raises(DutyEvidenceUnavailable) as caught:
        duty_evidence.record_assignment_provenance(partial, SHIFT, 1001)
    assert caught.value.reason == "schema_unavailable"
    probe_fails = FakeConn({"record_minor_duty_assignment_provenance": missing,
                            "to_regprocedure": psycopg.errors.AdminShutdown("gone")})
    with pytest.raises(DutyEvidenceUnavailable):
        duty_evidence.record_assignment_provenance(probe_fails, SHIFT, 1001)


# spec: F19.ac50 — claim confirmation proceeds on 0057 but stays fail closed on a partial/failed provenance write.
@pytest.mark.parametrize("schema, refused", [("absent", False), ("partial", True)])
def test_claim_confirm_on_0057_schema(monkeypatch, schema, refused):
    from api import open_shift_claims
    from api.schedule_publish import PublicationError
    missing = psycopg.errors.UndefinedFunction("missing")
    conn = FakeConn({"record_minor_duty_assignment_provenance": missing,
                     "to_regprocedure": [(schema == "absent",)]})
    calls = []
    monkeypatch.setattr(open_shift_claims, "write_publication", lambda *a, **k: calls.append("publish"))
    monkeypatch.setattr(open_shift_claims, "_query", lambda *a, **k: [{"id": "claim"}])
    monkeypatch.setattr(open_shift_claims, "_snapshot", lambda rows: rows)
    row = {"shift_id": SHIFT, "employee_id": 1001, "start_at": datetime(2026, 11, 18, 15, tzinfo=UTC)}
    target = {"version": 1, "schedule_id": uuid4()}
    if refused:
        with pytest.raises(PublicationError) as caught:
            open_shift_claims._confirm(conn, target, "actor", "claim", [], row, None)
        assert caught.value.status == 409 and calls == []
    else:
        assert open_shift_claims._confirm(conn, target, "actor", "claim", [], row, None) == {"id": "claim"}
        assert calls == ["publish"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
