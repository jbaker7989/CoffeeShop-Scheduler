"""CS-071 PostgreSQL checks. Requires DATABASE_URL against an upgraded test DB.

All fixture writes roll back. The connection must be able to seed as the owner
and switch to the application roles.
"""

import os
import unittest
from uuid import uuid4

try:
    import psycopg
    from psycopg import Rollback, errors, sql
except ImportError:
    psycopg = None

DSN = os.environ.get("DATABASE_URL")
SELF_SCOPED_TABLES = ("employees", "shift_assignments", "rule_eval_log")


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class EmployeeIsolationTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenants = [uuid4(), uuid4()]
        self.shifts = {}
        # Reuse employee 11 across tenants. Employee 22 exists only in tenant B.
        for tenant, employees in zip(self.tenants, ((11, 12), (11, 22)), strict=True):
            self.conn.execute(
                "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'Employee RLS test', 'active')",
                (tenant, f"employee-rls-{tenant.hex}"),
            )
            for status in ("published", "draft"):
                schedule = self.conn.execute(
                    "INSERT INTO schedules (tenant_id, status) VALUES (%s,%s) RETURNING schedule_id",
                    (tenant, status),
                ).fetchone()[0]
                for employee in employees:
                    if status == "published":
                        self.conn.execute("INSERT INTO employees (tenant_id, employee_id) VALUES (%s,%s)",
                                          (tenant, employee))
                        self._insert_user(tenant, "staff", employee)
                    shift = self.conn.execute(
                        "INSERT INTO shifts (tenant_id, schedule_id) VALUES (%s,%s) RETURNING shift_id",
                        (tenant, schedule),
                    ).fetchone()[0]
                    self.shifts[tenant, status, employee] = shift
                    for table in SELF_SCOPED_TABLES[1:]:
                        self.conn.execute(
                            sql.SQL("INSERT INTO {} (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)").format(
                                sql.Identifier(table)
                            ),
                            (tenant, shift, employee),
                        )
        self.manager = self._insert_user(self.tenants[0], "manager", None)

    def _insert_user(self, tenant, role, employee):
        return self.conn.execute(
            "INSERT INTO tenant_users (tenant_id, email, password_hash, role, employee_id) "
            "VALUES (%s,%s,'synthetic-placeholder',%s,%s) RETURNING id",
            (tenant, f"{uuid4().hex}@example.test", role, employee),
        ).fetchone()[0]

    def _scope(self, tenant, employee):
        self.conn.execute("SET LOCAL ROLE app_employee")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
        if employee is not None:
            self.conn.execute("SELECT set_config('app.employee_id', %s, true)", (str(employee),))
        self.assertEqual(("app_employee",), self.conn.execute("SELECT current_user").fetchone())

    def _visible_employees(self, table):
        rows = self.conn.execute(
            sql.SQL("SELECT DISTINCT tenant_id, employee_id FROM {}").format(sql.Identifier(table))
        ).fetchall()
        return set(rows)

    def _assert_write_denied(self, tenant, employee):
        for table in SELF_SCOPED_TABLES:
            with self.subTest(table=table), self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
                self.conn.execute(
                    sql.SQL("UPDATE {} SET employee_id = employee_id WHERE tenant_id = %s AND employee_id = %s")
                    .format(sql.Identifier(table)),
                    (tenant, employee),
                )

    # spec: F71.ac1 — staff links must exist in their own tenant and be unique.
    def test_staff_link_constraints(self):
        tenant = self.tenants[0]
        for employee, error in ((None, errors.CheckViolation), (22, errors.ForeignKeyViolation),
                                (11, errors.UniqueViolation)):
            with self.subTest(employee=employee), self.assertRaises(error), self.conn.transaction():
                self._insert_user(tenant, "staff", employee)
        with self.assertRaises(errors.CheckViolation), self.conn.transaction():
            self.conn.execute("UPDATE tenant_users SET role='staff' WHERE id=%s", (self.manager,))

    # spec: F71.ac2 — reads are self-scoped, the role has no writes, and joined reads are published-only.
    def test_self_scoped_reads_and_denied_writes(self):
        from data_access.session import open_session_context

        tenant = self.tenants[0]
        open_session_context(self.conn, role="app_employee", tenant_id=tenant, employee_id=11)
        for table in SELF_SCOPED_TABLES:
            self.assertEqual({(tenant, 11)}, self._visible_employees(table))
        self._assert_write_denied(tenant, 12)
        self._assert_write_denied(tenant, 11)
        self.assertEqual(
            [(self.shifts[tenant, "published", 11],)],
            self.conn.execute("SELECT shift_id FROM employee_published_schedule(11)").fetchall(),
        )
        self.assertEqual([], self.conn.execute("SELECT shift_id FROM employee_published_schedule(12)").fetchall())
        for table in ("schedules", "shifts", "rule_eval_log_default"):
            with self.subTest(table=table), self.assertRaises(errors.InsufficientPrivilege), self.conn.transaction():
                self.conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table)))

    # spec: F71.ac3 — absent, empty, malformed, and overflowing employee settings all deny.
    def test_employee_context_fails_closed(self):
        tenant = self.tenants[0]
        for employee in (None, "", "invalid", 2**31):
            with self.subTest(employee=employee), self.conn.transaction():
                self._scope(tenant, employee)
                for table in SELF_SCOPED_TABLES:
                    self.assertEqual(set(), self._visible_employees(table))
                self.assertEqual([], self.conn.execute("SELECT shift_id FROM employee_published_schedule(11)").fetchall())
                self._assert_write_denied(tenant, 11)
                raise Rollback

    # spec: F71.ac4 — tenant scope still applies to both foreign and reused employee IDs.
    def test_foreign_employee_context(self):
        tenant, foreign = self.tenants
        for employee, expected in ((22, set()), (11, {(tenant, 11)})):
            with self.subTest(employee=employee), self.conn.transaction():
                self._scope(tenant, employee)
                for table in SELF_SCOPED_TABLES:
                    self.assertEqual(expected, self._visible_employees(table))
                rows = self.conn.execute(
                    "SELECT shift_id FROM employee_published_schedule(%s)", (employee,),
                ).fetchall()
                self.assertEqual([(self.shifts[tenant, "published", 11],)] if expected else [], rows)
                self._assert_write_denied(foreign, employee)
                raise Rollback

    # spec: F71.ac5 — every direct employee read is scoped by FORCE RLS.
    def test_employee_policy_coverage_and_role_attributes(self):
        self.assertEqual(
            (False, False, False),
            self.conn.execute("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles "
                              "WHERE rolname = 'app_employee'").fetchone(),
        )
        rows = self.conn.execute("""
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, EXISTS (
                SELECT 1 FROM pg_policies p
                WHERE p.schemaname = 'public' AND p.tablename = c.relname
                  AND 'app_employee' = ANY(p.roles)
                  AND (p.tablename NOT IN ('employees', 'shift_assignments', 'rule_eval_log')
                       OR p.permissive = 'RESTRICTIVE')
            )
            FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
              AND has_table_privilege('app_employee', c.oid, 'SELECT')
        """).fetchall()
        self.assertTrue(set(SELF_SCOPED_TABLES) <= {table for table, *_ in rows})
        for table, enabled, forced, covered in rows:
            self.assertTrue(enabled and forced and covered, table)

    # spec: F71.ac5 — existing manager roles retain tenant-wide access.
    def test_manager_role_sees_whole_tenant_without_employee_context(self):
        from data_access.session import open_session_context

        tenant = self.tenants[0]
        for role in ("app_rw", "app_ro"):
            with self.subTest(role=role), self.conn.transaction():
                open_session_context(self.conn, role=role, tenant_id=tenant)
                for table in SELF_SCOPED_TABLES:
                    self.assertEqual({(tenant, 11), (tenant, 12)}, self._visible_employees(table))
                raise Rollback


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    unittest.main()
