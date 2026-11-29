"""CS-072 PostgreSQL checks. Requires DATABASE_URL against a migrated test DB.

Fixture writes are rolled back. The connection must be able to seed and assume app_employee.
"""

import os
import unittest
from contextlib import nullcontext
from datetime import date
from unittest.mock import Mock, patch
from uuid import uuid4

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("DATABASE_URL")
WEEK = date(2027, 1, 4)
NEXT_WEEK = date(2027, 1, 11)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class EmployeeScheduleTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, self.foreign = uuid4(), uuid4()
        for tenant, employees in ((self.tenant, (11, 12)), (self.foreign, (11, 22))):
            self.conn.execute(
                "INSERT INTO tenants (id, slug, name, status, timezone) "
                "VALUES (%s,%s,'Schedule test','active','America/Los_Angeles')",
                (tenant, f"my-schedule-{tenant.hex}"),
            )
            self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 17), (%s, 18)", (tenant, tenant))
            for employee in employees:
                self.conn.execute("INSERT INTO employees (tenant_id, employee_id) VALUES (%s,%s)", (tenant, employee))

    def _schedule(self, status="published", week=WEEK, *, tenant=None, store=17, created="2027-01-01T00:00:00Z"):
        return self.conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status, created_at)
            VALUES (%s,%s,%s,%s,%s) RETURNING schedule_id
            """, (tenant or self.tenant, store, week, status, created)).fetchone()[0]

    def _shift(self, schedule, employee=11, *, tenant=None, store=17):
        tenant = tenant or self.tenant
        shift = self.conn.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, start_at, end_at, role)
            VALUES (%s,%s,%s,'bar','2027-01-05T01:00:00Z','2027-01-05T06:00:00Z','barista')
            RETURNING shift_id
            """, (tenant, schedule, store)).fetchone()[0]
        self.conn.execute("""
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id, is_meal_break_covered)
            VALUES (%s,%s,%s,true)
            """, (tenant, shift, employee))
        return shift

    def _read(self, week=WEEK, employee=11):
        from api.db import GatewayDatabase

        pool = Mock()
        pool.connection.return_value = nullcontext(self.conn)
        database = GatewayDatabase()
        # Roll back the role and GUC changes when returning to the fixture writer.
        with self.conn.transaction(force_rollback=True), patch.object(database, "_pool_for_request", return_value=pool):
            return database.fetch_employee_schedule(str(self.tenant), employee, week)

    # spec: F71.ac8 — the latest live published roster per store is the source of employee shifts.
    def test_only_own_shifts_in_latest_published_schedules_for_week(self):
        older = self._schedule("superseded")
        self._shift(older)
        latest = self._schedule(created="2027-01-02T00:00:00Z")
        expected = self._shift(latest)
        another_store = self._shift(self._schedule(store=18), store=18)
        self._shift(latest, 12)
        for status in ("draft", "superseded"):
            self._shift(self._schedule(status, created="2027-01-03T00:00:00Z"))
        self._shift(self._schedule(week=NEXT_WEEK))
        result = self._read()
        self.assertEqual({expected, another_store}, {row["shift_id"] for row in result["shifts"]})
        self.assertEqual("America/Los_Angeles", result["timezone"])
        self.assertEqual({WEEK}, {row["date"] for row in result["shifts"]})

    # spec: F71.ac8 — an employee removed by a new publication does not see their old shift.
    def test_new_publication_without_my_assignment_hides_earlier_roster(self):
        self._shift(self._schedule("superseded"))
        self._shift(self._schedule(created="2027-01-02T00:00:00Z"), 12)
        self.assertEqual([], self._read()["shifts"])

    # spec: F71.ac10 — scoped reads deny another employee and a tenant with the same employee ID.
    def test_definer_scope(self):
        from data_access.session import open_session_context

        local = self._schedule()
        own = self._shift(local)
        self._shift(local, 12)
        foreign = self._schedule(tenant=self.foreign)
        self._shift(foreign, tenant=self.foreign)
        self._shift(foreign, 22, tenant=self.foreign)
        with self.conn.transaction(force_rollback=True):
            open_session_context(self.conn, role="app_employee", tenant_id=self.tenant, employee_id=11)
            for requested, expected in ((11, [(own,)]), (12, []), (22, [])):
                rows = self.conn.execute(
                    "SELECT shift_id FROM public.employee_published_schedule(%s)", (requested,),
                ).fetchall()
                self.assertEqual(expected, rows)
        self.assertIsNone(self._read(employee=22))

    # spec: F71.ac11 — a draft-only week returns empty shift data.
    def test_empty_week(self):
        self._shift(self._schedule())
        self._shift(self._schedule("draft", NEXT_WEEK))
        self.assertEqual({"timezone": "America/Los_Angeles", "shifts": []}, self._read(NEXT_WEEK))

    # spec: F71.ac8 — BUG-078: soft deletes hide each of the three joined records.
    def test_soft_deletes_hide_cancelled_shifts(self):
        schedule = self._schedule()
        live = self._shift(schedule)
        removed_assignment = self._shift(schedule)
        removed_shift = self._shift(schedule)
        removed_schedule = self._schedule(store=18)
        removed_with_schedule = self._shift(removed_schedule, store=18)
        before = {row["shift_id"] for row in self._read()["shifts"]}
        self.assertEqual({live, removed_assignment, removed_shift, removed_with_schedule}, before)
        self.conn.execute("UPDATE shift_assignments SET deleted_at = now() WHERE tenant_id = %s AND shift_id = %s",
                          (self.tenant, removed_assignment))
        self.conn.execute("UPDATE shifts SET deleted_at = now() WHERE tenant_id = %s AND shift_id = %s",
                          (self.tenant, removed_shift))
        self.conn.execute("UPDATE schedules SET deleted_at = now() WHERE tenant_id = %s AND schedule_id = %s",
                          (self.tenant, removed_schedule))
        # Even an enabled CS-087 visibility override cannot affect the employee schedule.
        self.conn.execute("SET LOCAL app.show_deleted = 'on'")
        self.assertEqual([live], [row["shift_id"] for row in self._read()["shifts"]])


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    unittest.main()
