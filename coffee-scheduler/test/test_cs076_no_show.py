"""Rollback-only CS-076 checks for a disposable PostgreSQL database on migration 0035."""

import os
import sys
import unittest
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

from api.attendance import AttendanceError
from api.no_show import configured_grace_minutes, evaluate, list_cover_requests

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
START = datetime(2027, 4, 5, 14, tzinfo=UTC)
DEADLINE = START + timedelta(minutes=15)
NOW = DEADLINE + timedelta(seconds=1)
SIGNATURE = "public.audit_shift_cover_request()"


class NoShowInputTests(unittest.TestCase):
    # spec: F73.ac10
    def test_configured_grace_defaults_to_15_and_accepts_zero(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configured_grace_minutes(), 15)
        with patch.dict(os.environ, {"NO_SHOW_GRACE_MINUTES": "0"}):
            self.assertEqual(configured_grace_minutes(), 0)

    # spec: F73.ac13
    def test_invalid_configuration_and_evaluation_inputs_fail_closed(self):
        for grace in ("-1", "2.5", "", str(2**31)):
            with (
                self.subTest(grace=grace),
                patch.dict(os.environ, {"NO_SHOW_GRACE_MINUTES": grace}),
                self.assertRaises(AttendanceError) as error,
            ):
                configured_grace_minutes()
            self.assertEqual(error.exception.status, 503)
        conn = Mock()
        for now, grace in ((NOW.replace(tzinfo=None), 15), (NOW, True), (NOW, -1)):
            with self.subTest(now=now, grace=grace), self.assertRaises(ValueError):
                evaluate(conn, now, grace)
        self.assertEqual(conn.mock_calls, [])


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class NoShowDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, self.schedule = self.seed()

    def seed(self):
        self.conn.execute("RESET ROLE")
        tenant = uuid4()
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, timezone) "
            "VALUES (%s, %s, 'No-show test', 'active', 'America/New_York')",
            (tenant, f"no-show-{tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
        for employee in (11, 12):
            self.conn.execute("""
                INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                    hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, first_name)
                VALUES (%s, %s, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, 'Test')
            """, (tenant, employee))
        schedule = self.conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 1, %s, 'published') RETURNING schedule_id
        """, (tenant, START.date())).fetchone()[0]
        return tenant, schedule

    def shift(self, *employees, start=START, deleted=False, schedule=None):
        shift = self.conn.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role, deleted_at)
            VALUES (%s, %s, 1, %s, %s, 'Barista', CASE WHEN %s THEN now() END)
            RETURNING shift_id
        """, (self.tenant, schedule or self.schedule, start, start + timedelta(hours=8), deleted)).fetchone()[0]
        for employee in employees:
            self.conn.execute("""
                INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, %s)
            """, (self.tenant, shift, employee))
        return shift

    def clock_in(self, shift, employee, timestamp):
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, shift_id, employee_id, kind, punched_at, created_at)
            VALUES (%s, %s, %s, 'clock_in', %s, %s)
        """, (self.tenant, shift, employee, timestamp, timestamp))

    def as_role(self, role, employee_id=None, tenant=None):
        from data_access.session import open_session_context

        self.conn.execute("RESET ROLE")
        open_session_context(self.conn, role=role, tenant_id=tenant or self.tenant, employee_id=employee_id)

    # spec: F73.ac10
    def test_strict_grace_and_zero_grace(self):
        absent = self.shift(11)
        zero = self.shift(12, start=NOW)
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, DEADLINE), {"detected": 0, "resolved": 0})
        self.assertEqual(evaluate(self.conn, NOW), {"detected": 1, "resolved": 0})
        self.assertEqual(evaluate(self.conn, NOW, 0), {"detected": 0, "resolved": 0})
        self.assertEqual(evaluate(self.conn, NOW + timedelta(seconds=1), 0), {"detected": 1, "resolved": 0})
        self.as_role("app_ro")
        requests = {row["shift_id"]: row for row in list_cover_requests(self.conn)["requests"]}
        self.assertEqual(set(requests), {absent, zero})
        self.assertEqual(requests[absent]["detected_at"], NOW)
        self.assertEqual(requests[absent]["status"], "open")

    # spec: F73.ac10
    def test_deleted_shifts_and_assignments_and_superseded_schedules_are_excluded(self):
        self.shift(11, deleted=True)
        obsolete = self.conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 1, %s, 'superseded') RETURNING schedule_id
        """, (self.tenant, START.date())).fetchone()[0]
        self.shift(11, schedule=obsolete)
        unassigned = self.shift(12)
        self.conn.execute("""
            UPDATE shift_assignments SET deleted_at = now() WHERE tenant_id = %s AND shift_id = %s
        """, (self.tenant, unassigned))
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, NOW), {"detected": 0, "resolved": 0})

    # spec: F73.ac14 — a decided leave belongs to its employee and local shift-start day.
    def test_approved_time_off_never_emits_a_new_cover_request(self):
        local_start = datetime(2027, 4, 5, 2, tzinfo=UTC)
        shift = self.shift(11, 12, start=local_start)
        self.conn.execute("""
            INSERT INTO time_off_requests (tenant_id, employee_id, start_date, end_date, reason,
                                           status, decided_by, decided_at)
            VALUES (%s, 11, '2027-04-04', '2027-04-04', 'private reason', 'approved', %s, %s)
        """, (self.tenant, uuid4(), local_start - timedelta(seconds=1)))
        self.as_role("app_rw")
        as_of = local_start + timedelta(minutes=16)
        self.assertEqual(evaluate(self.conn, as_of), {"detected": 1, "resolved": 0})
        request, = list_cover_requests(self.conn)["requests"]
        self.assertEqual((request["shift_id"], request["employee_id"]), (shift, 12))
        self.assertNotIn("private reason", str(request))

    # spec: F73.ac14 — pending leave and an approval after the as-of instant cannot suppress detection.
    def test_future_approval_and_pending_requests_do_not_mask_missing_clock_in(self):
        self.shift(11, 12)
        self.conn.execute("""
            INSERT INTO time_off_requests (tenant_id, employee_id, start_date, end_date, status, decided_by, decided_at)
            VALUES (%s, 11, %s, %s, 'approved', %s, %s),
                   (%s, 12, %s, %s, 'requested', NULL, NULL)
        """, (self.tenant, START.date(), START.date(), uuid4(), NOW + timedelta(seconds=1),
              self.tenant, START.date(), START.date()))
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, NOW), {"detected": 2, "resolved": 0})

    # spec: F73.ac11
    def test_repeated_evaluation_emits_once_per_assignment(self):
        shift = self.shift(11, 12)
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, NOW), {"detected": 2, "resolved": 0})
        self.assertEqual(evaluate(self.conn, NOW + timedelta(minutes=1)), {"detected": 0, "resolved": 0})
        requests = list_cover_requests(self.conn)["requests"]
        self.assertCountEqual([(row["shift_id"], row["employee_id"]) for row in requests], [(shift, 11), (shift, 12)])

    # spec: F73.ac12
    # spec: F73.ac13
    def test_on_time_boundary_and_late_clock_in_with_audit(self):
        worked = self.shift(11, 12)
        missed = self.shift(11)
        self.clock_in(worked, 11, START)
        self.clock_in(worked, 12, DEADLINE)
        self.clock_in(None, 11, START)
        self.clock_in(missed, 12, START)
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, NOW), {"detected": 1, "resolved": 0})
        after = NOW + timedelta(minutes=1)
        self.clock_in(missed, 11, after)
        self.assertEqual(evaluate(self.conn, after), {"detected": 0, "resolved": 1})
        self.assertEqual(evaluate(self.conn, after + timedelta(minutes=1)), {"detected": 0, "resolved": 0})
        request, = list_cover_requests(self.conn)["requests"]
        self.assertEqual(request["shift_id"], missed)
        self.assertEqual((request["status"], request["resolution"]), ("resolved", "late_clock_in"))
        self.assertEqual((request["detected_at"], request["resolved_at"]), (NOW, after))
        self.conn.execute("RESET ROLE")
        audits = self.conn.execute("""
            SELECT action, after->>'resolution', actor_type, at FROM audit_log
            WHERE tenant_id = %s AND target_id = %s ORDER BY id
        """, (self.tenant, request["id"])).fetchall()
        self.assertEqual(audits, [
            ("no_show.detected", None, "system", NOW),
            ("no_show.resolved", "late_clock_in", "system", after),
        ])

    # spec: F73.ac13
    def test_rls_and_audit_privileges(self):
        shift = self.shift(11)
        other_tenant, _ = self.seed()
        self.as_role("app_rw")
        self.assertEqual(evaluate(self.conn, NOW)["detected"], 1)
        self.as_role("app_ro")
        request, = list_cover_requests(self.conn)["requests"]
        self.as_role("app_rw", tenant=other_tenant)
        self.assertEqual(evaluate(self.conn, NOW)["detected"], 0)
        self.assertEqual(list_cover_requests(self.conn)["requests"], [])
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("""
                INSERT INTO shift_cover_requests (tenant_id, shift_id, employee_id, detected_at)
                VALUES (%s, %s, 12, %s)
            """, (self.tenant, shift, NOW))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("INSERT INTO audit_log (actor_type, action) VALUES ('system', 'no_show.detected')")
        self.as_role("app_employee", employee_id=11)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("SELECT * FROM shift_cover_requests WHERE id = %s", (request["id"],))


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class NoShowMigrationTests(unittest.TestCase):
    # spec: F73.ac13
    def test_round_trip_restores_security_and_audit_trigger(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, text

        migration = import_module("db.migrations.versions.0035_cs076_no_show")
        callout = import_module("db.migrations.versions.0053_cs018b_callout_intake")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            try:
                callout.downgrade()
                migration.downgrade()
                result = conn.execute(text("""
                    SELECT to_regclass('public.shift_cover_requests'), to_regprocedure(:signature)
                """), {"signature": SIGNATURE}).one()
                self.assertEqual(tuple(result), (None, None))
                migration.upgrade()
                result = conn.execute(text("""
                    SELECT relrowsecurity, relforcerowsecurity,
                           has_table_privilege('app_rw', oid, 'INSERT'),
                           has_table_privilege('app_ro', oid, 'SELECT'),
                           has_table_privilege('app_ro', oid, 'UPDATE'),
                           has_table_privilege('app_employee', oid, 'SELECT')
                    FROM pg_class WHERE oid = 'public.shift_cover_requests'::regclass
                """)).one()
                self.assertEqual(tuple(result), (True, True, True, True, False, False))
                result = conn.execute(text("""
                    SELECT p.prosecdef, has_function_privilege('app_rw', p.oid, 'EXECUTE')
                    FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                    WHERE t.tgrelid = 'public.shift_cover_requests'::regclass
                      AND p.oid = to_regprocedure(:signature)
                """), {"signature": SIGNATURE}).one()
                self.assertEqual(tuple(result), (True, False))
                callout.upgrade()
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
