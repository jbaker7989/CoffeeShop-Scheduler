"""CS-021j — the approved equipment classification catalog on real PostgreSQL.

Exercises migration 0057 (constraints, exclusion, grants, the close-only update guard, RLS) and the
real `load_scoped_snapshot` read path against the canonical maven-demo seed, inside rollback-scoped
transactions so nothing is committed. Catalog rows here are SYNTHETIC test fixtures; the migration
seeds none and the rule stays VERIFY (see docs/sdd-cs021j.md).

Gated on a disposable DATABASE_URL (never a shared/production DB). Run with a pg16 migrated to head
and seeded by scripts/etl_excel_to_postgres.py:
    DATABASE_URL=... python3 -m pytest test/test_cs021j_equipment_catalog_db.py -q
"""

import os
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coffee-scheduler"))

from compliance.engine import Proposal, evaluate, load_scoped_snapshot  # noqa: E402

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")

TENANT = "00000000-0000-0000-0000-000000000001"
OTHER_TENANT = "ffffffff-0000-0000-0000-0000000000ff"
NY = ZoneInfo("America/New_York")
MINOR_BARISTA = 1001            # seeded 15-year-old whose role is Barista at location 5
STATION = "5:ESPRESSO-1"        # seeded Barista station at location 5
RULE = "FED-MINOR-1415-OCCUPATION"
TABLE = "minor_equipment_classifications"
ECFR_34 = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
           "subpart-C/section-570.34")
ECFR_33 = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
           "subpart-C/section-570.33")
GOOD = dict(
    equipment_key="automatic_coffee_machine", operation_code="operate_coffee_equipment",
    classification="PERMITTED", cfr_citation="29 CFR 570.34(i)", source_url=ECFR_34,
    approval_reference="TEST-FIXTURE-NOT-APPROVED", approved_on=date(2026, 1, 1),
    effective_from=date(2026, 1, 1), effective_to=None,
)
COLUMNS = tuple(GOOD)


@contextmanager
def _session(tenant=TENANT):
    """A rollback-scoped transaction on the disposable DB; yields the owning connection."""
    with psycopg.connect(DSN) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        try:
            yield conn
        finally:
            conn.rollback()


def _insert(conn, *, role="equipment_catalog_ops", tenant=TENANT, **overrides):
    """Insert one catalog row as ``role`` and drop back to the owner; returns the classification_id."""
    row = {**GOOD, **overrides}
    conn.execute(f"SET LOCAL ROLE {role}")
    # On failure the caller's savepoint rollback also reverts the SET LOCAL ROLE.
    cid, = conn.execute(
        f"INSERT INTO {TABLE} (tenant_id, {', '.join(COLUMNS)}) "
        f"VALUES (%s, {', '.join(['%s'] * len(COLUMNS))}) RETURNING classification_id",
        (tenant, *(row[c] for c in COLUMNS)),
    ).fetchone()
    conn.execute("RESET ROLE")
    return cid


def _rejected(conn, error, **overrides):
    with pytest.raises(error):
        with conn.transaction():
            _insert(conn, **overrides)


def _seed_evidence(conn, duties):
    conn.execute("SET LOCAL ROLE minor_duty_ops")
    evidence_id, = conn.execute(
        """INSERT INTO minor_duty_evidence
               (tenant_id, location_id, station_id, complete, valid_from, provenance)
           VALUES (%s,5,%s,true,%s,'cs021j-synthetic') RETURNING evidence_id""",
        (TENANT, STATION, date(2026, 1, 1)),
    ).fetchone()
    for duty_code, device_class in duties:
        conn.execute(
            "INSERT INTO minor_duty_fact (tenant_id, evidence_id, duty_code, device_class) VALUES (%s,%s,%s,%s)",
            (TENANT, evidence_id, duty_code, device_class),
        )
    conn.execute("RESET ROLE")


def _minor_result(conn, day=date(2026, 11, 18)):
    conn.execute("SET LOCAL ROLE app_rw")
    start = datetime(day.year, day.month, day.day, 10, 0, tzinfo=NY)
    proposal = Proposal(
        tenant_id=TENANT, location_id=5, employee_id=MINOR_BARISTA, role="Barista",
        start_at=start, end_at=start + timedelta(hours=4), breaks=[],
        week_start=day - timedelta(days=day.weekday()), week_shifts=[], week_complete=True,
        crew=None, crew_complete=False, assignment_stations=(STATION,),
    )
    snapshot = load_scoped_snapshot(conn, proposal)
    snapshot = replace(snapshot, rules=tuple(r for r in snapshot.rules if r.rule_id == RULE))
    rows = [r for r in evaluate(proposal, snapshot=snapshot).results if r.rule_id == RULE]
    conn.execute("RESET ROLE")
    assert len(rows) == 1, rows
    return rows[0], snapshot


COFFEE = [("cashiering", None), ("operate_coffee_equipment", "automatic_coffee_machine")]


# --- F19.ac34: constraints ---

# spec: F19.ac34 — a well-formed approved record is accepted with its provenance stored.
def test_db_valid_record_accepted():
    with _session() as conn:
        _insert(conn)
        row = conn.execute(f"SELECT classification, cfr_citation, source_url, approval_reference FROM {TABLE}"
                           " WHERE tenant_id = %s", (TENANT,)).fetchone()
        assert row == ("PERMITTED", "29 CFR 570.34(i)", ECFR_34, "TEST-FIXTURE-NOT-APPROVED")


# spec: F19.ac34 — invalid class, class/citation mismatch, missing provenance and malformed keys are rejected.
def test_db_check_constraints_reject_malformed_records():
    cases = {
        "class": dict(classification="ALLOWED"),
        "permitted_with_570_33": dict(cfr_citation="29 CFR 570.33(e)"),
        "restricted_with_570_34": dict(classification="RESTRICTED"),
        "citation_shape": dict(cfr_citation="570.34(i)"),
        "blank_approval": dict(approval_reference="  "),
        "padded_approval": dict(approval_reference=" A-1 "),
        "http_source": dict(source_url=ECFR_34.replace("https://", "http://")),
        "untrusted_host": dict(source_url="https://example.com/570.34"),
        "lookalike_host": dict(source_url="https://www.ecfr.gov.evil.example/570.34"),
        "key_case": dict(equipment_key="Automatic_Coffee_Machine"),
        "key_space": dict(equipment_key=" automatic_coffee_machine"),
        "key_hyphen": dict(equipment_key="automatic-coffee-machine"),
        "operation_shape": dict(operation_code="Operate Coffee"),
        "reversed_dates": dict(effective_to=date(2025, 12, 31)),
        "empty_period": dict(effective_to=date(2026, 1, 1)),
        "infinite_start": dict(effective_from="-infinity"),
    }
    with _session() as conn:
        for change in cases.values():
            _rejected(conn, psycopg.errors.CheckViolation, **change)


# spec: F19.ac34 — whitespace-only or padded approval references are rejected for every ASCII
# whitespace character, not just spaces (btrim alone trims only spaces).
def test_db_whitespace_approval_rejected():
    blanks = ("\t", "\n", "\r\n", " \t\n ", "\x0b", "\x0c", "A-1\n", "\tA-1", "A-1\r", "")
    with _session() as conn:
        for approval in blanks:
            _rejected(conn, psycopg.errors.CheckViolation, approval_reference=approval)
        _insert(conn, approval_reference="A" * 120)


# spec: F19.ac34 — dates outside the Python/PostgreSQL round-trip range are rejected at write time,
# so loading the snapshot can never raise DataError on an unrepresentable date.
def test_db_out_of_range_dates_rejected():
    cases = (
        dict(effective_to="10000-01-01"),
        dict(effective_to="99999-12-31"),
        dict(effective_to="infinity"),
        dict(effective_from="0001-12-31 BC", effective_to="2026-06-01"),
        dict(approved_on="10000-01-01"),
        dict(approved_on="0001-12-31 BC"),
    )
    with _session() as conn:
        for change in cases:
            _rejected(conn, psycopg.errors.CheckViolation, **change)
        _insert(conn, effective_to=date(9999, 12, 31))
        row, snapshot = _minor_result(conn)
        assert [r.effective_to for r in snapshot.equipment_catalog] == [date(9999, 12, 31)]


# spec: F19.ac34 — only the reviewed equipment paragraphs are accepted: §570.34(i) for PERMITTED and
# §570.33(e) for RESTRICTED; a broad unrelated exception such as §570.34(a) office work is rejected.
def test_db_unrelated_paragraphs_rejected():
    with _session() as conn:
        for citation in ("29 CFR 570.34(a)", "29 CFR 570.34(c)", "29 CFR 570.34(g)", "29 CFR 570.34(h)"):
            _rejected(conn, psycopg.errors.CheckViolation, cfr_citation=citation)
        for citation in ("29 CFR 570.33(a)", "29 CFR 570.33(c)", "29 CFR 570.33(h)"):
            _rejected(conn, psycopg.errors.CheckViolation, equipment_key="food_processor",
                      operation_code="power_food_grinder", classification="RESTRICTED",
                      cfr_citation=citation, source_url=ECFR_33)
        _insert(conn, equipment_key="food_processor", operation_code="power_food_grinder",
                classification="RESTRICTED", cfr_citation="29 CFR 570.33(e)", source_url=ECFR_33)


# spec: F19.ac34 — required provenance columns cannot be NULL.
def test_db_missing_provenance_rejected():
    with _session() as conn:
        for column in ("cfr_citation", "source_url", "approval_reference", "approved_on",
                       "classification", "operation_code", "equipment_key", "effective_from"):
            _rejected(conn, psycopg.errors.NotNullViolation, **{column: None})


# spec: F19.ac34 — overlapping effective periods for one tenant and key are rejected; adjacent ones are not.
def test_db_overlap_rejected_adjacent_allowed():
    with _session() as conn:
        _insert(conn, effective_from=date(2026, 1, 1), effective_to=date(2026, 6, 1))
        _rejected(conn, psycopg.errors.ExclusionViolation, effective_from=date(2026, 5, 31))
        _rejected(conn, psycopg.errors.ExclusionViolation, effective_from=date(2025, 1, 1),
                  effective_to=date(2026, 1, 2))
        _insert(conn, effective_from=date(2026, 6, 1))  # [) boundary: adjacent, no overlap
        _rejected(conn, psycopg.errors.ExclusionViolation, effective_from=date(2027, 1, 1),
                  classification="RESTRICTED", cfr_citation="29 CFR 570.33(e)", source_url=ECFR_33)
        _insert(conn, equipment_key="coffee_grinder_automatic")  # another key may overlap


# --- F19.ac35: write authority ---

# spec: F19.ac35 — app_ro and app_rw cannot insert, update, delete or truncate, even with a tenant context.
def test_db_app_roles_cannot_write():
    with _session() as conn:
        _insert(conn)
        for role in ("app_ro", "app_rw"):
            for statement in (
                f"INSERT INTO {TABLE} (tenant_id, {', '.join(COLUMNS)}) SELECT tenant_id, "
                f"'coffee_grinder_automatic', {', '.join(COLUMNS[1:])} FROM {TABLE}",
                f"UPDATE {TABLE} SET classification = 'RESTRICTED'",
                f"UPDATE {TABLE} SET effective_to = '2026-06-01'",
                f"DELETE FROM {TABLE}",
                f"TRUNCATE {TABLE}",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with conn.transaction():
                        conn.execute(f"SET LOCAL ROLE {role}")
                        conn.execute(statement)
            conn.execute("RESET ROLE")


# spec: F19.ac35 — the duty-evidence provisioning role cannot write or read the catalog.
def test_db_minor_duty_ops_has_no_catalog_access():
    with _session() as conn:
        _rejected(conn, psycopg.errors.InsufficientPrivilege, role="minor_duty_ops")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SET LOCAL ROLE minor_duty_ops")
                conn.execute(f"SELECT count(*) FROM {TABLE}")


# spec: F19.ac35 — the catalog ops role can close an open version once and nothing else.
def test_db_ops_can_only_close_open_version():
    with _session() as conn:
        cid = _insert(conn)

        def as_ops(statement, *params):
            with conn.transaction():
                conn.execute("SET LOCAL ROLE equipment_catalog_ops")
                conn.execute(statement, params)

        for statement in (f"UPDATE {TABLE} SET classification = 'RESTRICTED'",
                          f"UPDATE {TABLE} SET approval_reference = 'X'",
                          f"UPDATE {TABLE} SET effective_from = '2025-01-01'",
                          f"DELETE FROM {TABLE}", f"TRUNCATE {TABLE}"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                as_ops(statement)
        as_ops(f"UPDATE {TABLE} SET effective_to = %s WHERE classification_id = %s", date(2026, 6, 1), cid)
        for target in (date(2026, 7, 1), None):  # neither move nor reopen a closed version
            with pytest.raises(psycopg.errors.RaiseException):
                as_ops(f"UPDATE {TABLE} SET effective_to = %s WHERE classification_id = %s", target, cid)
        conn.execute("RESET ROLE")
        assert conn.execute(f"SELECT effective_to FROM {TABLE} WHERE classification_id = %s",
                            (cid,)).fetchone()[0] == date(2026, 6, 1)


# spec: F19.ac35 — RLS: a tenant cannot write another tenant's catalog or see it.
def test_db_rls_tenant_isolation():
    with _session() as conn:
        _rejected(conn, psycopg.errors.InsufficientPrivilege, tenant=OTHER_TENANT)
        _insert(conn)
        conn.execute("SET LOCAL ROLE app_ro")
        assert conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == 1
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (OTHER_TENANT,))
        assert conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == 0


# --- F19.ac32/ac33: the real read path ---

# spec: F19.ac32 — real PG: with no catalog record the coffee device is unknown and the Barista is denied.
def test_db_uncatalogued_device_denies():
    with _session() as conn:
        _seed_evidence(conn, COFFEE)
        row, snapshot = _minor_result(conn)
        assert snapshot.equipment_catalog == ()
        assert row.result == "FAIL"


# spec: F19.ac32 — real PG: an approved in-force record clears the device; the rule stays VERIFY.
def test_db_approved_record_clears_device():
    with _session() as conn:
        _seed_evidence(conn, COFFEE)
        _insert(conn)
        row, snapshot = _minor_result(conn)
        assert [r.approval_reference for r in snapshot.equipment_catalog] == ["TEST-FIXTURE-NOT-APPROVED"]
        assert row.result == "PASS"
        assert row.verification_status == "VERIFY"


# spec: F19.ac32 — real PG: a closed version no longer clears the device after its end date.
def test_db_closed_version_stops_applying():
    with _session() as conn:
        _seed_evidence(conn, COFFEE)
        _insert(conn, effective_to=date(2026, 11, 18))
        assert _minor_result(conn, date(2026, 11, 17))[0].result == "PASS"
        assert _minor_result(conn, date(2026, 11, 18))[0].result == "FAIL"


# spec: F19.ac33 — real PG: another tenant's approval never reaches this tenant's snapshot.
def test_db_other_tenant_catalog_not_loaded():
    with _session() as conn:
        _seed_evidence(conn, COFFEE)
        conn.execute("INSERT INTO tenants (id, slug, name, status, timezone, jurisdiction) "
                     "VALUES (%s,'cs021j-other','Synthetic','active','America/New_York','NY-STATE') "
                     "ON CONFLICT (id) DO NOTHING", (OTHER_TENANT,))
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (OTHER_TENANT,))
        _insert(conn, tenant=OTHER_TENANT)
        assert conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == 1
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT,))
        row, snapshot = _minor_result(conn)
        assert snapshot.equipment_catalog == ()
        assert row.result == "FAIL"


# --- Codex independent-validation regressions: control characters in source URLs ---

CONTROL_URLS = (
    ECFR_34 + "\x1f",
    ECFR_34.replace("/part-570/", "/part-570/\x1f"),
    "\x01" + ECFR_34,
    ECFR_34 + "\x7f",
    ECFR_34 + "\x1b[0m",
    ECFR_34 + "\x85",
    ECFR_34.replace("/part-570/", "/part-570/\t"),
    ECFR_34.replace("/part-570/", "/part 570/"),
    "https://www.ecfr.gov",
    "https://user@www.ecfr.gov/x",
    "https://www.ecfr.gov:443/x",
    ECFR_34.replace("https://", "HTTPS://"),
)


# spec: F19.ac34 — the write boundary rejects a source URL with control characters (C0, DEL, C1),
# embedded whitespace, no path, userinfo, a port or a non-canonical scheme.
def test_db_control_character_source_url_rejected():
    with _session() as conn:
        for url in CONTROL_URLS:
            _rejected(conn, psycopg.errors.CheckViolation, source_url=url)
        _insert(conn)


# spec: F19.ac29/ac34 — a stored U+001F URL that reaches the table by another path (the CHECK dropped
# inside this rolled-back transaction) loads through the real snapshot loader and still denies.
def test_db_stored_control_character_url_denies_through_loader():
    with _session() as conn:
        _seed_evidence(conn, COFFEE)
        conn.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT minor_equipment_source_url_wellformed")
        _insert(conn, source_url=ECFR_34 + "\x1f")
        row, snapshot = _minor_result(conn)
        assert [r.source_url for r in snapshot.equipment_catalog] == [ECFR_34 + "\x1f"]
        assert row.result == "FAIL"
        from compliance.equipment_catalog import resolve_equipment
        got = resolve_equipment(snapshot.equipment_catalog, "automatic_coffee_machine", date(2026, 11, 18))
        assert (got.status, got.reason) == ("UNKNOWN", "malformed_record")


# --- F19.ac36: migration ---

# spec: F19.ac36 — the migration seeds no classifications.
def test_db_migration_seeds_nothing():
    with psycopg.connect(DSN) as conn:
        assert conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == 0


# spec: F19.ac36 — downgrade refuses with records, and an empty catalog round-trips cleanly.
def test_db_migration_round_trip():
    migration = import_module("db.migrations.versions.0057_cs021j_equipment_catalog")
    with psycopg.connect(DSN) as conn:
        exists = "SELECT to_regclass('public.minor_equipment_classifications') IS NOT NULL"
        role = "SELECT count(*) FROM pg_roles WHERE rolname = 'equipment_catalog_ops'"
        with conn.transaction(force_rollback=True), patch.object(migration.op, "execute", conn.execute):
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT,))
            with pytest.raises(psycopg.errors.RaiseException):
                with conn.transaction():
                    _insert(conn)
                    migration.downgrade()
            migration.downgrade()
            assert conn.execute(exists).fetchone()[0] is False
            assert conn.execute(role).fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM minor_duty_evidence").fetchone() is not None
            migration.upgrade()
            assert conn.execute(exists).fetchone()[0] is True
            assert conn.execute(role).fetchone()[0] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
