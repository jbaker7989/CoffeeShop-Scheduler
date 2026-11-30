"""CS-074 time-off integration checks. Requires a disposable, upgraded PostgreSQL DATABASE_URL.

Fixtures run inside a single rollback-only transaction; role scope is switched with SET ROLE /
RESET ROLE (the seeding superuser bypasses RLS, app_employee/app_rw are subject to it).
"""

import os
import sys
import unittest
from contextlib import nullcontext
from datetime import date
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import psycopg
except ImportError:
    psycopg = None

from api.time_off import TimeOffError, cancel_own, create_request, decide, list_own  # noqa: E402

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
A, B = date(2027, 4, 5), date(2027, 4, 9)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class TimeOffDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant = self.seed_tenant()
        self.actor = uuid4()

    def seed_tenant(self):
        tenant = uuid4()
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, timezone) "
            "VALUES (%s, %s, 'TO test', 'active', 'America/New_York')",
            (tenant, f"to-{tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
        for emp in (11, 12):
            self.conn.execute("""
                INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                    hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled)
                VALUES (%s,%s,'Barista',3,1,20,'open',0,40,'1990-01-01',false)
            """, (tenant, emp))
        return tenant

    def as_employee(self, employee_id):
        self.conn.execute("RESET ROLE")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(self.tenant),))
        self.conn.execute("SELECT set_config('app.employee_id', %s, false)", (str(employee_id),))
        self.conn.execute("SET ROLE app_employee")

    def as_manager(self):
        self.conn.execute("RESET ROLE")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(self.tenant),))
        self.conn.execute("SET ROLE app_rw")

    def seed_published_shift(self, employee_id, day):
        self.conn.execute("RESET ROLE")
        sched = self.conn.execute(
            "INSERT INTO schedules (tenant_id, location_id, week_start, status) "
            "VALUES (%s,1,%s,'published') RETURNING schedule_id", (self.tenant, day),
        ).fetchone()[0]
        shift = self.conn.execute(
            "INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role) "
            "VALUES (%s,%s,1, (%s::date + time '09:00') AT TIME ZONE 'America/New_York', "
            "(%s::date + time '17:00') AT TIME ZONE 'America/New_York','Barista') RETURNING shift_id",
            (self.tenant, sched, day, day),
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
            (self.tenant, shift, employee_id),
        )
        return shift

    # spec: F72.ac9 — an employee files, lists and cancels only their own requests.
    def test_employee_self_scope_crud(self):
        self.as_employee(11)
        created = create_request(self.conn, 11, A, B, "vacation")
        self.assertEqual(created["status"], "requested")
        self.assertEqual([r["id"] for r in list_own(self.conn, 11)], [created["id"]])
        # Employee 12 sees none of employee 11's requests (RLS self-scope).
        self.as_employee(12)
        self.assertEqual(list_own(self.conn, 12), [])
        self.as_employee(11)
        cancelled = cancel_own(self.conn, 11, created["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    # spec: BUG-080.ac1
    def test_employee_update_privilege_cannot_be_used_to_approve_own_request(self):
        self.as_employee(11)
        request = create_request(self.conn, 11, A, B, None)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute(
                """
                UPDATE time_off_requests
                SET status = 'approved', decided_at = now(), decided_by = %s
                WHERE id = %s
                """,
                (self.actor, request["id"]),
            )
        self.assertEqual(list_own(self.conn, 11)[0]["status"], "requested")

    # spec: BUG-080.ac3
    def test_employee_insert_requires_requested_status_and_empty_decision_fields(self):
        self.as_employee(11)
        for status, decided_by, decided_at, note in (
            ("approved", self.actor, True, None),
            ("denied", self.actor, True, None),
            ("cancelled", None, False, None),
            ("requested", self.actor, False, None),
            ("requested", None, True, None),
            ("requested", None, False, "decision"),
        ):
            with self.subTest(status=status, decided_by=decided_by, decided_at=decided_at, note=note):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction(force_rollback=True):
                    self.conn.execute(
                        """
                        INSERT INTO time_off_requests
                            (tenant_id, employee_id, start_date, end_date, status, decided_by, decided_at, decision_note)
                        VALUES (%s, 11, %s, %s, %s, %s, CASE WHEN %s THEN now() END, %s)
                        """,
                        (self.tenant, A, B, status, decided_by, decided_at, note),
                    )

        request = create_request(self.conn, 11, A, B, None)
        self.assertEqual(request["status"], "requested")
        self.as_manager()
        approved = decide(self.conn, request["id"], str(self.actor), approve=True, note="ok")
        self.assertEqual(approved["status"], "approved")

    # spec: BUG-080.ac2
    def test_cancel_and_manager_decisions_through_gateway(self):
        from api.db import GatewayDatabase

        other_tenant = self.seed_tenant()
        gateway = GatewayDatabase()
        pool = Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        self.enterContext(patch.object(gateway, "_pool_for_request", return_value=pool))

        self.as_employee(11)
        own = create_request(self.conn, 11, A, B, None)["id"]
        with self.assertRaises(TimeOffError) as caught:
            cancel_own(self.conn, 12, own)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "not_cancellable"))

        for tenant, employee in ((self.tenant, 12), (other_tenant, 11)):
            with self.subTest(tenant=tenant, employee=employee):
                with self.assertRaises(TimeOffError) as caught:
                    gateway.cancel_time_off(tenant, employee, own)
                self.assertEqual((caught.exception.status, caught.exception.code), (409, "not_cancellable"))

        cancelled = gateway.cancel_time_off(self.tenant, 11, own)
        self.assertEqual(cancelled, {"id": own, "start_date": A, "end_date": B, "status": "cancelled"})
        with self.assertRaises(TimeOffError) as caught:
            gateway.cancel_time_off(self.tenant, 11, own)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "not_cancellable"))

        for employee, approve, status in ((11, True, "approved"), (12, False, "denied")):
            with self.subTest(status=status):
                self.as_employee(employee)
                request_id = create_request(self.conn, employee, A, B, None)["id"]
                decision = gateway.decide_time_off(self.tenant, str(self.actor), request_id, approve=approve, note=None)
                self.assertEqual(decision["status"], status)
                with self.assertRaises(TimeOffError) as caught:
                    gateway.cancel_time_off(self.tenant, employee, request_id)
                self.assertEqual((caught.exception.status, caught.exception.code), (409, "not_cancellable"))
                statuses = {row["id"]: row["status"] for row in gateway.list_own_time_off(self.tenant, employee)}
                self.assertEqual(statuses[request_id], status)

    # spec: F72.ac10 — an overlapping live request is rejected, not double-counted.
    def test_overlap_is_rejected(self):
        self.as_employee(11)
        create_request(self.conn, 11, A, B, None)
        with self.assertRaises(TimeOffError) as caught:
            create_request(self.conn, 11, date(2027, 4, 7), date(2027, 4, 12), None)
        self.assertEqual(caught.exception.code, "overlap")
        # A cancelled request frees the span for a new one.
        self.as_employee(11)
        own = list_own(self.conn, 11)[0]
        cancel_own(self.conn, 11, own["id"])
        self.assertTrue(create_request(self.conn, 11, A, B, None))

    # spec: F72.ac9 — a manager approves/denies; the decision and audit are recorded.
    def test_manager_decides_and_audits(self):
        self.as_employee(11)
        req = create_request(self.conn, 11, A, B, None)
        self.as_manager()
        approved = decide(self.conn, req["id"], str(self.actor), approve=True, note="ok")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["conflicts"], [])
        self.conn.execute("RESET ROLE")
        audited = self.conn.execute(
            "SELECT action FROM audit_log WHERE target_id = %s AND action = 'time_off.approved'",
            (req["id"],),
        ).fetchone()
        self.assertIsNotNone(audited)
        # A decided request cannot be decided again.
        self.as_manager()
        with self.assertRaises(TimeOffError) as caught:
            decide(self.conn, req["id"], str(self.actor), approve=False, note=None)
        self.assertEqual(caught.exception.code, "not_pending")

    # spec: F72.ac12 — approving over a published shift reports the conflict; the shift is not dropped.
    def test_published_shift_conflict_is_reported_not_dropped(self):
        shift = self.seed_published_shift(11, date(2027, 4, 7))
        self.as_employee(11)
        req = create_request(self.conn, 11, A, B, None)
        self.as_manager()
        approved = decide(self.conn, req["id"], str(self.actor), approve=True, note=None)
        self.assertEqual(approved["status"], "approved")
        self.assertEqual([c["shift_id"] for c in approved["conflicts"]], [shift])
        # The published shift still exists (not silently deleted).
        self.conn.execute("RESET ROLE")
        still = self.conn.execute("SELECT 1 FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        self.assertIsNotNone(still)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class TimeOffCancellationMigrationTests(unittest.TestCase):
    # spec: BUG-080.ac2
    # spec: BUG-080.ac3
    def test_round_trip_restores_the_privilege_boundary(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, text

        migration = import_module("db.migrations.versions.0033_bug080_time_off_cancel")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            try:
                for step in (None, migration.downgrade, migration.upgrade):
                    if step is not None:
                        step()
                    upgraded = step is not migration.downgrade
                    self.assertEqual((True, True, not upgraded, True, True, True), tuple(conn.execute(text("""
                        SELECT has_table_privilege('app_employee', oid, 'SELECT'),
                               has_table_privilege('app_employee', oid, 'INSERT'),
                               has_table_privilege('app_employee', oid, 'UPDATE'),
                               has_table_privilege('app_rw', oid, 'UPDATE'),
                               relrowsecurity, relforcerowsecurity
                        FROM pg_class WHERE oid = 'public.time_off_requests'::regclass
                    """)).one()))
                    function = conn.execute(text("""
                        SELECT prosecdef, proconfig, has_function_privilege('app_employee', oid, 'EXECUTE'),
                               NOT EXISTS (
                                   SELECT 1 FROM aclexplode(COALESCE(proacl, acldefault('f', proowner)))
                                   WHERE grantee = 0 AND privilege_type = 'EXECUTE'
                               )
                        FROM pg_proc WHERE oid = to_regprocedure('public.employee_cancel_time_off(uuid)')
                    """)).one_or_none()
                    if upgraded:
                        self.assertEqual((True, ["search_path=pg_catalog, public"], True, True), tuple(function))
                    else:
                        self.assertIsNone(function)
                    policy = conn.execute(text("""
                        SELECT permissive, cmd, roles = ARRAY['app_employee']::name[]
                        FROM pg_policies
                        WHERE schemaname = 'public' AND tablename = 'time_off_requests'
                          AND policyname = 'employee_insert_requested'
                    """)).one_or_none()
                    self.assertEqual(("RESTRICTIVE", "INSERT", True) if upgraded else None, policy)
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
