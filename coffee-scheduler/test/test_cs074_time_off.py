"""CS-074 time-off integration checks. Requires a disposable, upgraded PostgreSQL DATABASE_URL.

Fixtures run inside a single rollback-only transaction; role scope is switched with SET ROLE /
RESET ROLE (the seeding superuser bypasses RLS, app_employee/app_rw are subject to it).
"""

import os
import sys
import unittest
from datetime import date
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import psycopg
    from psycopg import errors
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
        self.tenant = uuid4()
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, timezone) "
            "VALUES (%s, %s, 'TO test', 'active', 'America/New_York')",
            (self.tenant, f"to-{self.tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (self.tenant,))
        for emp in (11, 12):
            self.conn.execute("""
                INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                    hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled)
                VALUES (%s,%s,'Barista',3,1,20,'open',0,40,'1990-01-01',false)
            """, (self.tenant, emp))
        self.actor = uuid4()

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

    # spec: F72.ac7 — an employee files, lists and cancels only their own requests.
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

    # spec: F72.ac8 — an overlapping live request is rejected, not double-counted.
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

    # spec: F72.ac7 — a manager approves/denies; the decision and audit are recorded.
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

    # spec: F72.ac10 — approving over a published shift reports the conflict; the shift is not dropped.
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


if __name__ == "__main__":
    unittest.main()
