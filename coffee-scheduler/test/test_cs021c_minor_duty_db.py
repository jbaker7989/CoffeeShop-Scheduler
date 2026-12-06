"""CS-021c — realistic PostgreSQL positives and negatives for minor duty/equipment evidence.

Exercises the REAL runtime read path (migration 0050 tables + RLS + the engine's
`load_scoped_snapshot` loader) against the canonical maven-demo seed, inside rollback-scoped
transactions so nothing is committed. Evidence is written only as the provisioning `minor_duty_ops`
role; ordinary `app_rw`/`app_ro` sessions are read-only. The rule stays VERIFY — the fixtures are
synthetic and no real-device classification is approved (see docs/sdd-cs021c.md).

Gated on a disposable DATABASE_URL (never a shared/production DB). Run with a pg16 migrated to head
and seeded by scripts/etl_excel_to_postgres.py:
    DATABASE_URL=... python3 -m pytest test/test_cs021c_minor_duty_db.py -q
"""

import os
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coffee-scheduler"))

from agents.scheduler.constraints import legality_from_compliance  # noqa: E402
from agents.scheduler.inputs import EmployeeInput, SolverInputs, StationInput  # noqa: E402
from agents.scheduler.shifts import ShiftSlot  # noqa: E402
from compliance.engine import Proposal, evaluate, load_scoped_snapshot  # noqa: E402
from data_access.session import tenant_session  # noqa: E402

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")

TENANT = "00000000-0000-0000-0000-000000000001"
OTHER_TENANT = "ffffffff-0000-0000-0000-0000000000ff"
NY = ZoneInfo("America/New_York")
MINOR_BARISTA = 1001            # seeded 15-year-old whose role is Barista at location 5
STATION = "5:ESPRESSO-1"        # seeded Barista station at location 5
SHIFT_DAY = date(2026, 11, 18)
RULE = "FED-MINOR-1415-OCCUPATION"


def _proposal():
    start = datetime(2026, 11, 18, 10, 0, tzinfo=NY)
    return Proposal(
        tenant_id=TENANT, location_id=5, employee_id=MINOR_BARISTA, role="Barista",
        start_at=start, end_at=start + timedelta(hours=4), breaks=[],
        week_start=date(2026, 11, 16), week_shifts=[], week_complete=True,
        crew=None, crew_complete=False, assignment_stations=(STATION,),
    )


@contextmanager
def _session():
    """A rollback-scoped transaction on the disposable DB; yields the owning connection."""
    with psycopg.connect(DSN) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT,))
        try:
            yield conn
        finally:
            conn.rollback()


def _seed_evidence(conn, duties, *, complete=True, station=STATION, location_id=5,
                   valid_from=date(2026, 1, 1), valid_to=None, archived=False):
    """Insert one evidence row + its duties as the provisioning role, then drop back to app_rw."""
    conn.execute("SET LOCAL ROLE minor_duty_ops")
    evidence_id, = conn.execute(
        """INSERT INTO minor_duty_evidence
               (tenant_id, location_id, station_id, complete, valid_from, valid_to, provenance, archived)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING evidence_id""",
        (TENANT, location_id, station, complete, valid_from, valid_to, "cs021c-synthetic", archived),
    ).fetchone()
    for duty_code, device_class in duties:
        conn.execute(
            """INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code, device_class)
               VALUES (%s,%s,%s,%s)""",
            (TENANT, evidence_id, duty_code, device_class),
        )
    conn.execute("SET LOCAL ROLE app_rw")
    return evidence_id


def _seed_test_catalog(conn):
    """CS-021j: clear ``automatic_coffee_machine`` with a SYNTHETIC catalog record (not an approval).

    Devices clear only through an approved catalog record, and production ships none. The positive
    tests insert this fixture as the catalog provisioning role inside their rollback-scoped
    transaction, then drop back to the owner.
    """
    conn.execute("SET LOCAL ROLE equipment_catalog_ops")
    conn.execute(
        """INSERT INTO minor_equipment_classifications
               (tenant_id, equipment_key, operation_code, classification, cfr_citation, source_url,
                approval_reference, approved_on, effective_from)
           VALUES (%s, 'automatic_coffee_machine', 'operate_coffee_equipment', 'PERMITTED',
                   '29 CFR 570.34(i)', %s, 'TEST-FIXTURE-NOT-APPROVED', %s, %s)""",
        (TENANT, "https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
                 "subpart-C/section-570.34", date(2026, 1, 1), date(2026, 1, 1)),
    )
    conn.execute("RESET ROLE")


def _minor_result(conn):
    """Load the real scoped snapshot, isolate the minor rule, and evaluate the Barista proposal."""
    proposal = _proposal()
    snapshot = load_scoped_snapshot(conn, proposal)
    snapshot = replace(snapshot, rules=tuple(r for r in snapshot.rules if r.rule_id == RULE))
    evaluation = evaluate(proposal, snapshot=snapshot)
    rows = [r for r in evaluation.results if r.rule_id == RULE]
    assert len(rows) == 1, rows
    return rows[0], evaluation


# spec: F10.ac15 — complete trusted permitted evidence permits a Barista the title list would block.
def test_db_complete_permitted_evidence_permits_barista():
    with _session() as conn:
        _seed_test_catalog(conn)
        _seed_evidence(conn, [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")])
        row, _ = _minor_result(conn)
        assert row.result == "PASS"
        assert row.verification_status == "VERIFY"  # evaluated, not promoted


# spec: F10.ac15 — a complete record with a restricted power food-grinder duty FAILs and binds.
def test_db_restricted_duty_fails_and_binds():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None), ("power_food_grinder", None)])
        row, evaluation = _minor_result(conn)
        assert row.result == "FAIL"
        assert "570.33" in row.reason
        assert RULE in {r.rule_id for r in evaluation.binding}


# spec: F10.ac15 — an ambiguous "espresso" machine with no resolved class stays UNKNOWN -> FAIL.
def test_db_ambiguous_device_fails():
    with _session() as conn:
        _seed_evidence(conn, [("operate_espresso_machine", None)])
        row, _ = _minor_result(conn)
        assert row.result == "FAIL"


# spec: F10.ac15 — evidence that expired between generation and publish reverts to the allow-list.
def test_db_expired_evidence_reverts_to_allow_list():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None)], valid_from=date(2026, 1, 1), valid_to=date(2026, 11, 1))
        row, _ = _minor_result(conn)
        assert row.result == "FAIL"  # Barista blocked by the conservative title list


# spec: F10.ac15 — an incomplete record cannot broaden a blocked role.
def test_db_incomplete_record_does_not_broaden():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None)], complete=False)
        row, _ = _minor_result(conn)
        assert row.result == "FAIL"


# spec: F10.ac15 — no evidence at all keeps the conservative role-title verdict.
def test_db_absent_evidence_is_conservative():
    with _session() as conn:
        conn.execute("SET LOCAL ROLE app_rw")
        row, _ = _minor_result(conn)
        assert row.result == "FAIL"


# spec: F10.ac15 — an ordinary schedule session (app_rw) cannot write duty evidence (authority).
def test_db_app_rw_cannot_write_evidence():
    with _session() as conn:
        conn.execute("SET LOCAL ROLE app_rw")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                """INSERT INTO minor_duty_evidence
                       (tenant_id, location_id, station_id, complete, valid_from, provenance)
                   VALUES (%s,5,%s,true,%s,'forged')""",
                (TENANT, STATION, date(2026, 1, 1)),
            )


# spec: F10.ac15 — RLS confines rows to the authenticated tenant; another tenant context sees none.
def test_db_rls_tenant_isolation():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None)])
        conn.execute("SET LOCAL ROLE app_ro")
        visible = conn.execute("SELECT count(*) FROM minor_duty_evidence").fetchone()[0]
        assert visible == 1
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (OTHER_TENANT,))
        hidden = conn.execute("SELECT count(*) FROM minor_duty_evidence").fetchone()[0]
        assert hidden == 0


# --- BUG-095: operation/device vocabularies and incomplete-restriction preservation (real PG) ---

MINOR_REGISTER = 1005           # seeded 15-year-old whose role is Register at location 5
REGISTER_STATION = "5:REGISTER-1"


def _result_for(conn, employee_id, role, station):
    """Load the real scoped snapshot and evaluate the minor-occupation rule for one assignment."""
    start = datetime(2026, 11, 18, 10, 0, tzinfo=NY)
    proposal = Proposal(
        tenant_id=TENANT, location_id=5, employee_id=employee_id, role=role,
        start_at=start, end_at=start + timedelta(hours=4), breaks=[],
        week_start=date(2026, 11, 16), week_shifts=[], week_complete=True,
        crew=None, crew_complete=False, assignment_stations=(station,),
    )
    snapshot = load_scoped_snapshot(conn, proposal)
    snapshot = replace(snapshot, rules=tuple(r for r in snapshot.rules if r.rule_id == RULE))
    rows = [r for r in evaluate(proposal, snapshot=snapshot).results if r.rule_id == RULE]
    assert len(rows) == 1, rows
    return rows[0]


# spec: F10.ac15 — real PG: an equipment operation with no device classification denies a Barista.
def test_db_equipment_operation_without_device_fails():
    with _session() as conn:
        _seed_evidence(conn, [("operate_coffee_equipment", None)], station=STATION)
        assert _result_for(conn, MINOR_BARISTA, "Barista", STATION).result == "FAIL"


# spec: F10.ac15 — real PG: a device identifier placed in the operation field authorizes nothing.
def test_db_device_token_in_operation_field_fails():
    with _session() as conn:
        _seed_evidence(conn, [("automatic_coffee_machine", None)], station=STATION)
        assert _result_for(conn, MINOR_BARISTA, "Barista", STATION).result == "FAIL"


# spec: F10.ac15 — real PG: a restriction in an ACTIVE but INCOMPLETE row binds a Register minor.
def test_db_active_incomplete_restriction_is_preserved():
    with _session() as conn:
        _seed_evidence(conn, [("power_food_grinder", None)], complete=False, station=REGISTER_STATION)
        assert _result_for(conn, MINOR_REGISTER, "Register", REGISTER_STATION).result == "FAIL"


# spec: F10.ac15 — real PG: the supported complete operation+device pair permits a blocked role.
def test_db_supported_operation_device_pair_permits():
    pair = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]
    with _session() as conn:
        _seed_test_catalog(conn)
        _seed_evidence(conn, pair, station=STATION)
        assert _result_for(conn, MINOR_BARISTA, "Barista", STATION).result == "PASS"


# --- real solver candidate path (legality_from_compliance over the seeded DB) ---

STATION_2 = "5:ESPRESSO-2"
MINOR_EMP = EmployeeInput(
    MINOR_BARISTA, "Barista", 3, 5, True, False, False, False, Decimal("16"), "open", 0, 40,
    date(2011, 4, 21), True, "NYC-DOE-2026-27", "", False,
)
BARISTA_STATIONS = (
    StationInput(STATION, 5, "espresso", "Barista"),
    StationInput(STATION_2, 5, "espresso", "Barista"),
)


def _solver_inputs():
    return SolverInputs((), BARISTA_STATIONS, (), (), (), (), (), None, (MINOR_EMP,), (), None,
                        (SHIFT_DAY, SHIFT_DAY), "tax", frozenset(), frozenset(), frozenset())


def _solver_binding(conn):
    """Evaluate the real CP-SAT candidate legality for the minor Barista at a location-5 slot."""
    conn.execute("SET LOCAL ROLE app_rw")
    legality = legality_from_compliance(conn, _solver_inputs())
    verdict = legality(MINOR_EMP, ShiftSlot(5, SHIFT_DAY, Decimal("8"), Decimal("12")))
    return verdict, {rule_id for rule_id, _ in verdict.binding}


# spec: F10.ac15 — real solver: every Barista station proven permitted clears the covered minor.
def test_db_solver_all_permitted_allows_candidate():
    permitted = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]
    with _session() as conn:
        _seed_test_catalog(conn)
        _seed_evidence(conn, permitted, station=STATION)
        _seed_evidence(conn, permitted, station=STATION_2)
        _, binding = _solver_binding(conn)
        assert RULE not in binding


# spec: F10.ac15 — real solver: a restricted duty at one Barista station excludes the candidate.
def test_db_solver_restricted_station_excludes():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None)], station=STATION)
        _seed_evidence(conn, [("power_food_grinder", None)], station=STATION_2)
        verdict, binding = _solver_binding(conn)
        assert RULE in binding
        assert verdict.allowed is False


# spec: F10.ac15 — real solver: evidence on a different (Register) station does not clear a Barista
# candidate — its own stations have no evidence, so the conservative title list excludes it.
def test_db_solver_different_station_isolated():
    with _session() as conn:
        _seed_evidence(conn, [("cashiering", None)], station="5:REGISTER-1", location_id=5)
        _, binding = _solver_binding(conn)
        assert RULE in binding


# --- real publication check + claim re-read of changed authority (synthetic non-NYC tenant) ---
#
# A synthetic tenant with jurisdiction NY-STATE (no NYC rule) so the FPC supervision coverage check
# is absent: the only rule that binds here is the canonical minor-occupation rule, and the
# publication/claim paths re-read the persisted duty evidence each time they run.

from uuid import uuid4  # noqa: E402


@contextmanager
def _synthetic_minor_tenant():
    """A persisted non-NYC tenant with a draft Register shift held by a 15-year-old; yields ids.

    Rows are written as the superuser (which bypasses RLS) and cleaned up afterwards. The minor is a
    Register employee: the role-title list PASSes, so a verdict change proves the DUTY evidence —
    re-read on every check — is what carries authority.
    """
    tenant = uuid4()
    start = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=14)
    end = start + timedelta(hours=3)
    week = start.date() - timedelta(days=start.weekday())
    dob = (start.date() - timedelta(days=15 * 365 + 40))  # ~15 years old, clear of the birthday edge
    station = "17:REG-1"
    emp = 9001
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO tenants (id, slug, name, status, timezone, jurisdiction) "
                     "VALUES (%s,%s,'Synthetic','active','America/New_York','NY-STATE')", (tenant, tenant.hex))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,17)", (tenant,))
        conn.execute("""INSERT INTO stations (tenant_id, location_id, station_id, station_type, staffed_by_role)
                        VALUES (%s,17,%s,'register','Register')""", (tenant, station))
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
        conn.execute("""INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                            dob, hourly_rate, is_enrolled, food_protection_cert)
                        VALUES (%s,%s,'Register',3,17,%s,16,false,false)""", (tenant, emp, dob))
        conn.execute("""INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement,
                            applies_age_min, applies_age_max, metric, unit, value_text,
                            effective_from, verification_status)
                        VALUES (%s,'FED-MINOR-1415-OCCUPATION','US-FED','HARD',14,15,'role_eligibility',
                            'ROLE','Register','2020-01-01','VERIFY')""", (tenant,))
        schedule = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                   VALUES (%s,17,%s,'draft',1) RETURNING schedule_id""",
                                (tenant, week)).fetchone()[0]
        shift = conn.execute("""INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, role,
                                    start_at, end_at)
                                VALUES (%s,%s,17,%s,'Register',%s,%s) RETURNING shift_id""",
                             (tenant, schedule, station, start, end)).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
                     (tenant, shift, emp))
    try:
        yield {"tenant": tenant, "schedule": schedule, "shift": shift, "station": station,
               "employee": emp, "start": start, "end": end, "week": week}
    finally:
        with psycopg.connect(DSN) as conn:
            for table in ("minor_duty_fact", "minor_duty_evidence", "shift_assignments", "shifts",
                          "schedules", "labor_rules", "employees", "employer_config", "stations", "stores"):
                conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM tenants WHERE id = %s", (tenant,))


def _put_evidence(tenant, station, duties):
    """Replace the station's persisted duty evidence (as superuser), committing the change."""
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM minor_duty_evidence WHERE tenant_id = %s AND station_id = %s", (tenant, station))
        evidence_id, = conn.execute(
            """INSERT INTO minor_duty_evidence
                   (tenant_id, location_id, station_id, complete, valid_from, provenance)
               VALUES (%s,17,%s,true,%s,'cs021c-synthetic') RETURNING evidence_id""",
            (tenant, station, date(2020, 1, 1)),
        ).fetchone()
        for duty_code, device_class in duties:
            conn.execute(
                "INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code, device_class) VALUES (%s,%s,%s,%s)",
                (tenant, evidence_id, duty_code, device_class),
            )


def _publication_rule_ids(market):
    from api.schedule_publish import preflight
    with tenant_session(DSN, role="app_rw", tenant_id=str(market["tenant"])) as conn:
        result = preflight(conn, str(market["tenant"]), market["schedule"])
    return result["can_publish"], {i.get("rule_id") for i in result["issues"]}


# spec: F10.ac15 — the real publication check re-reads persisted duty evidence: a restricted duty
# denies a Register minor the title list would pass, and replacing it with permitted evidence clears.
def test_db_publication_rereads_changed_authority():
    with _synthetic_minor_tenant() as market:
        _put_evidence(market["tenant"], market["station"], [("power_food_grinder", None)])
        can_publish, rule_ids = _publication_rule_ids(market)
        assert can_publish is False
        assert RULE in rule_ids

        _put_evidence(market["tenant"], market["station"], [("cashiering", None)])
        can_publish, rule_ids = _publication_rule_ids(market)
        assert can_publish is True
        assert RULE not in rule_ids


# spec: F10.ac15 — the claim's compliance re-read (the real _check with changed_assignment, as the
# claim calls it) also re-reads changed authority: restricted evidence binds, permitted clears.
def test_db_claim_rereads_changed_authority():
    from api.schedule_publish import _assignments, _check, _target

    def _claim_rule_ids(market):
        with tenant_session(DSN, role="app_rw", tenant_id=str(market["tenant"])) as conn:
            target = _target(conn, market["schedule"])
            rows = _assignments(conn, market["schedule"])
            issues = _check(conn, str(market["tenant"]), target, rows, datetime.now(UTC),
                            changed_assignment=(str(market["shift"]), market["employee"]),
                            premiums=[], require_verified=False)
        return {i.get("rule_id") for i in issues}

    with _synthetic_minor_tenant() as market:
        _put_evidence(market["tenant"], market["station"], [("power_food_grinder", None)])
        assert RULE in _claim_rule_ids(market)

        _put_evidence(market["tenant"], market["station"], [("cashiering", None)])
        assert RULE not in _claim_rule_ids(market)


# --- BUG-096: duty evidence bound to the station's canonical tenant+store+station (real PG) ---
#
# Codex reproduced on real PG: a Barista station "18:BAR" physically at store 18, referenced by a
# draft shift at store 17, with a complete cashier evidence row CLAIMING that station belongs to
# store 17. The two independent FKs (station∈tenant, store∈tenant) both accepted it and preflight
# flipped to allowed. The fix binds the evidence to the station's canonical (tenant, station, store)
# triple (composite FK) and fails the occupation path closed on an unsupported station reference.


@contextmanager
def _synthetic_cross_store_tenant():
    """A non-NYC tenant with store 17 AND store 18, a Barista station physically at store 18, and a
    draft shift at store 17 that references that store-18 station for a 15-year-old. Yields ids.

    Rows are written as the superuser (bypassing RLS) and cleaned up afterwards. The minor is a
    Barista: the role-title list BLOCKS a Barista, so the only way to flip the verdict to allowed is
    (wrongly) via cross-store cashier evidence — which is exactly the BUG-096 exploit.
    """
    tenant = uuid4()
    start = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0) + timedelta(days=14)
    end = start + timedelta(hours=3)
    week = start.date() - timedelta(days=start.weekday())
    dob = (start.date() - timedelta(days=15 * 365 + 40))  # ~15, clear of the birthday edge
    station = "18:BAR"   # physically at store 18
    emp = 9601
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO tenants (id, slug, name, status, timezone, jurisdiction) "
                     "VALUES (%s,%s,'Synthetic','active','America/New_York','NY-STATE')", (tenant, tenant.hex))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,17),(%s,18)", (tenant, tenant))
        conn.execute("""INSERT INTO stations (tenant_id, location_id, station_id, station_type, staffed_by_role)
                        VALUES (%s,18,%s,'espresso','Barista')""", (tenant, station))
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
        conn.execute("""INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                            dob, hourly_rate, is_enrolled, food_protection_cert)
                        VALUES (%s,%s,'Barista',3,17,%s,16,false,false)""", (tenant, emp, dob))
        conn.execute("""INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement,
                            applies_age_min, applies_age_max, metric, unit, value_text,
                            effective_from, verification_status)
                        VALUES (%s,'FED-MINOR-1415-OCCUPATION','US-FED','HARD',14,15,'role_eligibility',
                            'ROLE','Register','2020-01-01','VERIFY')""", (tenant,))
        schedule = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                   VALUES (%s,17,%s,'draft',1) RETURNING schedule_id""",
                                (tenant, week)).fetchone()[0]
        # Draft shift lives at store 17 but references the store-18 station (unconstrained shift.station_id).
        shift = conn.execute("""INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, role,
                                    start_at, end_at)
                                VALUES (%s,%s,17,%s,'Barista',%s,%s) RETURNING shift_id""",
                             (tenant, schedule, station, start, end)).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
                     (tenant, shift, emp))
    try:
        yield {"tenant": tenant, "schedule": schedule, "shift": shift, "station": station,
               "employee": emp}
    finally:
        with psycopg.connect(DSN) as conn:
            for table in ("minor_duty_fact", "minor_duty_evidence", "shift_assignments", "shifts",
                          "schedules", "labor_rules", "employees", "employer_config", "stations", "stores"):
                conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM tenants WHERE id = %s", (tenant,))


# spec: F10.ac15 — BUG-096: the authorized ops role cannot provision evidence that claims a station at
# a store it does not belong to: the canonical (tenant, station, store) composite FK rejects it.
def test_db_bug096_cross_store_evidence_provisioning_rejected():
    with _synthetic_cross_store_tenant() as market:
        with psycopg.connect(DSN) as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(market["tenant"]),))
            conn.execute("SET LOCAL ROLE minor_duty_ops")
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                # Claims the store-18 station "18:BAR" belongs to store 17 — wrong-store evidence.
                conn.execute(
                    """INSERT INTO minor_duty_evidence
                           (tenant_id, location_id, station_id, complete, valid_from, provenance)
                       VALUES (%s,17,%s,true,%s,'forged-cross-store')""",
                    (market["tenant"], market["station"], date(2020, 1, 1)),
                )


# spec: F10.ac15 — BUG-096: the real publication preflight denies a minor assigned to a wrong-store
# station. Even when cross-store cashier evidence is attempted, provisioning is rejected and the
# occupation path fails closed on the unsupported station reference, so publication stays blocked.
def test_db_bug096_preflight_denies_wrong_store_station():
    from api.schedule_publish import preflight
    with _synthetic_cross_store_tenant() as market:
        # Attempt the exploit: forge complete cashier evidence claiming the store-18 station is at
        # store 17. Post-fix the composite FK rejects it (provisioning cannot create the mismatch).
        with psycopg.connect(DSN) as conn:
            try:
                evidence_id, = conn.execute(
                    """INSERT INTO minor_duty_evidence
                           (tenant_id, location_id, station_id, complete, valid_from, provenance)
                       VALUES (%s,17,%s,true,%s,'forged-cross-store') RETURNING evidence_id""",
                    (market["tenant"], market["station"], date(2020, 1, 1)),
                ).fetchone()
                conn.execute(
                    "INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code) VALUES (%s,%s,'cashiering')",
                    (market["tenant"], evidence_id),
                )
                forged = True
            except psycopg.errors.ForeignKeyViolation:
                conn.rollback()
                forged = False
        # Whether or not the mismatched row could be written, publication must stay denied: the
        # store-17 shift references a store-18 station, which the occupation rule rejects fail-closed.
        with tenant_session(DSN, role="app_rw", tenant_id=str(market["tenant"])) as conn:
            result = preflight(conn, str(market["tenant"]), market["schedule"])
        assert forged is False, "composite FK should reject wrong-store evidence provisioning"
        assert result["can_publish"] is False
        assert RULE in {i.get("rule_id") for i in result["issues"]}


# spec: F10.ac15 — BUG-096: a legitimate same-store Barista assignment with complete permitted evidence
# at the station's CANONICAL store still broadens to PASS (the fix does not block valid cases).
def test_db_bug096_same_store_legitimate_positive():
    pair = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]
    with _session() as conn:
        _seed_test_catalog(conn)
        _seed_evidence(conn, pair, station=STATION, location_id=5)
        assert _result_for(conn, MINOR_BARISTA, "Barista", STATION).result == "PASS"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
