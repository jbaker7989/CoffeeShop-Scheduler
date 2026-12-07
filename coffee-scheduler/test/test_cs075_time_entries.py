"""CS-075 integration checks for a disposable PostgreSQL database at migration 0034 or later."""

import os
import sys
import unittest
from contextlib import nullcontext
from datetime import date, datetime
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

from api.attendance import AttendanceError, board, correct, preview_correction, punch, timesheet
from api.attendance_request import CorrectionRequest, PunchRequest

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
DAY = date(2027, 4, 5)
START = datetime.fromisoformat("2027-04-05T22:00:00-04:00")
END = datetime.fromisoformat("2027-04-06T06:00:00-04:00")


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class TimeEntriesDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, self.actor, self.shift = self.seed()

    def seed(self):
        self.conn.execute("RESET ROLE")
        tenant = uuid4()
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, timezone) "
            "VALUES (%s, %s, 'Attendance test', 'active', 'America/New_York')",
            (tenant, f"attendance-{tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
        for employee in (11, 12):
            self.conn.execute("""
                INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                    hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, first_name)
                VALUES (%s, %s, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, 'Test')
            """, (tenant, employee))
        actor = self.conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role)
            VALUES (%s, 'manager@example.test', 'fixture-only', 'manager') RETURNING id
        """, (tenant,)).fetchone()[0]
        shift = self.conn.execute("""
            WITH schedule AS (
                INSERT INTO schedules (tenant_id, location_id, week_start, status)
                VALUES (%s, 1, %s, 'published') RETURNING tenant_id, schedule_id
            )
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT tenant_id, schedule_id, 1, %s, %s, 'Barista' FROM schedule RETURNING shift_id
        """, (tenant, DAY, START, END)).fetchone()[0]
        self.conn.execute("""
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, 11)
        """, (tenant, shift))
        return tenant, actor, shift

    def as_role(self, role, employee_id=None, tenant=None):
        from data_access.session import open_session_context

        self.conn.execute("RESET ROLE")
        open_session_context(self.conn, role=role, tenant_id=tenant or self.tenant, employee_id=employee_id)

    # spec: F73.ac5
    # spec: F73.ac9
    def test_http_raw_punch_is_idempotent_and_rejects_other_employee_and_tenant_shifts(self):
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.db import GatewayDatabase
        from auth.service import Principal, TenantAuthService

        _, _, foreign_shift = self.seed()
        gateway = GatewayDatabase()
        pool = Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        auth = Mock(spec=TenantAuthService)
        app = create_app(
            auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
            availability_database=gateway, onboarding_service=Mock(),
        )
        self.enterContext(patch.object(gateway, "_pool_for_request", return_value=pool))
        client = self.enterContext(TestClient(app, headers={"Authorization": "Bearer fixture"}))
        auth.authorize_access_request.return_value = Principal(
            str(self.tenant), str(uuid4()), "staff", employee_id=11,
        )
        payload = {"kind": "clock_in", "shift_id": str(self.shift)}
        first = client.post("/me/punch", json=payload)
        again = client.post("/me/punch", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(again.json(), first.json())
        self.assertEqual(client.post("/me/punch", json=payload | {"shift_id": str(foreign_shift)}).status_code, 403)
        auth.authorize_access_request.return_value = Principal(
            str(self.tenant), str(uuid4()), "staff", employee_id=12,
        )
        self.assertEqual(client.post("/me/punch", json=payload).status_code, 403)
        self.as_role("app_ro")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries").fetchone()[0], 1)

    # spec: F73.ac8
    # spec: F73.ac9
    def test_unscheduled_punches_are_kept_and_staff_can_only_read_and_write_their_own(self):
        other_tenant, _, other_shift = self.seed()
        self.as_role("app_employee", 11)
        request = PunchRequest(kind="clock_in", request_id=uuid4())
        first = punch(self.conn, 11, request)
        self.assertEqual(first, punch(self.conn, 11, request))
        second = punch(self.conn, 11, PunchRequest(kind="clock_in"))
        self.assertNotEqual(first["id"], second["id"])
        self.assertTrue(first["unscheduled"] and second["unscheduled"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries").fetchone()[0], 2)

        for tenant, employee, source, shift in (
            (self.tenant, 12, "employee", None),
            (self.tenant, 11, "manager", None),
            (self.tenant, 11, "device", None),
            (self.tenant, 11, "employee", other_shift),
            (other_tenant, 11, "employee", None),
        ):
            with self.subTest(tenant=tenant, employee=employee, source=source, shift=shift):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
                    self.conn.execute("""
                        INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source, shift_id)
                        VALUES (%s, %s, 'clock_out', now(), %s, %s)
                    """, (tenant, employee, source, shift))

        for tenant, employee in ((self.tenant, 12), (other_tenant, 11)):
            self.as_role("app_employee", employee, tenant)
            self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries").fetchone()[0], 0)

    # spec: F73.ac6
    # spec: F73.ac7

    # spec: F73.ac8
    # spec: F73.ac9
    # spec: F73.ac22 — approval carries the reviewed revision
    def test_correction_is_append_only_audited_and_reflected_on_overnight_board_and_timesheet(self):
        self.as_role("app_rw")
        raw_in, raw_out = [
            self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
            """, (self.tenant, self.shift, kind, at)).fetchone()[0]
            for kind, at in (("clock_in", START), ("clock_out", END))
        ]
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
            VALUES (%s, 12, 'clock_in', %s, 'device')
        """, (self.tenant, START))
        body = CorrectionRequest(
            employee_id=11, punch_id=raw_in, punched_at="2027-04-05T22:15:00-04:00", note="Verified clock in",
        )
        for statement in (
            "UPDATE time_entries SET punched_at = now() WHERE id = %s",
            "DELETE FROM time_entries WHERE id = %s",
            "INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source, "
            "corrected_from, correction_note) "
            "SELECT tenant_id, employee_id, shift_id, kind, now(), 'manager', id, 'spoof' FROM time_entries WHERE id = %s",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
                self.conn.execute(statement, (raw_in,))
        # CS-111: approval carries the revision of the reviewed impact.
        self.as_role("app_ro")
        body = body.model_copy(update={"revision": preview_correction(self.conn, self.shift, body)["revision"]})
        self.as_role("app_rw")
        with self.assertRaises(AttendanceError) as forbidden, self.conn.transaction():
            correct(self.conn, self.shift, str(uuid4()), body)
        self.assertEqual(forbidden.exception.status, 403)

        revised = correct(self.conn, self.shift, str(self.actor), body)
        self.assertNotEqual(revised["id"], raw_in)
        self.assertEqual(revised["corrected_from"], raw_in)
        self.assertEqual(correct(self.conn, self.shift, str(self.actor), body)["id"], revised["id"])
        with self.assertRaises(AttendanceError) as stale:
            correct(self.conn, self.shift, str(self.actor), body.model_copy(update={"note": "Another reason"}))
        self.assertEqual(stale.exception.status, 409)

        self.as_role("app_ro")
        result = board(self.conn, 1, DAY)
        row, = result["rows"]
        self.assertEqual(result["employees"][0]["employee_id"], 11)
        self.assertEqual((row.scheduled_minutes, row.actual_minutes, row.late_minutes), (480, 465, 15))
        self.assertEqual([p.id for p in row.punches], [revised["id"], raw_out])
        self.assertEqual(board(self.conn, 1, date(2027, 4, 6))["rows"], [])
        self.assertTrue(board(self.conn, None, DAY)["rows"][1].unscheduled)
        self.as_role("app_employee", 11)
        self.assertEqual(timesheet(self.conn, 11, DAY)["rows"], [row])

        self.conn.execute("RESET ROLE")
        raw_time = self.conn.execute("SELECT punched_at FROM time_entries WHERE id = %s", (raw_in,)).fetchone()[0]
        self.assertEqual(raw_time, START)
        audit, = self.conn.execute("""
            SELECT actor_id, action, before->>'id', after->>'correction_note'
            FROM audit_log WHERE target_id = %s
        """, (revised["id"],)).fetchall()
        self.assertEqual(audit, (self.actor, "time_entry.correct", str(raw_in), body.note))

    # spec: F73.ac8
    def test_unscheduled_window_keeps_a_break_and_clock_out_after_midnight(self):
        self.as_role("app_rw")
        for kind, timestamp in (
            ("clock_in", START), ("break_start", START.replace(hour=23, minute=55)),
            ("break_end", END.replace(hour=0, minute=15)), ("clock_out", END),
            ("clock_in", END.replace(hour=9)),
        ):
            self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
                VALUES (%s, 12, %s, %s, 'device')
            """, (self.tenant, kind, timestamp))
        self.as_role("app_ro")
        row, = [r for r in board(self.conn, None, DAY)["rows"] if r.employee_id == 12]
        self.assertTrue(row.unscheduled)
        self.assertFalse(row.incomplete)
        self.assertEqual(row.actual_minutes, 460)
        next_day, = board(self.conn, None, date(2027, 4, 6))["rows"]
        self.assertEqual([p.kind for p in next_day.punches], ["clock_in"])
        self.assertTrue(next_day.incomplete)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class TimeEntriesMigrationTests(unittest.TestCase):
    # spec: F73.ac9
    def test_round_trip_removes_and_restores_schema_and_security(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, text

        migration = import_module("db.migrations.versions.0034_cs075_time_entries")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            try:
                migration.downgrade()
                self.assertIsNone(conn.execute(text("SELECT to_regclass('public.time_entries')")).scalar_one())
                migration.upgrade()
                result = conn.execute(text("""
                    SELECT relrowsecurity, relforcerowsecurity,
                           has_table_privilege('app_employee', oid, 'INSERT'),
                           has_table_privilege('app_employee', oid, 'UPDATE')
                    FROM pg_class WHERE oid = 'public.time_entries'::regclass
                """)).one()
                self.assertEqual(tuple(result), (True, True, True, False))
                result = conn.execute(text("""
                    SELECT prosecdef, has_function_privilege('app_rw', oid, 'EXECUTE'),
                           has_function_privilege('app_employee', oid, 'EXECUTE')
                    FROM pg_proc WHERE oid = to_regprocedure(
                        'public.record_time_entry_correction(uuid,integer,uuid,timestamptz,text,uuid)'
                    )
                """)).one()
                self.assertEqual(tuple(result), (True, True, False))
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
