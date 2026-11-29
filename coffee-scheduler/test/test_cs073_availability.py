"""CS-073 integration checks. Requires a disposable, upgraded PostgreSQL DATABASE_URL.

Fixtures and the DDL round-trip are confined to rollback-only transactions.
"""

import os
import unittest
from contextlib import nullcontext
from datetime import date
from importlib import import_module
from unittest.mock import Mock
from uuid import uuid4

try:
    import psycopg
    from psycopg import errors
except ImportError:
    psycopg = None

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
JAN = date(2027, 1, 1)
FEB = date(2027, 2, 1)
MAR = date(2027, 3, 1)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class AvailabilityDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenants = (uuid4(), uuid4())
        for tenant in self.tenants:
            self.conn.execute(
                "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'Availability test', 'active')",
                (tenant, f"availability-{tenant.hex}"),
            )
            self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,1)", (tenant,))
            for employee in (11, 12):
                self.conn.execute("""
                    INSERT INTO employees
                        (tenant_id, employee_id, role, skill_level, home_location_id, hourly_rate,
                         availability_persona, min_hours_week, max_hours_week, dob, is_enrolled)
                    VALUES (%s,%s,'Barista',3,1,20,'open',0,40,'1990-01-01',false)
                """, (tenant, employee))

    def insert_window(self, tenant, employee, *, day=0, start=480, end=720, valid_from=JAN, valid_to=None):
        return self.conn.execute(
            """
            INSERT INTO employee_availability
                (tenant_id, employee_id, day_of_week, start_minute, end_minute, effective_from, effective_to)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            """,
            (tenant, employee, day, start, end, valid_from, valid_to),
        )

    # spec: F72.ac1 — reads, updates and span removal are self-scoped.
    def test_employee_self_scope(self):
        from data_access.session import open_session_context

        tenant, other_tenant = self.tenants
        for scope, employee in ((tenant, 11), (tenant, 12), (other_tenant, 11)):
            self.insert_window(scope, employee)
        open_session_context(self.conn, role="app_employee", tenant_id=tenant, employee_id=11)
        self.assertEqual([(tenant, 11)], self.conn.execute(
            "SELECT tenant_id, employee_id FROM employee_availability",
        ).fetchall())
        self.assertEqual(1, self.conn.execute("UPDATE employee_availability SET is_available=false").rowcount)
        for scope, employee in ((tenant, 12), (other_tenant, 11)):
            with self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
                self.insert_window(scope, employee, day=1)
        with self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("UPDATE employee_availability SET employee_id=12")
        with self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("DELETE FROM employee_availability")
        removed = self.conn.execute(
            "SELECT tenant_id, employee_id FROM employee_remove_availability(%s, NULL)", (JAN,),
        ).fetchall()
        self.assertEqual([(tenant, 11)], removed)
        self.assertEqual(1, self.insert_window(tenant, 11).rowcount)

        for role in ("app_ro", "app_rw"):
            open_session_context(self.conn, role=role, tenant_id=tenant)
            self.assertEqual([(tenant, 11), (tenant, 12)], self.conn.execute(
                "SELECT tenant_id, employee_id FROM employee_availability ORDER BY employee_id",
            ).fetchall())

    # spec: F72.ac1 — absent employee scope denies reads, writes and deletion.
    def test_missing_scope_denies_access(self):
        tenant = self.tenants[0]
        self.insert_window(tenant, 11)
        self.conn.execute("SET LOCAL ROLE app_employee")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
        self.conn.execute("SELECT set_config('app.employee_id', '', true)")
        self.assertEqual((0,), self.conn.execute("SELECT count(*) FROM employee_availability").fetchone())
        self.assertEqual((0,), self.conn.execute(
            "SELECT count(*) FROM employee_remove_availability(%s, NULL)", (JAN,),
        ).fetchone())
        with self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
            self.insert_window(tenant, 11, day=1)

    # spec: F72.ac2 — bounds and overlap are enforced by PostgreSQL.
    def test_database_checks(self):
        tenant = self.tenants[0]
        self.insert_window(tenant, 11, valid_to=FEB)
        for kwargs in ({"day": 7}, {"start": -1}, {"end": 1441}, {"end": 480}, {"valid_to": JAN}):
            with self.subTest(kwargs=kwargs), self.assertRaises(errors.CheckViolation), self.conn.transaction():
                self.insert_window(tenant, 11, **kwargs)
        with self.assertRaises(errors.ExclusionViolation), self.conn.transaction():
            self.insert_window(tenant, 11, start=719, end=780)
        self.insert_window(tenant, 11, start=720, end=1440)
        self.insert_window(tenant, 11, valid_from=FEB)

    # spec: F72.ac5 — replacement of a bounded span preserves the dates before and after it.
    def test_effective_replacement_and_solver_reads(self):
        from agents.scheduler.inputs import load_employees
        from api.availability import AvailabilityQuery, AvailabilityReplacement
        from api.db import GatewayDatabase
        from data_access.session import open_session_context

        tenant = self.tenants[0]
        self.insert_window(tenant, 11)
        database = GatewayDatabase()
        pool = Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        database._pool_for_request = Mock(return_value=pool)
        replacement = AvailabilityReplacement(effective_from=FEB, effective_to=MAR, windows=[
            {"day_of_week": 0, "start_minute": 540, "end_minute": 600},
        ])
        self.assertEqual(540, database.replace_employee_availability(str(tenant), 11, replacement)[0]["start_minute"])
        for day, expected in ((JAN, (480, JAN, FEB)), (FEB, (540, FEB, MAR)), (MAR, (480, MAR, None))):
            with self.subTest(day=day):
                row, = database.fetch_employee_availability(str(tenant), 11, AvailabilityQuery(effective_from=day))
                self.assertEqual(expected, (row["start_minute"], row["effective_from"], row["effective_to"]))
                open_session_context(self.conn, role="app_ro", tenant_id=tenant)
                employee, other = sorted(load_employees(self.conn, target_window=(day, day)), key=lambda x: x.employee_id)
                window, = employee.availability
                self.assertEqual(expected, (window.start_minute, window.effective_from, window.effective_to))
                self.assertEqual((), other.availability)

@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class AvailabilityMigrationTests(unittest.TestCase):
    # spec: F72.ac6 — downgrade and re-upgrade restore the table and its complete RLS boundary.
    def test_round_trip(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, text

        migration = import_module("db.migrations.versions.0028_cs073_employee_availability")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            try:
                for step in (None, migration.downgrade, migration.upgrade):
                    if step is not None:
                        step()
                    present = step is not migration.downgrade
                    self.assertEqual(present, conn.execute(text(
                        "SELECT to_regclass('public.employee_availability') IS NOT NULL",
                    )).scalar_one())
                    self.assertEqual(present, conn.execute(text(
                        "SELECT to_regprocedure('public.employee_remove_availability(date,date)') IS NOT NULL",
                    )).scalar_one())
                    if present:
                        self.assertEqual((True, True, True, False), tuple(conn.execute(text("""
                            SELECT relrowsecurity, relforcerowsecurity,
                                   has_table_privilege('app_employee', oid, 'UPDATE'),
                                   has_table_privilege('app_employee', oid, 'DELETE')
                            FROM pg_class WHERE oid = 'public.employee_availability'::regclass
                        """)).one()))
            finally:
                conn.rollback()


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    unittest.main()
