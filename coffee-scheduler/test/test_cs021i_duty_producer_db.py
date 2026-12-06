"""CS-021i — trusted duty/equipment evidence producer on real PostgreSQL.

Exercises migration 0058 (canonical ``station_duty_roster_*`` source, producer lineage on the 0050
``minor_duty_evidence`` table, the trusted ``refresh_minor_duty_evidence`` write function and the
stale-evidence invalidation trigger) through ``api/duty_evidence.py`` running as the real ``app_rw``
role. Every fixture is a synthetic, committed tenant that is removed afterwards; the equipment
catalog rows are TEST fixtures, not approvals. ``FED-MINOR-1415-OCCUPATION`` stays VERIFY.

Gated on a disposable DATABASE_URL migrated to head and seeded like CI:
    DATABASE_URL=... python3 -m pytest test/test_cs021i_duty_producer_db.py -q
"""

import logging
import os
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.duty_evidence import (  # noqa: E402
    AssignmentNotFound,
    DutyEvidenceUnavailable,
    ForgedClaimRejected,
    judge_assignment,
    refresh_assignment_evidence,
    source_digest,
)
from compliance.engine import Proposal, evaluate, load_scoped_snapshot  # noqa: E402
from data_access.session import tenant_session  # noqa: E402

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")

RULE = "FED-MINOR-1415-OCCUPATION"
REGISTER, BARISTA, ELSEWHERE = "17:REG-1", "17:BAR-1", "18:BAR-1"
MINOR_REGISTER, MINOR_BARISTA = 9101, 9102
SOURCE_URL = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
              "subpart-C/section-570.34")
TABLES = ("minor_duty_assignment_equipment", "minor_duty_assignment_provenance", "minor_duty_fact", "minor_duty_evidence", "station_duty_roster_lines",
          "station_duty_roster_versions", "minor_equipment_classifications", "shift_assignments",
          "shifts", "schedules", "labor_rules", "employees", "employer_config", "stations", "stores")


@contextmanager
def _tenant():
    """A committed non-NYC tenant with Register and Barista stations, two 15-year-olds and a draft.

    Shifts: the Register minor on the Register station and the Barista minor on the Barista station,
    both on the same draft day two weeks out. The canonical rule allow-lists only Register.
    """
    tenant = uuid4()
    start = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=14)
    end = start + timedelta(hours=3)
    week = start.date() - timedelta(days=start.weekday())
    dob = start.date() - timedelta(days=15 * 365 + 40)
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO tenants (id, slug, name, status, timezone, jurisdiction) "
                     "VALUES (%s,%s,'Synthetic','active','America/New_York','NY-STATE')", (tenant, tenant.hex))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,17),(%s,18)", (tenant, tenant))
        conn.execute("""INSERT INTO stations (tenant_id, location_id, station_id, station_type, staffed_by_role)
                        VALUES (%s,17,%s,'register','Register'), (%s,17,%s,'espresso','Barista'),
                               (%s,18,%s,'espresso','Barista')""",
                     (tenant, REGISTER, tenant, BARISTA, tenant, ELSEWHERE))
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
        for emp, role in ((MINOR_REGISTER, "Register"), (MINOR_BARISTA, "Barista")):
            conn.execute("""INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                                dob, hourly_rate, is_enrolled, food_protection_cert)
                            VALUES (%s,%s,%s,3,17,%s,16,false,false)""", (tenant, emp, role, dob))
        conn.execute("""INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement,
                            applies_age_min, applies_age_max, metric, unit, value_text,
                            effective_from, verification_status)
                        VALUES (%s,%s,'US-FED','HARD',14,15,'role_eligibility','ROLE','Register',
                            '2020-01-01','VERIFY')""", (tenant, RULE))
        schedule = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                   VALUES (%s,17,%s,'draft',1) RETURNING schedule_id""",
                                (tenant, week)).fetchone()[0]
        shifts = {}
        for emp, role, station in ((MINOR_REGISTER, "Register", REGISTER), (MINOR_BARISTA, "Barista", BARISTA)):
            shift = conn.execute("""INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, role,
                                        start_at, end_at)
                                    VALUES (%s,%s,17,%s,%s,%s,%s) RETURNING shift_id""",
                                 (tenant, schedule, station, role, start, end)).fetchone()[0]
            conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
                         (tenant, shift, emp))
            shifts[emp] = shift
    local_day = start.astimezone(__import__("zoneinfo").ZoneInfo("America/New_York")).date()
    try:
        yield {"tenant": tenant, "schedule": schedule, "shifts": shifts, "start": start, "end": end,
               "week": week, "day": local_day}
    finally:
        with psycopg.connect(DSN) as conn:
            for table in TABLES:
                if conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0] is not None:
                    conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM tenants WHERE id = %s", (tenant,))


def _assignment(market, employee):
    return {"assignment_id": f"{market['shifts'][employee]}:{employee}"}


def _as_role(tenant, role, statements):
    """Run ``(sql, params)`` statements as ``role`` in the tenant context and commit."""
    with psycopg.connect(DSN) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
        conn.execute(f"SET LOCAL ROLE {role}")
        for sql, params in statements:
            conn.execute(sql, params)


def _roster(tenant, station, version, lines, *, complete=True, valid_from=date(2020, 1, 1), valid_to=None,
            location=17):
    statements = [(
        """INSERT INTO station_duty_roster_versions
               (tenant_id, location_id, station_id, source_version, complete, valid_from, valid_to,
                source_reference)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'ROSTER-TEST-FIXTURE')""",
        (tenant, location, station, version, complete, valid_from, valid_to),
    )]
    statements += [(
        """INSERT INTO station_duty_roster_lines (tenant_id, station_id, source_version, duty_code, equipment_key)
           VALUES (%s,%s,%s,%s,%s)""", (tenant, station, version, duty, equipment),
    ) for duty, equipment in lines]
    _as_role(tenant, "station_duty_roster_ops", statements)


def _catalog(tenant, key="automatic_coffee_machine", classification="PERMITTED"):
    cite = "29 CFR 570.34(i)" if classification == "PERMITTED" else "29 CFR 570.33(e)"
    _as_role(tenant, "equipment_catalog_ops", [(
        """INSERT INTO minor_equipment_classifications
               (tenant_id, equipment_key, operation_code, classification, cfr_citation, source_url,
                approval_reference, approved_on, effective_from)
           VALUES (%s,%s,'operate_coffee_equipment',%s,%s,%s,'TEST-FIXTURE-NOT-APPROVED',%s,%s)""",
        (tenant, key, classification, cite, SOURCE_URL, date(2020, 1, 1), date(2020, 1, 1)),
    )])


def _rows(tenant, station, *, current_only=True):
    """Producer evidence rows (superuser view) with their duty facts."""
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            f"""SELECT evidence_id, source_version, source_digest, complete, valid_from, valid_to, archived
                FROM minor_duty_evidence WHERE tenant_id = %s AND station_id = %s
                  AND source_version IS NOT NULL {"AND NOT archived" if current_only else ""}
                ORDER BY source_version, archived""", (tenant, station)).fetchall()
        facts = {
            row[0]: sorted(conn.execute(
                "SELECT duty_code, device_class FROM minor_duty_fact WHERE tenant_id = %s AND evidence_id = %s",
                (tenant, row[0])).fetchall())
            for row in rows
        }
    return rows, facts


def _app(market):
    return tenant_session(DSN, role="app_rw", tenant_id=str(market["tenant"]))


def _judge(market, employee, **kwargs):
    with _app(market) as conn:
        return judge_assignment(conn, _assignment(market, employee), **kwargs)


def _judge_without_refresh(market, employee, role, station):
    """Evaluate the persisted evidence as-is (no producer run) through the real snapshot loader."""
    with _app(market) as conn:
        proposal = Proposal(
            tenant_id=str(market["tenant"]), location_id=17, employee_id=employee, role=role,
            start_at=market["start"], end_at=market["end"], breaks=[], week_start=market["week"],
            week_shifts=[], week_complete=True, assignment_stations=(station,),
        )
        evaluation = evaluate(proposal, snapshot=load_scoped_snapshot(conn, proposal))
    return next(r for r in evaluation.results if r.rule_id == RULE)


# ---------------------------------------------------------------- canonical source → evidence → judge

# spec: F19.ac37 — a canonical register-only source produces only Register evidence and stays eligible.
def test_db_register_only_source_end_to_end():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        judged = _judge(market, MINOR_REGISTER)
        assert judged.refresh.status == "current" and judged.refresh.outcome == "created"
        assert judged.refresh.employee_id == MINOR_REGISTER
        assert judged.rule_result.result == "PASS"
        assert judged.rule_result.verification_status == "VERIFY"
        rows, facts = _rows(market["tenant"], REGISTER)
        assert len(rows) == 1 and rows[0][1] == 1 and rows[0][3] is True
        assert facts[rows[0][0]] == [("cashiering", None)]


# spec: F19.ac39 — a mixed cashier/coffee source with an approved test device broadens a Barista minor.
def test_db_mixed_duty_with_permitted_equipment_end_to_end():
    with _tenant() as market:
        _catalog(market["tenant"])
        _roster(market["tenant"], BARISTA, 1,
                [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")])
        judged = _judge(market, MINOR_BARISTA)
        assert {d.duty_code: d.verdict for d in judged.refresh.duties} == {
            "cashiering": "PERMITTED", "operate_coffee_equipment": "PERMITTED"}
        assert judged.rule_result.result == "PASS"
        _, facts = _rows(market["tenant"], BARISTA)
        assert list(facts.values()) == [[("cashiering", None),
                                         ("operate_coffee_equipment", "automatic_coffee_machine")]]


# spec: F19.ac39 — the same mixed source with no approved catalog record is UNKNOWN and denies.
def test_db_mixed_duty_unknown_equipment_denies():
    with _tenant() as market:
        _roster(market["tenant"], BARISTA, 1,
                [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")])
        judged = _judge(market, MINOR_BARISTA)
        assert judged.refresh.duties[1].verdict == "UNKNOWN"
        assert judged.rule_result.result == "FAIL"
        assert RULE in {r.rule_id for r in judged.evaluation.binding}


# spec: F19.ac39 — restricted or unknown equipment at a Register station denies even a Register minor.
@pytest.mark.parametrize("restricted", [True, False])
def test_db_restricted_or_unknown_equipment_never_widens(restricted):
    with _tenant() as market:
        if restricted:
            _catalog(market["tenant"], key="power_grinder_x", classification="RESTRICTED")
        _roster(market["tenant"], REGISTER, 1,
                [("cashiering", None), ("operate_coffee_equipment", "power_grinder_x")])
        judged = _judge(market, MINOR_REGISTER)
        assert judged.rule_result.result == "FAIL"
        if restricted:
            assert "570.33" in judged.rule_result.reason


# spec: F19.ac37 — with no canonical source the Register-only fallback is unchanged.
def test_db_missing_source_keeps_register_only_fallback():
    with _tenant() as market:
        register = _judge(market, MINOR_REGISTER)
        barista = _judge(market, MINOR_BARISTA)
        assert register.refresh.status == barista.refresh.status == "no_source"
        assert register.rule_result.result == "PASS"
        assert barista.rule_result.result == "FAIL"
        assert _rows(market["tenant"], BARISTA)[0] == []


# spec: F19.ac37 — an incomplete canonical source never broadens a blocked role.
def test_db_incomplete_source_does_not_broaden():
    with _tenant() as market:
        _catalog(market["tenant"])
        _roster(market["tenant"], BARISTA, 1, [("cashiering", None)], complete=False)
        judged = _judge(market, MINOR_BARISTA)
        assert judged.refresh.complete is False
        assert judged.rule_result.result == "FAIL"


# ---------------------------------------------------------------- staleness, versions, idempotency

# spec: F19.ac41 — a canonical source change invalidates current evidence in the same transaction.
def test_db_source_change_invalidates_stale_evidence():
    with _tenant() as market:
        _roster(market["tenant"], BARISTA, 1, [("cashiering", None)])
        assert _judge(market, MINOR_BARISTA).rule_result.result == "PASS"
        _as_role(market["tenant"], "station_duty_roster_ops", [(
            """INSERT INTO station_duty_roster_lines (tenant_id, station_id, source_version, duty_code)
               VALUES (%s,%s,1,'power_food_grinder')""", (market["tenant"], BARISTA))])
        assert _rows(market["tenant"], BARISTA)[0] == []  # stale row archived by the source change
        assert _judge_without_refresh(market, MINOR_BARISTA, "Barista", BARISTA).result == "FAIL"
        judged = _judge(market, MINOR_BARISTA)
        assert judged.rule_result.result == "FAIL" and "570.33" in judged.rule_result.reason
        rows, _ = _rows(market["tenant"], BARISTA, current_only=False)
        assert [(r[1], r[6]) for r in rows] == [(1, False), (1, True)]  # history kept, one current


# spec: F19.ac40 — a new source version replaces the old one predictably; history is retained.
def test_db_source_version_change():
    with _tenant() as market:
        _roster(market["tenant"], BARISTA, 1, [("cashiering", None)])
        assert _judge(market, MINOR_BARISTA).rule_result.result == "PASS"
        _as_role(market["tenant"], "station_duty_roster_ops", [(
            "UPDATE station_duty_roster_versions SET valid_to = %s WHERE tenant_id = %s AND station_id = %s",
            (market["day"], market["tenant"], BARISTA))])
        _roster(market["tenant"], BARISTA, 2, [("cashiering", None), ("baking_cooking", None)],
                valid_from=market["day"])
        judged = _judge(market, MINOR_BARISTA)
        assert judged.refresh.source_version == 2
        assert judged.rule_result.result == "FAIL"
        current, _ = _rows(market["tenant"], BARISTA)
        assert [(r[1], r[4]) for r in current] == [(2, market["day"])]


# spec: F19.ac40 — retry/replay is a no-op: one current row, the same evidence id.
def test_db_replay_is_idempotent():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        first = _judge(market, MINOR_REGISTER).refresh
        second = _judge(market, MINOR_REGISTER).refresh
        assert (first.outcome, second.outcome) == ("created", "unchanged")
        assert first.evidence_id == second.evidence_id
        assert len(_rows(market["tenant"], REGISTER, current_only=False)[0]) == 1


# spec: F19.ac40 — concurrent refreshes leave exactly one current row and no contradictory rows.
def test_db_concurrent_refreshes_converge():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        barrier, outcomes, errors = threading.Barrier(4), [], []

        def worker():
            try:
                with _app(market) as conn:
                    barrier.wait(timeout=10)
                    outcomes.append(refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER)).outcome)
            except Exception as exc:  # collected and asserted below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert errors == []
        assert sorted(outcomes) == ["created", "unchanged", "unchanged", "unchanged"]
        assert len(_rows(market["tenant"], REGISTER, current_only=False)[0]) == 1


# spec: F19.ac40 — the database itself refuses two overlapping current producer rows for one station.
def test_db_exclusion_refuses_contradictory_current_rows():
    with _tenant() as market, psycopg.connect(DSN) as conn:
        digest = "a" * 64
        insert = """INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, valid_from,
                        provenance, source_version, source_digest) VALUES (%s,17,%s,true,%s,'x',%s,%s)"""
        conn.execute(insert, (market["tenant"], REGISTER, date(2020, 1, 1), 1, digest))
        with pytest.raises(psycopg.errors.ExclusionViolation):
            conn.execute(insert, (market["tenant"], REGISTER, date(2021, 1, 1), 2, digest))
        conn.rollback()


# ---------------------------------------------------------------- forged claims, privileges, RLS

# spec: F19.ac38 — forged request fields are rejected and cannot alter persisted evidence.
def test_db_forged_request_rejected_without_write():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        forged = {**_assignment(market, MINOR_REGISTER), "duties": [["cashiering", None]],
                  "tenant_id": str(uuid4()), "classification": "PERMITTED"}
        with _app(market) as conn, pytest.raises(ForgedClaimRejected):
            refresh_assignment_evidence(conn, forged)
        assert _rows(market["tenant"], REGISTER)[0] == []


# spec: F19.ac38 — the write function re-derives content and refuses a digest that is not the source's.
def test_db_write_function_refuses_mismatched_digest():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        forged = source_digest(1, True, date(2020, 1, 1), None, [("cashiering", None), ("bagging_carryout", None)])
        with _app(market) as conn, pytest.raises(psycopg.errors.SerializationFailure):
            conn.execute("SELECT * FROM public.refresh_minor_duty_evidence(%s, %s, %s)", (REGISTER, 1, forged))
        assert _rows(market["tenant"], REGISTER)[0] == []


# spec: F19.ac43 — only the trusted paths write: app roles cannot write evidence, lineage or roster.
@pytest.mark.parametrize("role, sql", [
    ("app_rw", "INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, valid_from, "
               "provenance) VALUES (app_current_tenant(), 17, '17:REG-1', true, '2020-01-01', 'x')"),
    ("app_rw", "INSERT INTO station_duty_roster_versions (tenant_id, location_id, station_id, source_version, "
               "complete, valid_from, source_reference) VALUES (app_current_tenant(), 17, '17:REG-1', 1, true, "
               "'2020-01-01', 'x')"),
    ("app_ro", "SELECT * FROM public.refresh_minor_duty_evidence('17:REG-1', 1, repeat('a', 64))"),
    ("minor_duty_ops", "INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, "
                       "valid_from, provenance, source_version, source_digest) VALUES (app_current_tenant(), "
                       "17, '17:REG-1', true, '2020-01-01', 'x', 1, repeat('a', 64))"),
    ("minor_duty_ops", "INSERT INTO station_duty_roster_versions (tenant_id, location_id, station_id, "
                       "source_version, complete, valid_from, source_reference) VALUES (app_current_tenant(), "
                       "17, '17:REG-1', 1, true, '2020-01-01', 'x')"),
    ("station_duty_roster_ops", "INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, "
                                "valid_from, provenance) VALUES (app_current_tenant(), 17, '17:REG-1', true, "
                                "'2020-01-01', 'x')"),
])
def test_db_untrusted_roles_cannot_write(role, sql):
    with _tenant() as market:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _as_role(market["tenant"], role, [(sql, None)])


# spec: F19.ac43 — the 0050 provisioning role keeps its non-lineage evidence writes (regression).
def test_db_minor_duty_ops_still_provisions_plain_evidence():
    with _tenant() as market:
        _as_role(market["tenant"], "minor_duty_ops", [(
            """INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, valid_from, provenance)
               VALUES (%s,17,%s,true,'2020-01-01','cs021c-synthetic')""", (market["tenant"], REGISTER))])


# spec: F19.ac43 — cross-tenant: the actual app_rw role cannot read, write or influence another tenant.
def test_db_cross_tenant_isolation_with_app_role():
    with _tenant() as market, _tenant() as other:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        _judge(market, MINOR_REGISTER)
        with _app(other) as conn:
            for table in ("station_duty_roster_versions", "station_duty_roster_lines", "minor_duty_evidence"):
                assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id = %s",
                                    (market["tenant"],)).fetchone()[0] == 0
            with pytest.raises(AssignmentNotFound):
                refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
        digest = source_digest(1, True, date(2020, 1, 1), None, [("cashiering", None)])
        with _app(other) as conn, pytest.raises(psycopg.errors.NoDataFound):
            conn.execute("SELECT * FROM public.refresh_minor_duty_evidence(%s, %s, %s)", (REGISTER, 1, digest))
        assert len(_rows(market["tenant"], REGISTER, current_only=False)[0]) == 1
        assert _rows(other["tenant"], REGISTER, current_only=False)[0] == []


# spec: F19.ac37 — a canonical source cannot be recorded for a station at a different store.
def test_db_roster_bound_to_canonical_store():
    with _tenant() as market:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            _roster(market["tenant"], ELSEWHERE, 1, [("cashiering", None)], location=17)


# ---------------------------------------------------------------- failures preserve trusted state

# spec: F19.ac41 — a resolver failure keeps the previous trusted evidence and raises a typed error.
def test_db_resolver_failure_preserves_previous_state():
    with _tenant() as market:
        _roster(market["tenant"], BARISTA, 1, [("operate_coffee_equipment", "automatic_coffee_machine")])
        before = _judge(market, MINOR_BARISTA).refresh.evidence_id

        def broken(*_args, **_kwargs):
            raise RuntimeError("resolver down")

        with _app(market) as conn:
            with pytest.raises(DutyEvidenceUnavailable) as caught:
                refresh_assignment_evidence(conn, _assignment(market, MINOR_BARISTA), resolver=broken)
            assert caught.value.reason == "resolver_failed"
            assert conn.execute("SELECT 1").fetchone() == (1,)  # caller transaction still usable
        current, _ = _rows(market["tenant"], BARISTA)
        assert [r[0] for r in current] == [before]
        assert _judge_without_refresh(market, MINOR_BARISTA, "Barista", BARISTA).result == "FAIL"


# spec: F19.ac41 — a lock timeout is typed, observable, and leaves the previous trusted row current.
def test_db_timeout_preserves_previous_state(caplog):
    caplog.set_level(logging.INFO, logger="coffee.duty_evidence")
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        previous = _judge(market, MINOR_REGISTER).refresh.evidence_id
        _as_role(market["tenant"], "station_duty_roster_ops", [(
            "UPDATE station_duty_roster_versions SET valid_to = %s WHERE tenant_id = %s AND station_id = %s",
            (market["day"] + timedelta(days=30), market["tenant"], REGISTER))])
        # The source change archived the old row; restore a current row to prove a timeout keeps it.
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE minor_duty_evidence SET archived = false WHERE evidence_id = %s", (previous,))
        with psycopg.connect(DSN) as holder:
            holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('schedule-evidence:' || %s, 0))",
                           (str(market["tenant"]),))
            with _app(market) as conn:
                conn.execute("SET LOCAL lock_timeout = '200ms'")
                with pytest.raises(DutyEvidenceUnavailable) as caught:
                    refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
                assert caught.value.reason == "timeout"
            holder.rollback()
        current, _ = _rows(market["tenant"], REGISTER)
        assert [r[0] for r in current] == [previous]
        assert any(r.getMessage() == "minor_duty_evidence.refresh_failed" and getattr(r, "reason", None) == "timeout"
                   for r in caplog.records)


# spec: F19.ac41 — an unprovisioned write function is schema_unavailable and the caller keeps going.
# spec: F19.ac45 — the roster is a KNOWN source here, so the failure FAILs the rule (no Register fallback).
def test_db_schema_unavailable_is_safe():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with psycopg.connect(DSN) as conn:
            conn.execute("DROP FUNCTION public.refresh_minor_duty_evidence(text, integer, text)")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
            conn.execute("SET LOCAL ROLE app_rw")
            judged = judge_assignment(conn, _assignment(market, MINOR_REGISTER))
            assert judged.refresh is None and judged.error.reason == "schema_unavailable"
            assert judged.rule_result.result == "FAIL"  # known source left unevaluated: never the title
            assert "schema_unavailable" in judged.rule_result.reason
            conn.rollback()  # restores the function


# ---------------------------------------------------------------- lifecycle wiring (real publication path)

# spec: F19.ac42 — publication preflight refreshes evidence and judges on it; a source change re-judges.
def test_db_preflight_refreshes_and_judges_current_evidence():
    from api.schedule_publish import preflight
    with _tenant() as market:
        _catalog(market["tenant"])
        _roster(market["tenant"], BARISTA, 1,
                [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")])
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with _app(market) as conn:
            result = preflight(conn, str(market["tenant"]), market["schedule"])
        assert RULE not in {i.get("rule_id") for i in result["issues"]}
        assert len(_rows(market["tenant"], BARISTA)[0]) == 1  # produced by the lifecycle refresh

        _as_role(market["tenant"], "station_duty_roster_ops", [(
            """INSERT INTO station_duty_roster_lines (tenant_id, station_id, source_version, duty_code)
               VALUES (%s,%s,1,'commercial_mixer')""", (market["tenant"], BARISTA))])
        with _app(market) as conn:
            result = preflight(conn, str(market["tenant"]), market["schedule"])
        assert result["can_publish"] is False
        assert RULE in {i.get("rule_id") for i in result["issues"]}


# spec: F19.ac42 — the claim/draft check (_check with changed_assignment) also refreshes before judging.
def test_db_claim_check_refreshes_before_judging():
    from api.schedule_publish import _assignments, _check, _target
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None), ("baking_cooking", None)])
        with _app(market) as conn:
            target = _target(conn, market["schedule"])
            issues = _check(conn, str(market["tenant"]), target, _assignments(conn, market["schedule"]),
                            datetime.now(UTC), changed_assignment=(market["shifts"][MINOR_REGISTER], MINOR_REGISTER),
                            premiums=[], require_verified=False)
        assert RULE in {i.get("rule_id") for i in issues}


# ---------------------------------------------------------------- verification status and migration

# spec: F19.ac44 — the canonical minor-occupation rule stays VERIFY on the seeded install.
def test_db_rule_stays_verify():
    with psycopg.connect(DSN) as conn:
        statuses = {row[0] for row in conn.execute(
            "SELECT verification_status FROM labor_rules WHERE rule_id = %s AND deleted_at IS NULL", (RULE,))}
    assert statuses == {"VERIFY"}


# spec: F19.ac44 — 0058 seeds nothing, refuses to drop recorded sources, and round-trips when empty.
def test_db_migration_round_trip():
    migration = import_module("db.migrations.versions.0058_cs021i_duty_producer")
    exists = "SELECT to_regclass('public.station_duty_roster_versions') IS NOT NULL"
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM station_duty_roster_versions").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM minor_duty_evidence WHERE source_version IS NOT NULL"
                            ).fetchone()[0] == 0
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True), \
                patch.object(migration.op, "execute", conn.execute):
            with pytest.raises(psycopg.errors.RaiseException):
                with conn.transaction():
                    migration.downgrade()
    with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True), \
            patch.object(migration.op, "execute", conn.execute):
        migration.downgrade()
        assert conn.execute(exists).fetchone()[0] is False
        assert conn.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'station_duty_roster_ops'"
                            ).fetchone()[0] == 0
        migration.upgrade()
        assert conn.execute(exists).fetchone()[0] is True



# ---------------------------------------------------------------- revalidation regressions (Codex CS-021i)

def _register_only(market):
    """Leave only the Register minor's assignment on the draft (Codex's fixture shape)."""
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM shift_assignments WHERE tenant_id = %s AND employee_id = %s",
                     (market["tenant"], MINOR_BARISTA))


def _broken(*_args, **_kwargs):
    raise RuntimeError("synthetic resolver failure")


KNOWN_MIXED = [("cashiering", None), ("operate_coffee_equipment", "unknown_device")]


# spec: F19.ac45 — a known canonical source whose evaluation fails never falls back to the Register title.
def test_db_known_source_resolver_failure_blocks_judge():
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, KNOWN_MIXED)
        judged = _judge(market, MINOR_REGISTER, resolver=_broken)
        assert judged.error.reason == "resolver_failed"
        assert judged.rule_result.result == "FAIL"
        assert "resolver_failed" in judged.rule_result.reason
        assert RULE in {r.rule_id for r in judged.evaluation.binding}


# spec: F19.ac45 — publish and draft edit are refused, not published, when a known source cannot be evaluated.
def test_db_known_source_resolver_failure_blocks_publish_and_draft_edit():
    from api import duty_evidence
    from api.schedule_edit import edit_assignment
    from api.schedule_edit_request import AssignmentSpan
    from api.schedule_publish import PublicationError, publish
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, KNOWN_MIXED)
        with patch.object(duty_evidence, "_classify", _broken):
            with _app(market) as conn:
                with pytest.raises(PublicationError) as caught:
                    publish(conn, str(market["tenant"]), "fixture-manager", market["schedule"])
                raise psycopg.Rollback()
            assert caught.value.status == 409
            assert RULE in {i.get("rule_id") for i in caught.value.detail["issues"]}
            with _app(market) as conn:
                revision = conn.execute("SELECT row_version FROM schedules WHERE schedule_id = %s",
                                        (market["schedule"],)).fetchone()[0]
                with pytest.raises(PublicationError) as edit:
                    edit_assignment(conn, str(market["tenant"]), "fixture-manager", market["schedule"], revision,
                                    operation="move",
                                    assignment=(market["shifts"][MINOR_REGISTER], MINOR_REGISTER),
                                    payload=AssignmentSpan(
                                        start_at=(market["start"] + timedelta(minutes=1)).isoformat(),
                                        end_at=market["end"].isoformat()))
                raise psycopg.Rollback()
            assert edit.value.status == 422
            assert RULE in {i.get("rule_id") for i in edit.value.detail["issues"]}
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT status FROM schedules WHERE schedule_id = %s",
                                (market["schedule"],)).fetchone()[0] == "draft"


# spec: F19.ac45 — read-only app_ro preflight never reports can_publish for an unevaluated known source.
def test_db_readonly_preflight_blocks_known_unmaterialized_source():
    from api.schedule_publish import preflight
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, KNOWN_MIXED)
        with tenant_session(DSN, role="app_ro", tenant_id=str(market["tenant"]), repeatable_read=True) as conn:
            result = preflight(conn, str(market["tenant"]), market["schedule"])
        assert result["can_publish"] is False
        assert RULE in {i.get("rule_id") for i in result["issues"]}
        assert _rows(market["tenant"], REGISTER)[0] == []  # read-only: nothing written


# spec: F19.ac45 — read-only preflight agrees with publish once the known source is materialized.
def test_db_readonly_preflight_judges_current_evidence():
    from api.schedule_publish import preflight
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with tenant_session(DSN, role="app_ro", tenant_id=str(market["tenant"]), repeatable_read=True) as conn:
            before = preflight(conn, str(market["tenant"]), market["schedule"])
        assert before["can_publish"] is False  # known source, evidence not yet produced
        _judge(market, MINOR_REGISTER)  # the trusted producer materializes it
        with tenant_session(DSN, role="app_ro", tenant_id=str(market["tenant"]), repeatable_read=True) as conn:
            after = preflight(conn, str(market["tenant"]), market["schedule"])
        assert RULE not in {i.get("rule_id") for i in after["issues"]}


# spec: F19.ac45 — a truly absent source keeps the Register-only fallback in read-only preflight too.
def test_db_readonly_preflight_absent_source_keeps_fallback():
    from api.schedule_publish import preflight
    with _tenant() as market:
        _register_only(market)
        with tenant_session(DSN, role="app_ro", tenant_id=str(market["tenant"]), repeatable_read=True) as conn:
            result = preflight(conn, str(market["tenant"]), market["schedule"])
        assert RULE not in {i.get("rule_id") for i in result["issues"]}


# spec: F19.ac45 — an unprovisioned roster schema is a truly absent source: the fallback still applies.
def test_db_absent_roster_schema_keeps_register_fallback():
    with _tenant() as market, psycopg.connect(DSN) as conn:
        conn.execute("DROP TABLE public.station_duty_roster_lines, public.station_duty_roster_versions CASCADE")
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
        conn.execute("SET LOCAL ROLE app_rw")
        judged = judge_assignment(conn, _assignment(market, MINOR_REGISTER))
        assert judged.rule_result.result == "PASS"
        conn.rollback()  # restores the roster tables


# spec: F19.ac46 — the write function serializes on the shared lock BEFORE reading the source (Codex race).
def test_db_source_edit_during_refresh_never_mixes_snapshots():
    import time

    from api import duty_evidence
    with _tenant() as market:
        tenant = market["tenant"]
        cutoff = market["day"] + timedelta(days=1)
        _roster(tenant, REGISTER, 1, [("cashiering", None)])
        initial = _judge(market, MINOR_REGISTER).refresh
        ready, result = threading.Event(), {}

        def refresh():
            try:
                with _app(market) as conn:
                    conn.execute("SET LOCAL lock_timeout = '5s'")
                    result["pid"] = conn.info.backend_pid
                    ready.set()
                    result["refresh"] = duty_evidence.refresh_assignment_evidence(
                        conn, _assignment(market, MINOR_REGISTER))
            except Exception as exc:  # asserted below
                result["error"] = exc

        with psycopg.connect(DSN) as writer, psycopg.connect(DSN, autocommit=True) as probe:
            writer.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
            writer.execute("SET LOCAL ROLE station_duty_roster_ops")
            writer.execute("UPDATE station_duty_roster_versions SET valid_to = %s WHERE station_id = %s",
                           (cutoff, REGISTER))
            writer.execute("INSERT INTO station_duty_roster_lines (tenant_id, station_id, source_version, duty_code) "
                           "VALUES (%s,%s,1,'baking_cooking')", (tenant, REGISTER))
            thread = threading.Thread(target=refresh)
            thread.start()
            assert ready.wait(3)
            deadline = time.monotonic() + 5
            while not probe.execute("SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND locktype = 'advisory' "
                                    "AND NOT granted)", (result["pid"],)).fetchone()[0]:
                assert time.monotonic() < deadline, result
                time.sleep(0.02)
            writer.commit()
            thread.join(10)
            assert not thread.is_alive()
        canonical = source_digest(1, True, initial.valid_from, cutoff, [("cashiering", None), ("baking_cooking", None)])
        rows, facts = _rows(tenant, REGISTER)
        if "error" in result:
            assert isinstance(result["error"], DutyEvidenceUnavailable)
            assert result["error"].reason == "source_changed"
            assert rows == []  # nothing stale is current
        else:  # a refresh that completes must have materialized ONE consistent snapshot
            assert [(r[2], r[5]) for r in rows] == [(canonical, cutoff)]
        for evidence_id, lines in facts.items():
            assert lines == [("baking_cooking", None), ("cashiering", None)], evidence_id
        judged = _judge(market, MINOR_REGISTER)
        assert judged.refresh.source_digest == canonical and judged.rule_result.result == "FAIL"
        rows, facts = _rows(tenant, REGISTER)
        assert [(r[2], r[5]) for r in rows] == [(canonical, cutoff)]
        assert list(facts.values()) == [[("baking_cooking", None), ("cashiering", None)]]


# spec: F19.ac46 — the SQL function alone (no Python lock) locks before reading: a stale digest is refused.
def test_db_write_function_serializes_before_reading_source():
    import time
    with _tenant() as market:
        tenant = market["tenant"]
        _roster(tenant, REGISTER, 1, [("cashiering", None)])
        stale = source_digest(1, True, date(2020, 1, 1), None, [("cashiering", None)])
        ready, result = threading.Event(), {}

        def call():
            try:
                with _app(market) as conn:
                    conn.execute("SET LOCAL lock_timeout = '5s'")
                    result["pid"] = conn.info.backend_pid
                    ready.set()
                    result["row"] = conn.execute("SELECT * FROM public.refresh_minor_duty_evidence(%s, %s, %s)",
                                                 (REGISTER, 1, stale)).fetchone()
            except Exception as exc:  # asserted below
                result["error"] = exc

        with psycopg.connect(DSN) as writer, psycopg.connect(DSN, autocommit=True) as probe:
            writer.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
            writer.execute("SET LOCAL ROLE station_duty_roster_ops")
            writer.execute("UPDATE station_duty_roster_versions SET valid_to = %s WHERE station_id = %s",
                           (market["day"] + timedelta(days=1), REGISTER))
            writer.execute("INSERT INTO station_duty_roster_lines (tenant_id, station_id, source_version, duty_code) "
                           "VALUES (%s,%s,1,'baking_cooking')", (tenant, REGISTER))
            thread = threading.Thread(target=call)
            thread.start()
            assert ready.wait(3)
            deadline = time.monotonic() + 5
            while not probe.execute("SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND locktype = 'advisory' "
                                    "AND NOT granted)", (result["pid"],)).fetchone()[0]:
                assert time.monotonic() < deadline, result
                time.sleep(0.02)
            writer.commit()
            thread.join(10)
            assert not thread.is_alive()
        assert isinstance(result.get("error"), psycopg.errors.SerializationFailure), result
        assert _rows(tenant, REGISTER)[0] == []


# spec: F19.ac46 — the write function refuses a snapshot-isolated caller that could materialize a stale source.
def test_db_write_function_refuses_repeatable_read_snapshot():
    with _tenant() as market:
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        digest = source_digest(1, True, date(2020, 1, 1), None, [("cashiering", None)])
        with psycopg.connect(DSN) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
            conn.execute("SET LOCAL ROLE app_rw")
            with pytest.raises(psycopg.errors.FeatureNotSupported):
                conn.execute("SELECT * FROM public.refresh_minor_duty_evidence(%s, %s, %s)", (REGISTER, 1, digest))
            conn.rollback()
        assert _rows(market["tenant"], REGISTER)[0] == []


def _producer_row(market):
    _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
    return _judge(market, MINOR_REGISTER).refresh.evidence_id


def _ops_rowcount(market, sql, params):
    with psycopg.connect(DSN) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
        conn.execute("SET LOCAL ROLE minor_duty_ops")
        return conn.execute(sql, params).rowcount


# spec: F19.ac47 — the manual writer cannot update, archive, delete or re-fact a producer row.
@pytest.mark.parametrize("sql", [
    "UPDATE minor_duty_evidence SET archived = true WHERE evidence_id = %s",
    "UPDATE minor_duty_evidence SET complete = false, valid_to = '2099-01-01' WHERE evidence_id = %s",
    "DELETE FROM minor_duty_evidence WHERE evidence_id = %s",
    "UPDATE minor_duty_fact SET duty_code = 'bagging_carryout' WHERE evidence_id = %s",
    "UPDATE minor_duty_fact SET device_class = 'forged_device' WHERE evidence_id = %s",
    "DELETE FROM minor_duty_fact WHERE evidence_id = %s",
])
def test_db_manual_writer_cannot_mutate_producer_rows(sql):
    with _tenant() as market:
        evidence = _producer_row(market)
        before = _rows(market["tenant"], REGISTER, current_only=False)
        try:
            affected = _ops_rowcount(market, sql, (evidence,))
        except psycopg.errors.InsufficientPrivilege:
            affected = 0
        assert affected == 0
        assert _rows(market["tenant"], REGISTER, current_only=False) == before


# spec: F19.ac47 — the manual writer cannot attach facts to a producer row.
def test_db_manual_writer_cannot_add_producer_facts():
    with _tenant() as market:
        evidence = _producer_row(market)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _ops_rowcount(market, "INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code) "
                                  "VALUES (app_current_tenant(), %s, 'baking_cooking')", (evidence,))
        assert _rows(market["tenant"], REGISTER)[1] == {evidence: [("cashiering", None)]}


# spec: F19.ac47 — the documented manual (non-producer) path still inserts, updates and deletes its own rows.
def test_db_manual_writer_keeps_its_non_producer_path():
    with _tenant() as market:
        with psycopg.connect(DSN) as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
            conn.execute("SET LOCAL ROLE minor_duty_ops")
            evidence = conn.execute(
                """INSERT INTO minor_duty_evidence (tenant_id, location_id, station_id, complete, valid_from,
                       provenance) VALUES (app_current_tenant(), 17, %s, true, '2020-01-01', 'cs021c-synthetic')
                   RETURNING evidence_id""", (REGISTER,)).fetchone()[0]
            conn.execute("INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code) "
                         "VALUES (app_current_tenant(), %s, 'cashiering')", (evidence,))
            assert conn.execute("UPDATE minor_duty_fact SET duty_code = 'bagging_carryout' WHERE evidence_id = %s",
                                (evidence,)).rowcount == 1
            assert conn.execute("UPDATE minor_duty_evidence SET archived = true WHERE evidence_id = %s",
                                (evidence,)).rowcount == 1
            assert conn.execute("DELETE FROM minor_duty_evidence WHERE evidence_id = %s", (evidence,)).rowcount == 1


# spec: F19.ac47 — PostgreSQL itself carries the restriction (policies scoped to the manual role).
def test_db_manual_writer_restriction_is_a_database_policy():
    with psycopg.connect(DSN) as conn:
        policies = {(row[0], row[1], row[2]) for row in conn.execute(
            """SELECT tablename, cmd, permissive FROM pg_policies
               WHERE tablename IN ('minor_duty_evidence', 'minor_duty_fact') AND 'minor_duty_ops' = ANY(roles)""")}
    assert ("minor_duty_evidence", "UPDATE", "RESTRICTIVE") in policies
    assert ("minor_duty_evidence", "DELETE", "RESTRICTIVE") in policies
    assert {("minor_duty_fact", cmd, "RESTRICTIVE") for cmd in ("INSERT", "UPDATE", "DELETE")} <= policies


# spec: F19.ac47 — an idempotent replay re-checks persisted facts and re-materializes a tampered row.
def test_db_replay_rechecks_persisted_facts():
    with _tenant() as market:
        evidence = _producer_row(market)
        with psycopg.connect(DSN) as conn:  # migration owner, simulating out-of-band tampering
            conn.execute("UPDATE minor_duty_fact SET duty_code = 'bagging_carryout' WHERE evidence_id = %s",
                         (evidence,))
        replay = _judge(market, MINOR_REGISTER).refresh
        assert replay.outcome == "created" and replay.evidence_id != evidence
        rows, facts = _rows(market["tenant"], REGISTER)
        assert [r[0] for r in rows] == [replay.evidence_id]
        assert facts[replay.evidence_id] == [("cashiering", None)]


# spec: F19.ac48 — a statement timeout during the assignment read is typed and leaves the caller usable.
def test_db_assignment_read_timeout_is_typed_and_contained():
    from api import duty_evidence
    with _tenant() as market:
        original = duty_evidence.execute_statement

        def slow(conn, query, params=None):
            if "FROM shift_assignments a" in query:
                conn.execute("SELECT pg_sleep(0.5)")
            return original(conn, query, params)

        with _app(market) as conn:
            conn.execute("SET LOCAL statement_timeout = '100ms'")
            with patch.object(duty_evidence, "execute_statement", slow), \
                    pytest.raises(DutyEvidenceUnavailable) as caught:
                duty_evidence.refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
            assert caught.value.reason == "timeout"
            assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
            conn.execute("SET LOCAL statement_timeout = 0")
            assert conn.execute("SELECT 1").fetchone() == (1,)


# spec: F19.ac48 — a negative canonical employee id reaches the database, which agrees with the parser.
def test_db_negative_employee_id_is_canonical():
    with _tenant() as market, pytest.raises(AssignmentNotFound):
        with _app(market) as conn:
            refresh_assignment_evidence(conn, {"assignment_id": f"{market['shifts'][MINOR_REGISTER]}:-7"})


def _provenance(market):
    with psycopg.connect(DSN) as conn:
        heads = conn.execute(
            """SELECT provenance_id, shift_id, employee_id, evidence_id, station_id, local_date, source_version,
                      source_digest FROM minor_duty_assignment_provenance WHERE tenant_id = %s
               ORDER BY recorded_at""", (market["tenant"],)).fetchall()
        equipment = {head[0]: conn.execute(
            """SELECT duty_code, equipment_key, catalog_status, classification_id, classification,
                      catalog_effective_from FROM minor_duty_assignment_equipment
               WHERE tenant_id = %s AND provenance_id = %s ORDER BY duty_code, equipment_key""",
            (market["tenant"], head[0])).fetchall() for head in heads}
    return heads, equipment


def _catalog_id(market, key):
    with psycopg.connect(DSN) as conn:
        return conn.execute("SELECT classification_id FROM minor_equipment_classifications "
                            "WHERE tenant_id = %s AND equipment_key = %s", (market["tenant"], key)).fetchone()[0]


# spec: F19.ac49 — the assignment, employee, source and exact catalog record are persisted as provenance.
def test_db_assignment_and_catalog_provenance_persisted():
    with _tenant() as market:
        _catalog(market["tenant"])
        _roster(market["tenant"], BARISTA, 1,
                [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")])
        with _app(market) as conn:
            first = refresh_assignment_evidence(conn, _assignment(market, MINOR_BARISTA))
        heads, equipment = _provenance(market)
        assert len(heads) == 1
        provenance_id, shift, employee, evidence, station, local_date, version, digest = heads[0]
        assert (shift, employee, evidence, station, local_date, version, digest) == (
            market["shifts"][MINOR_BARISTA], MINOR_BARISTA, first.evidence_id, BARISTA, market["day"], 1,
            first.source_digest)
        assert first.provenance_id == provenance_id
        assert equipment[provenance_id] == [(
            "operate_coffee_equipment", "automatic_coffee_machine", "resolved",
            _catalog_id(market, "automatic_coffee_machine"), "PERMITTED", date(2020, 1, 1))]
        with _app(market) as conn:  # replay: no duplicate provenance
            assert refresh_assignment_evidence(conn, _assignment(market, MINOR_BARISTA)).provenance_id == provenance_id
        assert len(_provenance(market)[0]) == 1


# spec: F19.ac49 — an unknown device is recorded with no catalog record, never a guessed one.
def test_db_unknown_device_provenance_has_no_catalog_record():
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, KNOWN_MIXED)
        _judge(market, MINOR_REGISTER)
        heads, equipment = _provenance(market)
        assert [row[:4] for row in equipment[heads[0][0]]] == [
            ("operate_coffee_equipment", "unknown_device", "no_record", None)]


# spec: F19.ac49 — publication records provenance for every persisted assignment at a sourced station.
def test_db_publish_records_assignment_provenance():
    from api.schedule_publish import publish
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with psycopg.connect(DSN) as conn:  # a synthetic manager actor, removed below
            actor = conn.execute("INSERT INTO tenant_users (tenant_id, email, password_hash, role) "
                                 "VALUES (%s, 'synthetic@example.test', 'synthetic', 'manager') RETURNING id",
                                 (market["tenant"],)).fetchone()[0]
        try:
            with _app(market) as conn:
                assert publish(conn, str(market["tenant"]), str(actor), market["schedule"])["status"] == "published"
                # Read back as app_rw inside the publishing transaction (RLS-scoped), then discard it.
                heads = conn.execute("SELECT shift_id, employee_id, source_version "
                                     "FROM minor_duty_assignment_provenance").fetchall()
                raise psycopg.Rollback()
        finally:
            with psycopg.connect(DSN) as conn:
                conn.execute("DELETE FROM tenant_users WHERE id = %s", (actor,))
        assert heads == [(market["shifts"][MINOR_REGISTER], MINOR_REGISTER, 1)]


# spec: F19.ac49 — one duty may reference several devices; every one is materialized and judged.
@pytest.mark.parametrize("approve_both, expected", [(True, "PASS"), (False, "FAIL")])
def test_db_multiple_equipment_per_duty(approve_both, expected):
    lines = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine"),
             ("operate_coffee_equipment", "drip_brewer")]
    with _tenant() as market:
        _catalog(market["tenant"])
        if approve_both:
            _catalog(market["tenant"], key="drip_brewer")
        _roster(market["tenant"], BARISTA, 1, lines)
        judged = _judge(market, MINOR_BARISTA)
        assert judged.rule_result.result == expected
        assert sorted((d.duty_code, d.equipment_key) for d in judged.refresh.duties) == sorted(lines)
        _, facts = _rows(market["tenant"], BARISTA)
        assert list(facts.values()) == [sorted(lines)]
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT public.station_duty_roster_digest(%s, %s, 1)",
                                (market["tenant"], BARISTA)).fetchone()[0] == judged.refresh.source_digest
        heads, equipment = _provenance(market)
        assert [row[1] for row in equipment[heads[0][0]]] == ["automatic_coffee_machine", "drip_brewer"]



# ---------------------------------------------------------------- second revalidation regressions (Codex 97d0)

def _readonly_preflight(market):
    from api.schedule_publish import preflight
    with tenant_session(DSN, role="app_ro", tenant_id=str(market["tenant"]), repeatable_read=True) as conn:
        return preflight(conn, str(market["tenant"]), market["schedule"])


def _move_register_shift(market, **changes):
    """Change the Register minor's persisted shift as the real app_rw role and commit."""
    assignments = ", ".join(f"{column} = {expression}" for column, expression in changes.items())
    _as_role(market["tenant"], "app_rw", [(f"UPDATE shifts SET {assignments} WHERE shift_id = %s",
                                           (market["shifts"][MINOR_REGISTER],))])


def _provenance_row(provenance_id):
    with psycopg.connect(DSN) as conn:
        return conn.execute("SELECT evidence_id, station_id, local_date FROM minor_duty_assignment_provenance "
                            "WHERE provenance_id = %s", (provenance_id,)).fetchone()


# spec: F19.ac45 — a KNOWN incomplete or complete-but-empty Register roster never falls back to the Register
# title: judge, app_ro preflight, publish, draft edit and the claim check all refuse it (real roles).
@pytest.mark.parametrize("lines, complete", [
    ([("cashiering", None)], False),
    ([], True),
    ([], False),
], ids=["incomplete", "complete_empty", "incomplete_empty"])
def test_db_known_partial_register_roster_never_falls_back(lines, complete):
    from api.schedule_edit import edit_assignment
    from api.schedule_edit_request import AssignmentSpan
    from api.schedule_publish import PublicationError, _assignments, _check, _target, publish
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, lines, complete=complete)
        judged = _judge(market, MINOR_REGISTER)
        assert judged.error is None and judged.refresh.status == "current"
        assert judged.rule_result.result == "FAIL", judged.rule_result.reason
        assert RULE in {r.rule_id for r in judged.evaluation.binding}
        readonly = _readonly_preflight(market)  # the evidence is now current: app_ro must still refuse
        assert readonly["can_publish"] is False
        assert RULE in {i.get("rule_id") for i in readonly["issues"]}
        with _app(market) as conn:
            with pytest.raises(PublicationError) as published:
                publish(conn, str(market["tenant"]), "fixture-manager", market["schedule"])
            raise psycopg.Rollback()
        assert published.value.status == 409
        assert RULE in {i.get("rule_id") for i in published.value.detail["issues"]}
        with _app(market) as conn:
            revision = conn.execute("SELECT row_version FROM schedules WHERE schedule_id = %s",
                                    (market["schedule"],)).fetchone()[0]
            with pytest.raises(PublicationError) as edited:
                edit_assignment(conn, str(market["tenant"]), "fixture-manager", market["schedule"], revision,
                                operation="move", assignment=(market["shifts"][MINOR_REGISTER], MINOR_REGISTER),
                                payload=AssignmentSpan(start_at=(market["start"] + timedelta(minutes=1)).isoformat(),
                                                       end_at=market["end"].isoformat()))
            raise psycopg.Rollback()
        assert edited.value.status == 422
        assert RULE in {i.get("rule_id") for i in edited.value.detail["issues"]}
        with _app(market) as conn:
            target = _target(conn, market["schedule"])
            claim_issues = _check(conn, str(market["tenant"]), target, _assignments(conn, market["schedule"]),
                                  datetime.now(UTC), changed_assignment=(market["shifts"][MINOR_REGISTER],
                                                                         MINOR_REGISTER),
                                  premiums=[], require_verified=False)
            raise psycopg.Rollback()
        assert RULE in {i.get("rule_id") for i in claim_issues}
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT status FROM schedules WHERE schedule_id = %s",
                                (market["schedule"],)).fetchone()[0] == "draft"


# spec: F19.ac45 — a recorded restriction in an incomplete known roster still denies, citing the restriction.
def test_db_known_incomplete_roster_restriction_still_cited():
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, [("baking_cooking", None)], complete=False)
        judged = _judge(market, MINOR_REGISTER)
        assert judged.rule_result.result == "FAIL" and "570.33" in judged.rule_result.reason


# spec: F19.ac46 — the assignment is serialized BEFORE its station/date is read: a concurrent app_rw station move
# (two live stations, the second pre-materialized) yields evidence and provenance for ONE station and source.
def test_db_assignment_station_move_during_refresh_keeps_evidence_and_provenance_together():
    import time

    from api import duty_evidence
    with _tenant() as market:
        tenant = market["tenant"]
        _register_only(market)
        _roster(tenant, REGISTER, 1, [("cashiering", None)])
        _roster(tenant, BARISTA, 1, [("baking_cooking", None)])
        with _app(market) as conn:
            barista = duty_evidence.refresh_station_evidence(conn, 17, BARISTA, market["day"])
        ready, result = threading.Event(), {}

        def refresh():
            try:
                with _app(market) as conn:
                    conn.execute("SET LOCAL lock_timeout = '5s'")
                    result["pid"] = conn.info.backend_pid
                    ready.set()
                    result["refresh"] = duty_evidence.refresh_assignment_evidence(
                        conn, _assignment(market, MINOR_REGISTER))
            except Exception as exc:  # asserted below
                result["error"] = exc

        with psycopg.connect(DSN) as writer, psycopg.connect(DSN, autocommit=True) as probe:
            writer.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
            writer.execute("SET LOCAL ROLE app_rw")  # the shift write trigger takes the evidence lock
            writer.execute("UPDATE shifts SET station_id = %s WHERE shift_id = %s",
                           (BARISTA, market["shifts"][MINOR_REGISTER]))
            thread = threading.Thread(target=refresh)
            thread.start()
            assert ready.wait(3)
            deadline = time.monotonic() + 5
            while not probe.execute("SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND locktype = 'advisory' "
                                    "AND NOT granted)", (result["pid"],)).fetchone()[0]:
                assert time.monotonic() < deadline, result
                time.sleep(0.02)
            writer.commit()
            thread.join(10)
            assert not thread.is_alive()
        assert "error" not in result, result
        refreshed = result["refresh"]
        assert refreshed.station_id == BARISTA
        assert refreshed.evidence_id == barista.evidence_id
        assert _provenance_row(refreshed.provenance_id) == (refreshed.evidence_id, BARISTA, refreshed.local_date)


# spec: F19.ac49 — a persisted same-version shift date change records provenance for the exact new local date;
# replay on either date reuses that date's own provenance row.
def test_db_same_version_date_change_records_exact_local_date():
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, [("cashiering", None)])
        with _app(market) as conn:
            first = refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
        assert _provenance_row(first.provenance_id)[2] == market["day"]
        step = 1 if market["day"].weekday() < 6 else -1
        _move_register_shift(market, start_at=f"start_at + interval '{step} day'",
                             end_at=f"end_at + interval '{step} day'")
        with _app(market) as conn:
            moved = refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
        assert moved.local_date == market["day"] + timedelta(days=step)
        assert moved.evidence_id == first.evidence_id  # same station source version
        assert moved.provenance_id != first.provenance_id
        assert _provenance_row(moved.provenance_id) == (moved.evidence_id, REGISTER, moved.local_date)
        with _app(market) as conn:
            assert refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER)).provenance_id == \
                moved.provenance_id
        _move_register_shift(market, start_at=f"start_at - interval '{step} day'",
                             end_at=f"end_at - interval '{step} day'")
        with _app(market) as conn:
            back = refresh_assignment_evidence(conn, _assignment(market, MINOR_REGISTER))
        assert back.provenance_id == first.provenance_id
        assert _provenance_row(back.provenance_id)[2] == market["day"]


# spec: F19.ac45 — read-only preflight validates persisted producer FACTS against the source, not only the
# header/version: out-of-band fact drift returns can_publish=False and writes nothing.
def test_db_readonly_preflight_detects_persisted_fact_drift():
    with _tenant() as market:
        _register_only(market)
        _roster(market["tenant"], REGISTER, 1, [("baking_cooking", None)])
        evidence = _judge(market, MINOR_REGISTER).refresh.evidence_id
        with psycopg.connect(DSN) as conn:  # migration owner, simulating out-of-band drift
            conn.execute("UPDATE minor_duty_fact SET duty_code = 'cashiering' WHERE evidence_id = %s", (evidence,))
        before = _rows(market["tenant"], REGISTER, current_only=False)
        result = _readonly_preflight(market)
        assert result["can_publish"] is False
        assert RULE in {i.get("rule_id") for i in result["issues"]}
        assert _rows(market["tenant"], REGISTER, current_only=False) == before  # read-only: nothing written


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
