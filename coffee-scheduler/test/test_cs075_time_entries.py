"""CS-075 integration checks for a disposable PostgreSQL database at migration 0034 or later."""

import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime
from importlib import import_module
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

from api.attendance import AttendanceError, board, correct, punch, timesheet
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
        with self.assertRaises(AttendanceError) as forbidden, self.conn.transaction():
            correct(self.conn, self.shift, str(uuid4()), body)
        self.assertEqual(forbidden.exception.status, 403)

        revised = correct(self.conn, self.shift, str(self.actor), body)
        self.assertNotEqual(revised["id"], raw_in)
        self.assertEqual(revised["corrected_from"], raw_in)
        with self.assertRaises(AttendanceError) as stale:
            correct(self.conn, self.shift, str(self.actor), body)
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


    def review_fixture(self, employee=11, start=START, hours=8, status="pending"):
        self.conn.execute("RESET ROLE")
        entry = self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
            VALUES (%s, %s, 'clock_in', %s, 'device') RETURNING id
        """, (self.tenant, employee, start)).fetchone()[0]
        if hours is not None:
            from datetime import timedelta
            self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
                VALUES (%s, %s, 'clock_out', %s, 'device')
            """, (self.tenant, employee, start + timedelta(hours=hours)))
        if status is None:
            return entry, None
        request = self.conn.execute("""
            INSERT INTO unscheduled_punch_approvals
                (tenant_id, employee_id, time_entry_id, manager_id, status, decided_at)
            VALUES (%s, %s, %s, %s, %s, CASE WHEN %s = 'pending' THEN NULL ELSE now() END) RETURNING id
        """, (self.tenant, employee, entry, self.actor, status, status)).fetchone()[0]
        return entry, request

    def decide_review(self, request, decision, actor=None):
        from api.db import GatewayDatabase

        self.as_role("app_rw")
        gateway = GatewayDatabase()
        with patch.object(gateway, "_publication_session", return_value=nullcontext(self.conn)):
            return gateway.decide_unscheduled_approval(self.tenant, request, decision, actor or self.actor)

    # spec: F73.ac34
    # spec: F73.ac35
    def test_employee_pending_request_producer_remains_compatible_with_restricted_grants(self):
        self.as_role("app_employee", 11)
        body = PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=self.actor)
        recorded = punch(self.conn, 11, body)
        self.assertEqual(punch(self.conn, 11, body), recorded)
        requests = self.conn.execute("""
            SELECT id, status, decided_at, decided_by, manager_id, time_entry_id
            FROM unscheduled_punch_approvals
        """).fetchall()
        self.assertEqual(len(requests), 1)
        request, status, at, actor, manager, entry = requests[0]
        self.assertEqual((status, at, actor, manager, entry), ("pending", None, None, self.actor, recorded["id"]))
        self.assertEqual(self.decide_review(request, "approve")["decided_by"], self.actor)

    # spec: F47.ac1
    # spec: F73.ac34
    def test_deciding_actor_foreign_key_rejects_a_different_tenant(self):
        _, request = self.review_fixture()
        _, foreign_actor, _ = self.seed()
        with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.conn.transaction():
            self.conn.execute("""
                UPDATE unscheduled_punch_approvals SET decided_by = %s WHERE tenant_id = %s AND id = %s
            """, (foreign_actor, self.tenant, request))

    # spec: F73.ac30
    # spec: F73.ac32
    def test_review_states_on_board_and_self_timesheet_keep_480_recorded_minutes(self):
        for status, label in (
            ("pending", "Pending review"), ("approved", "Approved"), ("rejected", "Disputed"),
            (None, "No approval record"),
        ):
            with self.subTest(status=status), self.conn.transaction(force_rollback=True):
                entry, _ = self.review_fixture(status=status)
                self.as_role("app_ro")
                manager, = [r for r in board(self.conn, None, DAY)["rows"] if r.location_id is None]
                self.as_role("app_employee", 11)
                employee, = [r for r in timesheet(self.conn, 11, DAY)["rows"] if r.location_id is None]
                for row in (manager, employee):
                    self.assertEqual(row.actual_minutes, 480)
                    session, = row.sessions
                    self.assertEqual((session["clock_in_id"], session["recorded_minutes"]), (entry, 480))
                    self.assertEqual((session["approval_status"], session["review_label"]), (status or "no_record", label))
                    self.assertEqual([p.source for p in row.punches], ["device", "device"])
                self.assertIsNone(manager.sessions[0]["decided_by"])
                self.assertNotIn("decided_by", employee.sessions[0])
                self.assertNotIn("approval_id", employee.sessions[0])

    # spec: F73.ac31
    # spec: F73.ac32
    def test_multiple_sessions_and_late_unrelated_clockout_do_not_share_review(self):
        from datetime import timedelta

        morning = START.replace(hour=9)
        first, _ = self.review_fixture(start=morning, hours=2, status="approved")
        second, _ = self.review_fixture(status="rejected")
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
            VALUES (%s, 11, %s, 'clock_in', %s, 'device'), (%s, 11, %s, 'clock_out', %s, 'device')
        """, (self.tenant, self.shift, START, self.tenant, self.shift, END))
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
            VALUES (%s, 11, 'clock_out', %s, 'device'), (%s, 11, 'clock_in', %s, 'device')
        """, (self.tenant, END + timedelta(hours=1), self.tenant, END + timedelta(hours=2)))
        self.as_role("app_ro")
        rows = board(self.conn, None, DAY)["rows"]
        self.assertEqual(sum(r.actual_minutes or 0 for r in rows), 1080)
        row, = [r for r in rows if r.location_id is None]
        self.assertEqual([(s["clock_in_id"], s["approval_status"]) for s in row.sessions], [
            (first, "approved"), (second, "rejected"),
        ])
        following, = board(self.conn, None, date(2027, 4, 6))["rows"]
        self.assertEqual([s["clock_in_id"] for s in following.sessions[:1]], [None])
        self.assertTrue(all(s["recorded_minutes"] is None for s in following.sessions))
        self.assertTrue(all(s["approval_status"] == "no_record" for s in following.sessions))

    # spec: F73.ac33
    # spec: F73.ac34
    def test_decision_uses_real_actor_replays_atomically_and_rejects_foreign_or_staff_actor(self):
        _, request = self.review_fixture()
        designated = self.actor
        self.actor = self.conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role)
            VALUES (%s, 'second@example.test', 'fixture-only', 'manager') RETURNING id
        """, (self.tenant,)).fetchone()[0]
        first = self.decide_review(request, "reject")
        self.assertEqual(first["decided_by"], self.actor)
        self.assertNotEqual(first["decided_by"], designated)
        self.assertIsNotNone(first["decided_at"])
        self.assertEqual(self.decide_review(request, "reject"), first)
        self.assertEqual(self.decide_review(request, "approve"), first)
        self.assertIsNone(self.decide_review(uuid4(), "approve"))
        self.conn.execute("RESET ROLE")
        audit, = self.conn.execute("""
            SELECT actor_id, before->>'status', after->>'status', after->>'decided_by', after->>'decided_at'
            FROM audit_log WHERE target_id = %s AND action = 'unscheduled_approval.decide'
        """, (request,)).fetchall()
        self.assertEqual(audit[:4], (self.actor, "pending", "rejected", str(self.actor)))
        self.assertEqual(datetime.fromisoformat(audit[4]), first["decided_at"])
        staff = self.conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role, employee_id)
            VALUES (%s, 'staff@example.test', 'fixture-only', 'staff', 11) RETURNING id
        """, (self.tenant,)).fetchone()[0]
        for invalid_actor in (staff, uuid4()):
            with self.assertRaises(AttendanceError) as denied, self.conn.transaction():
                self.decide_review(request, "reject", invalid_actor)
            self.assertEqual(denied.exception.status, 403)

    # spec: F73.ac33
    def test_failed_audit_rolls_back_the_decision(self):
        _, request = self.review_fixture()
        self.conn.execute("""
            CREATE FUNCTION pg_temp.deny_review_audit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'fixture audit failure'; END $$
        """)
        self.conn.execute("""
            CREATE TRIGGER cs112_deny_audit BEFORE INSERT ON audit_log
            FOR EACH ROW EXECUTE FUNCTION pg_temp.deny_review_audit()
        """)
        with self.assertRaises(psycopg.errors.RaiseException), self.conn.transaction():
            self.decide_review(request, "approve")
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute("""
            SELECT status, decided_at, decided_by FROM unscheduled_punch_approvals WHERE id = %s
        """, (request,)).fetchone(), ("pending", None, None))

    # spec: F73.ac34
    def test_direct_employee_forgery_and_reused_ids_in_another_tenant_are_isolated(self):
        entry, request = self.review_fixture()
        original_tenant, original_actor = self.tenant, self.actor
        foreign_tenant, foreign_actor, _ = self.seed()
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, id, kind, punched_at)
            VALUES (%s, 11, %s, 'clock_in', %s)
        """, (foreign_tenant, entry, START))
        self.conn.execute("""
            INSERT INTO unscheduled_punch_approvals (tenant_id, id, employee_id, time_entry_id, manager_id, status, decided_at)
            VALUES (%s, %s, 11, %s, %s, 'rejected', now())
        """, (foreign_tenant, request, entry, foreign_actor))
        foreign_only = self.conn.execute("""
            INSERT INTO unscheduled_punch_approvals (tenant_id, employee_id, time_entry_id, manager_id)
            VALUES (%s, 12, gen_random_uuid(), %s) RETURNING id
        """, (foreign_tenant, foreign_actor)).fetchone()[0]
        self.as_role("app_employee", 11)
        own = self.conn.execute("SELECT tenant_id, status FROM unscheduled_punch_approvals").fetchall()
        self.assertEqual(own, [(original_tenant, "pending")])
        self.assertEqual([s["approval_status"] for r in timesheet(self.conn, 11, DAY)["rows"] for s in r.sessions], ["pending"])
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("SELECT * FROM audit_log")
        for column, value in (("status", "approved"), ("decided_at", START), ("decided_by", original_actor)):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
                from psycopg import sql
                self.conn.execute(sql.SQL("""
                    INSERT INTO unscheduled_punch_approvals
                    (tenant_id, employee_id, time_entry_id, manager_id, {}) VALUES (%s, 11, %s, %s, %s)
                """).format(sql.Identifier(column)), (original_tenant, uuid4(), original_actor, value))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("SELECT public.decide_unscheduled_approval(%s, 'approved', %s)", (request, original_actor))
        self.as_role("app_employee", 12)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM unscheduled_punch_approvals").fetchone()[0], 0)
        self.assertFalse(any(r.sessions for r in timesheet(self.conn, 12, DAY)["rows"]))
        self.as_role("app_rw")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("UPDATE unscheduled_punch_approvals SET status = 'rejected' WHERE id = %s", (request,))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("SELECT public.decide_unscheduled_approval(%s, 'approved', %s)", (request, foreign_actor))
        self.assertIsNone(self.decide_review(foreign_only, "approve"))
        self.assertIsNone(self.decide_review(uuid4(), "approve"))
        self.assertEqual(self.decide_review(request, "approve")["status"], "approved")
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute("""
            SELECT status FROM unscheduled_punch_approvals WHERE tenant_id = %s AND id = %s
        """, (foreign_tenant, request)).fetchone()[0], "rejected")

    # spec: F73.ac35
    # spec: F47.ac1
    def test_review_migration_preserves_historic_states_and_audit_on_downgrade(self):
        migration = import_module("db.migrations.versions.0062_cs112_unscheduled_decision_actor")
        pending_entry, pending = self.review_fixture(employee=11, hours=None)
        _, legacy = self.review_fixture(employee=12, status="rejected")
        _, still_pending = self.review_fixture(employee=12, start=START.replace(hour=9), hours=None)
        decided = self.decide_review(pending, "approve")
        self.conn.execute("RESET ROLE")
        with patch.object(migration, "op", Mock(execute=self.conn.execute)):
            migration.downgrade()
            states = self.conn.execute("""
                SELECT id, status, decided_at FROM unscheduled_punch_approvals WHERE tenant_id = %s
            """, (self.tenant,)).fetchall()
            self.assertEqual(len(states), 3)
            evidence = self.conn.execute("""
                SELECT after->>'decided_by' FROM audit_log
                WHERE target_id = %s AND action = 'unscheduled_approval.decide'
            """, (pending,)).fetchone()[0]
            self.assertEqual(evidence, str(self.actor))
            migration.upgrade()
            self.assertEqual(self.conn.execute("""
                SELECT status, decided_at FROM unscheduled_punch_approvals WHERE id = %s
            """, (pending,)).fetchone(), ("approved", decided["decided_at"]))
            self.assertIsNone(self.conn.execute("""
                SELECT decided_by FROM unscheduled_punch_approvals WHERE id = %s
            """, (legacy,)).fetchone()[0])
            self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries WHERE id = %s", (
                pending_entry,
            )).fetchone()[0], 1)
            constraint = self.conn.execute("""
                SELECT confdeltype FROM pg_constraint
                WHERE conname = 'unscheduled_approvals_decided_by_fk'
            """).fetchone()
            self.assertEqual(constraint, ("r",))
            self.assertEqual(self.decide_review(still_pending, "reject")["decided_by"], self.actor)

    # spec: F73.ac30
    # spec: F73.ac33

    # spec: F73.ac34
    def test_real_gateway_review_updates_session_after_queue_item_leaves(self):
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.db import GatewayDatabase
        from auth.service import Principal, TenantAuthService

        entry, request = self.review_fixture()
        gateway, auth, pool = GatewayDatabase(), Mock(spec=TenantAuthService), Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        self.enterContext(patch.object(gateway, "_pool_for_request", return_value=pool))
        app = create_app(
            auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
            availability_database=gateway, onboarding_service=Mock(),
        )
        client = self.enterContext(TestClient(app, headers={"Authorization": "Bearer fixture"}))
        principal = Principal(str(self.tenant), str(self.actor), "manager")
        auth.authorize_access_request.return_value = principal
        path = f"/attendance/unscheduled-approvals/{request}/decide"
        pending = client.get("/attendance/unscheduled-approvals").json()["approvals"]
        self.assertEqual([(r["id"], r["manager_id"]) for r in pending], [(str(request), str(self.actor))])
        first = client.post(path, json={"decision": "reject"})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(client.post(path, json={"decision": "reject"}).json(), first.json())
        conflict = client.post(path, json={"decision": "approve"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["detail"]["approval"], first.json())
        self.assertEqual(client.get("/attendance/unscheduled-approvals").json()["approvals"], [])
        response = client.get(f"/attendance?day={DAY}")
        self.assertEqual(response.status_code, 200, response.text)
        manager, = [r for r in response.json()["rows"] if r["location_id"] is None]
        self.assertEqual(manager["actual_minutes"], 480)
        self.assertEqual(manager["sessions"][0]["clock_in_id"], str(entry))
        self.assertEqual(manager["sessions"][0]["decided_by"], str(self.actor))
        auth.authorize_access_request.return_value = Principal(str(self.tenant), str(uuid4()), "staff", employee_id=11)
        own = client.get(f"/me/timesheet?week={DAY}").json()
        employee, = [r for r in own["rows"] if r["location_id"] is None]
        self.assertEqual(employee["actual_minutes"], 480)
        self.assertEqual(employee["sessions"][0]["review_label"], "Disputed")
        self.assertNotIn("decided_by", employee["sessions"][0])
        self.assertEqual(client.post(path, json={"decision": "approve"}).status_code, 403)
        auth.authorize_access_request.return_value = Principal(str(self.tenant), str(uuid4()), "staff", employee_id=12)
        self.assertEqual(client.get(f"/me/timesheet?week={DAY}").json()["rows"], [])


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class ReviewConcurrencyTests(unittest.TestCase):
    seed = TimeEntriesDatabaseTests.seed
    review_fixture = TimeEntriesDatabaseTests.review_fixture

    # spec: F73.ac33
    def test_concurrent_same_and_opposite_decisions_record_one_transition(self):
        from api.db import GatewayDatabase
        from data_access.session import open_session_context

        for decisions in (("approve", "approve"), ("approve", "reject")):
            with psycopg.connect(DSN) as self.conn:
                self.tenant, self.actor, _ = self.seed()
                _, request = self.review_fixture()
                other_actor = self.conn.execute("""
                    INSERT INTO tenant_users (tenant_id, email, password_hash, role)
                    VALUES (%s, 'racer@example.test', 'fixture-only', 'manager') RETURNING id
                """, (self.tenant,)).fetchone()[0]
            barrier = Barrier(2)

            def decide(args, barrier=barrier, request=request):
                decision, actor = args
                with psycopg.connect(DSN) as conn, conn.transaction():
                    open_session_context(conn, role="app_rw", tenant_id=self.tenant)
                    gateway = GatewayDatabase()
                    barrier.wait(timeout=10)
                    with patch.object(gateway, "_publication_session", return_value=nullcontext(conn)):
                        return gateway.decide_unscheduled_approval(self.tenant, request, decision, actor)

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(decide, zip(decisions, (self.actor, other_actor), strict=True)))
            self.assertEqual(results[0], results[1])
            with psycopg.connect(DSN) as conn:
                rows = conn.execute("""
                    SELECT actor_id, after->>'status' FROM audit_log
                    WHERE tenant_id = %s AND target_id = %s AND action = 'unscheduled_approval.decide'
                """, (self.tenant, request)).fetchall()
                self.assertEqual(rows, [(results[0]["decided_by"], results[0]["status"])])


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
