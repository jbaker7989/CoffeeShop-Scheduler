"""CS-075 integration checks for a disposable PostgreSQL database at migration 0034 or later."""

import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from importlib import import_module
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from unittest.mock import Mock, patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

from test_bug111_reviewer_db import add_reviewer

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
        # BUG-111: a new unscheduled clock-in must name a reviewer from the canonical picker source.
        reviewer = add_reviewer(self.conn, self.tenant, 21)
        self.as_role("app_employee", 11)
        request = PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=reviewer)
        first = punch(self.conn, 11, request)
        self.assertEqual(first, punch(self.conn, 11, request))
        second = punch(self.conn, 11, PunchRequest(kind="clock_in", manager_id=reviewer))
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

        from api.attendance import preview_correction
        reviewed = preview_correction(self.conn, self.shift, str(self.actor), body)
        body = body.model_copy(update={"review_revision": reviewed["review_revision"]})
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

    def session(self, *, breaks=False, start=START, end=END):
        self.as_role("app_rw")
        edges = [("clock_in", start), ("clock_out", end)]
        if breaks:
            edges += [("break_start", start + timedelta(hours=2)), ("break_end", start + timedelta(hours=3))]
        return {kind: self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
            VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
        """, (self.tenant, self.shift, kind, at)).fetchone()[0] for kind, at in edges}

    def multishift_sweep(self, *, corrected=False, earlier_unlinked=False,
                         later_unlinked=False, later_closed=True):
        from api.auto_logout import evaluate

        later_start = START + timedelta(hours=12)
        later_end = later_start + timedelta(hours=4)
        later_shift = self.conn.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT tenant_id, schedule_id, location_id, %s, %s, role FROM shifts
            WHERE tenant_id = %s AND shift_id = %s RETURNING shift_id
        """, (later_start, later_end, self.tenant, self.shift)).fetchone()[0]
        self.conn.execute("""
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, 11)
        """, (self.tenant, later_shift))
        self.conn.execute("UPDATE tenants SET jurisdiction = 'NY' WHERE id = %s", (self.tenant,))
        earlier_stream = None if earlier_unlinked else self.shift
        later_stream = None if later_unlinked else later_shift
        self.as_role("app_rw")

        def insert(stream, kind, at):
            return self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
            """, (self.tenant, stream, kind, at)).fetchone()[0]

        clock_in_id = insert(earlier_stream, "clock_in", START)
        effective_start = START
        if corrected:
            effective_start += timedelta(minutes=15)
            _, body = self.review(clock_in_id, effective_start)
            clock_in_id = correct(self.conn, self.shift, str(self.actor), body)["id"]
        insert(later_stream, "clock_in", later_start)
        if later_closed:
            insert(later_stream, "clock_out", later_end)

        def entries(stream):
            return self.conn.execute("""
                SELECT id, kind, punched_at, source FROM time_entries
                WHERE tenant_id = %s AND shift_id IS NOT DISTINCT FROM %s ORDER BY punched_at, id
            """, (self.tenant, stream)).fetchall()

        later_before = entries(later_stream)
        sweep_at = later_start + timedelta(hours=9)
        self.assertEqual(evaluate(self.conn, sweep_at), {"auto_logged_out": 1 if later_closed else 2})
        system = [row[1:] for row in entries(earlier_stream) if row[3] == "system"]
        self.assertEqual(system, [
            ("break_start", effective_start + timedelta(hours=4), "system"),
            ("break_end", effective_start + timedelta(hours=4, minutes=30), "system"),
            ("clock_out", effective_start + timedelta(hours=8), "system"),
        ])
        alert, = self.conn.execute("""
            SELECT a.clock_in_id, a.clock_out_id, a.auto_logout_at
            FROM auto_logout_alerts a JOIN time_entries te ON te.id = a.clock_out_id
                AND te.tenant_id = a.tenant_id
            WHERE a.tenant_id = %s AND te.shift_id IS NOT DISTINCT FROM %s
        """, (self.tenant, earlier_stream)).fetchall()
        self.assertEqual(str(alert[0]), str(clock_in_id))
        self.assertEqual(alert[1], entries(earlier_stream)[-1][0])
        self.assertEqual(alert[2], effective_start + timedelta(hours=8))
        if later_closed:
            self.assertEqual(entries(later_stream), later_before)
        else:
            self.assertEqual(entries(later_stream)[-1][1:],
                             ("clock_out", later_start + timedelta(hours=8), "system"))
        counts_sql = "SELECT (SELECT count(*) FROM time_entries), (SELECT count(*) FROM auto_logout_alerts)"
        counts = self.conn.execute(counts_sql).fetchone()
        self.assertEqual(evaluate(self.conn, sweep_at + timedelta(days=1)), {"auto_logged_out": 0})
        self.assertEqual(self.conn.execute(counts_sql).fetchone(), counts)

    # spec: F73.ac23 — earlier shift closes independently
    # spec: F73.ac24 — NY meal break is preserved
    # spec: F73.ac25 — alert identifies the effective stint
    # spec: F73.ac26 — completed later shift is preserved
    # spec: F73.ac27 — repeat sweeps are idempotent
    def test_multishift_sweep_closes_earlier_stint_despite_later_clock_out(self):
        self.multishift_sweep()

    # spec: F73.ac23 — earlier shift closes independently
    # spec: F73.ac25 — alert identifies the effective stint
    # spec: F73.ac27 — repeat sweeps are idempotent
    def test_multishift_sweep_uses_corrected_earlier_clock_in(self):
        self.multishift_sweep(corrected=True)

    # spec: F73.ac28 — unlinked and linked streams are isolated
    def test_multishift_sweep_keeps_unlinked_and_linked_streams_separate(self):
        self.multishift_sweep(earlier_unlinked=True)

    # spec: F73.ac28 — unlinked and linked streams are isolated
    def test_multishift_sweep_unlinked_clock_out_cannot_close_linked_stint(self):
        self.multishift_sweep(later_unlinked=True)

    # spec: F73.ac29 — each open shift uses its own cap
    # spec: F73.ac27 — repeat sweeps are idempotent
    def test_multishift_sweep_closes_two_open_shifts_at_their_own_caps(self):
        self.multishift_sweep(later_closed=False)

    def corrected_open_session_sweep(self, *, ny=False):
        """BUG-102 fixture: open 22:00 clock-in corrected to 22:15, swept at 06:01, 06:16, again."""
        from api.auto_logout import evaluate

        self.conn.execute("UPDATE tenants SET jurisdiction = %s WHERE id = %s",
                          ("NY-STATE+NYC" if ny else "NJ", self.tenant))
        self.as_role("app_rw")
        original = self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
            VALUES (%s, 11, %s, 'clock_in', %s, 'device') RETURNING id
        """, (self.tenant, self.shift, START)).fetchone()[0]
        effective_start = START + timedelta(minutes=15)
        _, body = self.review(original, effective_start)
        effective = correct(self.conn, self.shift, str(self.actor), body)["id"]
        self.assertEqual(self.conn.execute(
            "SELECT punched_at FROM time_entries WHERE id = %s", (original,)).fetchone()[0], START)

        counts_sql = """
            SELECT (SELECT count(*) FROM time_entries
                    WHERE tenant_id = %(t)s AND kind = 'clock_out' AND source = 'system'),
                   (SELECT count(*) FROM auto_logout_alerts WHERE tenant_id = %(t)s)
        """
        self.assertEqual(evaluate(self.conn, END + timedelta(minutes=1)), {"auto_logged_out": 0})
        self.assertEqual(self.conn.execute(counts_sql, {"t": self.tenant}).fetchone(), (0, 0))

        self.assertEqual(evaluate(self.conn, END + timedelta(minutes=16)), {"auto_logged_out": 1})
        out, = self.conn.execute("""
            SELECT id, punched_at FROM time_entries
            WHERE tenant_id = %s AND kind = 'clock_out' AND source = 'system'
        """, (self.tenant,)).fetchall()
        self.assertEqual(out[1], END + timedelta(minutes=15))
        self.assertEqual(out[1] - effective_start, timedelta(hours=8))
        alert, = self.conn.execute(
            "SELECT clock_in_id, clock_out_id, auto_logout_at FROM auto_logout_alerts WHERE tenant_id = %s",
            (self.tenant,)).fetchall()
        self.assertEqual((str(alert[0]), alert[1], alert[2]),
                         (str(effective), out[0], END + timedelta(minutes=15)))
        self.assertEqual(board(self.conn, 1, DAY)["rows"][0].actual_minutes, 450 if ny else 480)

        counts = self.conn.execute(counts_sql, {"t": self.tenant}).fetchone()
        self.assertEqual(counts, (1, 1))
        self.assertEqual(evaluate(self.conn, END + timedelta(minutes=16)), {"auto_logged_out": 0})
        self.assertEqual(evaluate(self.conn, END + timedelta(days=1)), {"auto_logged_out": 0})
        self.assertEqual(self.conn.execute(counts_sql, {"t": self.tenant}).fetchone(), counts)

    # spec: F73.ac43 — first sweep before the corrected cap leaves the session open
    # spec: F73.ac44 — second sweep closes at the effective clock-in plus eight hours
    # spec: F73.ac45 — the alert references the effective corrected clock-in
    # spec: F73.ac46 — recorded session reaches eight hours before meal deduction
    # spec: F73.ac47 — repeated sweeps leave clock-out and alert counts unchanged
    def test_bug102_sweep_caps_corrected_open_clock_in_from_effective_time(self):
        self.corrected_open_session_sweep()

    # spec: F73.ac44 — second sweep closes at the effective clock-in plus eight hours
    # spec: F73.ac46 — recorded session reaches eight hours before meal deduction
    # spec: F73.ac47 — repeated sweeps leave clock-out and alert counts unchanged
    def test_bug102_ny_sweep_deducts_meal_only_after_full_corrected_session(self):
        self.corrected_open_session_sweep(ny=True)

    def review(self, punch_id, at):
        from api.attendance import preview_correction
        body = CorrectionRequest(employee_id=11, punch_id=punch_id, punched_at=at, note="Verified time")
        result = preview_correction(self.conn, self.shift, str(self.actor), body)
        return result, body.model_copy(update={"review_revision": result["review_revision"]})

    def correction_audits(self):
        self.conn.execute("RESET ROLE")
        count = self.conn.execute("SELECT count(*) FROM audit_log WHERE tenant_id = %s AND action = 'time_entry.correct'",
                                  (self.tenant,)).fetchone()[0]
        self.as_role("app_rw")
        return count

    # spec: F73.ac17
    def test_preview_preserves_original_480_until_approval(self):
        ids = self.session()
        reviewed, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        projection, = reviewed["projections"]
        self.assertEqual(projection["before"]["actual_minutes"], 480)
        self.assertEqual(projection["after"]["actual_minutes"], 465)
        self.assertEqual(projection["after"]["variance_minutes"], -15)
        self.assertEqual(projection["day"], DAY)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries").fetchone()[0], 2)
        self.assertEqual(self.correction_audits(), 0)
        self.assertEqual(board(self.conn, 1, DAY)["rows"][0].actual_minutes, 480)
        correct(self.conn, self.shift, str(self.actor), body)
        row, = board(self.conn, 1, DAY)["rows"]
        self.assertEqual(row.actual_minutes, projection["after"]["actual_minutes"])
        self.as_role("app_employee", 11)
        self.assertEqual(timesheet(self.conn, 11, DAY)["rows"], [row])

    # spec: F73.ac18
    def test_invalid_sequence_never_appends_or_audits(self):
        from api.attendance import preview_correction
        ids = self.session(breaks=True)
        for kind, at in (("clock_in", END + timedelta(minutes=15)), ("clock_in", END),
                         ("break_start", START + timedelta(hours=4)), ("break_end", END + timedelta(hours=1)),
                         ("clock_in", START + timedelta(hours=2))):
            with self.subTest(kind=kind, at=at):
                body = CorrectionRequest(employee_id=11, punch_id=ids[kind], punched_at=at, note="Verify order")
                for call in (preview_correction, correct):
                    with self.assertRaises(AttendanceError) as failure:
                        call(self.conn, self.shift, str(self.actor), body)
                    self.assertEqual(failure.exception.detail["code"], "invalid_punch_order")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM time_entries").fetchone()[0], 4)
        self.assertEqual(board(self.conn, 1, DAY)["rows"][0].actual_minutes, 420)
        self.assertEqual(self.correction_audits(), 0)

    # spec: F73.ac19
    def test_midnight_movement_and_microseconds_match_both_readers(self):
        ids = self.session()
        reviewed, body = self.review(ids["clock_in"], END.replace(hour=0, minute=15, microsecond=123456))
        self.assertTrue(reviewed["date_movement"])
        self.assertEqual({p["day"] for p in reviewed["projections"]}, {DAY, DAY + timedelta(days=1)})
        old, new = reviewed["projections"]
        self.assertIsNone(old["after"]["actual_minutes"])
        self.assertIsNone(old["after"]["variance_minutes"])
        self.assertIsNone(new["before"])
        correct(self.conn, self.shift, str(self.actor), body)
        for projection in reviewed["projections"]:
            row, = board(self.conn, 1, projection["day"])["rows"]
            self.assertEqual(row.actual_minutes, projection["after"]["actual_minutes"])
            self.as_role("app_employee", 11)
            own = timesheet(self.conn, 11, DAY)["rows"]
            self.assertEqual([r for r in own if r.day == row.day], [row])
            self.as_role("app_rw")

    # spec: F73.ac19
    def test_dst_offsets_use_utc_elapsed_and_preserve_precision(self):
        for begin, finish, candidate, minutes in (
            ("2027-03-14T01:30:00-05:00", "2027-03-14T04:30:00-04:00", "2027-03-14T03:00:00-04:00", 90),
            ("2027-11-07T00:30:00-04:00", "2027-11-07T02:30:00-05:00", "2027-11-07T01:30:00-05:00", 60),
        ):
            with self.subTest(begin=begin), self.conn.transaction(force_rollback=True):
                ids = self.session(start=datetime.fromisoformat(begin), end=datetime.fromisoformat(finish))
                reviewed, body = self.review(ids["clock_in"], datetime.fromisoformat(candidate))
                actual = [p for p in reviewed["projections"] if p["after"] and p["after"]["actual_minutes"] is not None]
                self.assertEqual(actual[0]["after"]["actual_minutes"], minutes)
                correct(self.conn, self.shift, str(self.actor), body)
                self.assertEqual(board(self.conn, 1, datetime.fromisoformat(candidate).date())["rows"][0].actual_minutes, minutes)

    # spec: F73.ac20
    # spec: F73.ac21
    def test_changed_peer_proposal_and_schedule_require_new_review(self):
        ids = self.session()
        reviewed, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        _, peer = self.review(ids["clock_out"], END - timedelta(minutes=10))
        correct(self.conn, self.shift, str(self.actor), peer)
        with self.assertRaises(AttendanceError) as stale:
            correct(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(stale.exception.detail["code"], "attendance_changed")
        _, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        with self.assertRaises(AttendanceError) as changed:
            correct(self.conn, self.shift, str(self.actor), body.model_copy(update={"punched_at": START}))
        self.assertEqual(changed.exception.detail["code"], "attendance_changed")
        self.conn.execute("UPDATE shifts SET end_at = end_at + interval '15 minutes' WHERE shift_id = %s", (self.shift,))
        with self.assertRaises(AttendanceError) as schedule:
            correct(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(schedule.exception.detail["code"], "attendance_changed")

    # spec: F73.ac22
    # spec: F73.ac21
    def test_missing_revision_actor_scope_and_recovery_chain(self):
        from api.attendance import correction_chain, preview_correction
        ids = self.session()
        reviewed, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        with self.assertRaises(AttendanceError) as missing:
            correct(self.conn, self.shift, str(self.actor), body.model_copy(update={"review_revision": None}))
        self.assertEqual(missing.exception.detail["code"], "review_required")
        for update in ({"employee_id": 12}, {"punch_id": uuid4()}):
            with self.assertRaises(AttendanceError) as foreign:
                preview_correction(self.conn, self.shift, str(self.actor), body.model_copy(update=update))
            self.assertEqual(foreign.exception.status, 404)
        revised = correct(self.conn, self.shift, str(self.actor), body)
        with self.assertRaises(AttendanceError):
            correct(self.conn, self.shift, str(self.actor), body)
        recovered = correction_chain(self.conn, self.shift, str(self.actor), 11, ids["clock_in"])
        self.assertEqual(recovered["effective_punch"]["id"], revised["id"])
        self.assertEqual(len(recovered["chain"]), 2)

    # spec: F73.ac20
    def test_sweep_after_approval_does_not_resurrect_original_clock_in(self):
        from api.auto_logout import evaluate
        ids = self.session()
        _, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        correct(self.conn, self.shift, str(self.actor), body)
        before = board(self.conn, 1, DAY)["rows"]
        self.assertEqual(evaluate(self.conn, END + timedelta(hours=12))["auto_logged_out"], 0)
        self.assertEqual(board(self.conn, 1, DAY)["rows"], before)

    # spec: F73.ac18
    # spec: F73.ac19
    def test_existing_tie_keeps_capture_order_after_persisting_replacement(self):
        ids = self.session(breaks=True)
        # Two captured break edges at the same microsecond represent a known zero.
        self.conn.execute("RESET ROLE")
        self.conn.execute("ALTER TABLE time_entries DISABLE TRIGGER time_entries_append_only")
        self.conn.execute("UPDATE time_entries SET punched_at = %s WHERE id = %s",
                          (START + timedelta(hours=2, microseconds=123456), ids["break_start"]))
        self.conn.execute("UPDATE time_entries SET punched_at = %s WHERE id = %s",
                          (START + timedelta(hours=2, microseconds=123456), ids["break_end"]))
        self.conn.execute("ALTER TABLE time_entries ENABLE TRIGGER time_entries_append_only")
        self.as_role("app_rw")
        reviewed, body = self.review(ids["break_start"], START + timedelta(hours=2, microseconds=123456))
        correct(self.conn, self.shift, str(self.actor), body)
        row, = board(self.conn, 1, DAY)["rows"]
        self.assertFalse(row.incomplete)
        self.assertEqual(row.actual_minutes, 480)
        self.assertEqual(row.actual_minutes, reviewed["projections"][0]["after"]["actual_minutes"])

    # spec: F73.ac18
    def test_can_repair_incomplete_stream_without_creating_orphan(self):
        ids = self.session(start=END + timedelta(minutes=15), end=END)
        reviewed, body = self.review(ids["clock_in"], START)
        self.assertTrue(reviewed["projections"][-1]["before"]["incomplete"])
        correct(self.conn, self.shift, str(self.actor), body)
        row, = board(self.conn, 1, DAY)["rows"]
        self.assertEqual(row.actual_minutes, 480)
        self.assertFalse(row.incomplete)

    # spec: F73.ac18
    def test_open_session_cannot_hide_newly_broken_break_pair(self):
        from api.attendance import preview_correction
        self.as_role("app_rw")
        ids = {}
        for kind, at in (("clock_in", START), ("break_start", START + timedelta(hours=2)),
                         ("break_end", START + timedelta(hours=3))):
            ids[kind] = self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
            """, (self.tenant, self.shift, kind, at)).fetchone()[0]
        body = CorrectionRequest(employee_id=11, punch_id=ids["break_start"],
                                 punched_at=START + timedelta(hours=4), note="Check open session")
        with self.assertRaises(AttendanceError) as invalid:
            preview_correction(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(invalid.exception.detail["code"], "invalid_punch_order")

    def edges(self, *edges):
        self.as_role("app_rw")
        return [self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
            VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
        """, (self.tenant, self.shift, kind, at)).fetchone()[0] for kind, at in edges]

    def attendance_state(self):
        rows = self.conn.execute("""
            SELECT id, kind, punched_at, corrected_from FROM time_entries
            WHERE tenant_id = %s ORDER BY punched_at, id
        """, (self.tenant,)).fetchall()
        return rows, board(self.conn, 1, DAY)["rows"], self.correction_audits()

    def orphaned_break_end(self):
        # BUG-104: 22:00 clock-in, unpaired 23:00 break-end, 06:00 clock-out.
        _, break_end, _ = self.edges(("clock_in", START), ("break_end", START + timedelta(hours=1)),
                                     ("clock_out", END))
        return CorrectionRequest(employee_id=11, punch_id=break_end, punched_at=START - timedelta(minutes=15),
                                 note="Move break before clock-in")

    # spec: F73.ac48
    def test_preview_flags_break_end_moved_before_clock_in(self):
        from api.attendance import preview_correction
        body = self.orphaned_break_end()
        before = self.attendance_state()
        self.assertTrue(before[1][0].incomplete)
        with self.assertRaises(AttendanceError) as invalid:
            preview_correction(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(invalid.exception.status, 422)
        self.assertEqual(invalid.exception.detail["code"], "invalid_punch_order")
        self.assertEqual(self.attendance_state(), before)

    # spec: F73.ac49
    def test_approval_rejects_orphaning_break_end_and_keeps_attendance(self):
        from api.attendance import _review
        body = self.orphaned_break_end()
        # The pre-fix incomplete-session count is equal (one before, one after). Bind
        # a genuine revision so only sequence validation can stop the approval.
        revision = _review(self.conn, self.shift, body)[0]["review_revision"]
        before = self.attendance_state()
        with self.assertRaises(AttendanceError) as invalid:
            correct(self.conn, self.shift, str(self.actor), body.model_copy(update={"review_revision": revision}))
        self.assertEqual(invalid.exception.status, 422)
        self.assertEqual(invalid.exception.detail["code"], "invalid_punch_order")
        after = self.attendance_state()
        self.assertEqual(after, before)
        self.assertEqual(len(after[0]), 3)
        self.assertTrue(all(row[3] is None for row in after[0]))
        self.assertEqual(after[2], 0)

    # spec: F73.ac50
    def test_unrelated_incomplete_session_permits_valid_edit(self):
        clock_in, _, stray = self.edges(("clock_in", START), ("clock_out", END),
                                        ("break_end", END + timedelta(hours=1)))
        reviewed, body = self.review(clock_in, START + timedelta(minutes=15))
        projections = {p["day"]: p for p in reviewed["projections"]}
        self.assertEqual(projections[DAY]["after"]["actual_minutes"], 465)
        self.assertTrue(projections[DAY + timedelta(days=1)]["before"]["incomplete"])
        self.assertTrue(projections[DAY + timedelta(days=1)]["after"]["incomplete"])
        replacement = correct(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(replacement["corrected_from"], clock_in)
        row, = board(self.conn, 1, DAY)["rows"]
        self.assertEqual(row.actual_minutes, 465)
        self.assertEqual(self.correction_audits(), 1)
        self.assertIn(stray, {r[0] for r in self.attendance_state()[0]})

    # spec: F73.ac19
    def test_known_zero_actual_is_distinct_from_unavailable_or_missing(self):
        self.as_role("app_rw")
        ids = {}
        for kind, at in (("clock_in", START), ("break_start", START), ("break_end", END), ("clock_out", END)):
            ids[kind] = self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
            """, (self.tenant, self.shift, kind, at)).fetchone()[0]
        reviewed, body = self.review(ids["break_start"], START)
        projection, = reviewed["projections"]
        self.assertEqual(projection["after"]["actual_minutes"], 0)
        self.assertEqual(projection["after"]["variance_minutes"], -480)
        correct(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(board(self.conn, 1, DAY)["rows"][0].actual_minutes, 0)

    # spec: F73.ac22
    def test_readonly_actor_check_and_foreign_tenant_reused_employee_are_scoped(self):
        from api.attendance import preview_correction
        ids = self.session()
        _, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        foreign, foreign_actor, _ = self.seed()
        self.as_role("app_ro", tenant=foreign)
        with self.assertRaises(AttendanceError) as missing:
            preview_correction(self.conn, self.shift, str(foreign_actor), body)
        self.assertEqual(missing.exception.status, 404)
        self.as_role("app_ro")
        with self.assertRaises(AttendanceError) as actor:
            preview_correction(self.conn, self.shift, str(foreign_actor), body)
        self.assertEqual(actor.exception.status, 403)
        self.conn.execute("RESET ROLE")
        self.conn.execute("UPDATE tenant_users SET is_active = false WHERE id = %s", (self.actor,))
        self.as_role("app_ro")
        with self.assertRaises(AttendanceError) as inactive:
            preview_correction(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(inactive.exception.status, 403)

    # spec: F73.ac20
    def test_no_show_still_recognizes_clock_in_after_approved_correction(self):
        from api.no_show import evaluate
        ids = self.session()
        _, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        correct(self.conn, self.shift, str(self.actor), body)
        result = evaluate(self.conn, END + timedelta(hours=1))
        self.assertEqual(result["detected"], 0)

    # spec: F73.ac19
    def test_preview_includes_other_shifts_contributing_to_daily_row(self):
        ids = self.session()
        other = self.conn.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT tenant_id, schedule_id, location_id, start_at - interval '12 hours',
                   start_at - interval '10 hours', role FROM shifts WHERE shift_id = %s RETURNING shift_id
        """, (self.shift,)).fetchone()[0]
        self.conn.execute("INSERT INTO shift_assignments (tenant_id, employee_id, shift_id) VALUES (%s, 11, %s)",
                          (self.tenant, other))
        for kind, at in (("clock_in", START - timedelta(hours=12)), ("clock_out", START - timedelta(hours=10))):
            self.conn.execute("""
                INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                VALUES (%s, 11, %s, %s, %s, 'device')
            """, (self.tenant, other, kind, at))
        reviewed, body = self.review(ids["clock_in"], START + timedelta(minutes=15))
        projection, = reviewed["projections"]
        self.assertEqual((projection["before"]["actual_minutes"], projection["after"]["actual_minutes"]), (600, 585))
        self.assertEqual(projection["after"]["scheduled_minutes"], 600)
        correct(self.conn, self.shift, str(self.actor), body)
        self.assertEqual(board(self.conn, 1, DAY)["rows"][0].actual_minutes, 585)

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
        # BUG-111: the designated reviewer is a scheduled manager, distinct from the deciding actor.
        reviewer = add_reviewer(self.conn, self.tenant, 21)
        self.as_role("app_employee", 11)
        body = PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=reviewer)
        recorded = punch(self.conn, 11, body)
        self.assertEqual(punch(self.conn, 11, body), recorded)
        requests = self.conn.execute("""
            SELECT id, status, decided_at, decided_by, manager_id, time_entry_id
            FROM unscheduled_punch_approvals
        """).fetchall()
        self.assertEqual(len(requests), 1)
        request, status, at, actor, manager, entry = requests[0]
        self.assertEqual((status, at, actor, manager, entry), ("pending", None, None, reviewer, recorded["id"]))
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

    # spec: F73.ac51 — An unclosed-break unscheduled session reports null recorded minutes on the board
    # spec: F73.ac52 — The same session is null and incomplete on the timesheet; the day row keeps 480
    # spec: F73.ac53 — A closed-break control keeps its recorded minutes and review label
    def test_unclosed_break_session_reports_null_recorded_minutes_in_both_views(self):
        # BUG-107: 08:00 clock-in, 10:00 break-start, 16:00 clock-out, no break-end.
        local = "2027-04-05T{}:00-04:00"
        cases = (
            # Each case lists its punches, approval status, expected session minutes and label.
            ((("clock_in", "08:00"), ("break_start", "10:00"), ("clock_out", "16:00")),
             "pending", None, "Pending review"),
            ((("clock_in", "08:00"), ("break_start", "10:00"), ("break_end", "10:30"), ("clock_out", "16:00")),
             "approved", 450, "Approved"),
        )
        for punches, status, recorded, label in cases:
            with self.subTest(recorded=recorded), self.conn.transaction(force_rollback=True):
                self.conn.execute("RESET ROLE")
                ids = [self.conn.execute("""
                    INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
                    VALUES (%s, 11, %s, %s, 'device') RETURNING id
                """, (self.tenant, kind, datetime.fromisoformat(local.format(at)))).fetchone()[0]
                    for kind, at in punches]
                self.conn.execute("""
                    INSERT INTO unscheduled_punch_approvals (tenant_id, employee_id, time_entry_id, manager_id, status,
                        decided_at)
                    VALUES (%s, 11, %s, %s, %s, CASE WHEN %s = 'pending' THEN NULL ELSE now() END)
                """, (self.tenant, ids[0], self.actor, status, status))
                self.as_role("app_ro")
                manager, = [r for r in board(self.conn, None, DAY)["rows"] if r.location_id is None]
                self.as_role("app_employee", 11)
                employee, = [r for r in timesheet(self.conn, 11, DAY)["rows"] if r.location_id is None]
                for view, row in (("board", manager), ("timesheet", employee)):
                    session, = row.sessions
                    self.assertEqual(session["clock_in_id"], ids[0], view)
                    self.assertEqual(session["recorded_minutes"], recorded, view)
                    self.assertEqual(session["incomplete"], recorded is None, view)
                    self.assertEqual(row.incomplete, recorded is None, view)
                    self.assertEqual((session["approval_status"], session["review_label"]), (status, label), view)
                    self.assertTrue(row.unscheduled, view)
                    # The aggregate day row keeps its existing total for both fixtures.
                    self.assertEqual(row.actual_minutes, 480 if recorded is None else 450, view)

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
class CorrectionRaceTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.tenant, self.actor, self.shift = TimeEntriesDatabaseTests.seed(self)
        self.conn.commit()

    def scoped(self, role="app_rw", employee=None):
        from data_access.session import open_session_context
        conn = psycopg.connect(DSN)
        open_session_context(conn, role=role, tenant_id=self.tenant, employee_id=employee)
        conn.execute("SET LOCAL statement_timeout = '5s'")
        return conn

    def prepare(self, *, closed=True):
        from api.attendance import preview_correction
        with self.scoped() as conn:
            ids = {}
            edges = [("clock_in", START)] + ([("clock_out", END)] if closed else [])
            for kind, at in edges:
                ids[kind] = conn.execute("""
                    INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
                    VALUES (%s, 11, %s, %s, %s, 'device') RETURNING id
                """, (self.tenant, self.shift, kind, at)).fetchone()[0]
        body = CorrectionRequest(employee_id=11, punch_id=ids["clock_in"], punched_at=START + timedelta(minutes=15),
                                 note="Reviewed session")
        with self.scoped() as conn:
            reviewed = preview_correction(conn, self.shift, str(self.actor), body)
        return ids, body.model_copy(update={"review_revision": reviewed["review_revision"]})

    def assert_waiting(self, pid):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if self.conn.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted)", (pid,)).fetchone()[0]:
                return
            sleep(0.01)
        self.fail("Approval did not wait on the transaction-scoped lock")

    # spec: F73.ac20
    def test_different_punch_correction_serializes_and_unrelated_employee_can_punch(self):
        from api.attendance import preview_correction
        reviewer = add_reviewer(self.conn, self.tenant, 21)
        self.conn.commit()
        ids, body = self.prepare()
        barrier = Barrier(2)
        holder = self.enterContext(self.scoped())
        peer = CorrectionRequest(employee_id=11, punch_id=ids["clock_out"], punched_at=END - timedelta(minutes=10),
                                 note="Peer correction")
        review = preview_correction(holder, self.shift, str(self.actor), peer)
        correct(holder, self.shift, str(self.actor), peer.model_copy(update={"review_revision": review["review_revision"]}))

        def approve():
            with self.scoped() as conn:
                pid = conn.info.backend_pid
                barrier.wait(timeout=3)
                try:
                    correct(conn, self.shift, str(self.actor), body)
                except AttendanceError as error:
                    return pid, error.detail
                return pid, None

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(approve)
            barrier.wait(timeout=3)
            waiting_pid = self.conn.execute("SELECT pid FROM pg_stat_activity WHERE application_name = '' AND wait_event = 'advisory' AND pid <> pg_backend_pid() LIMIT 1").fetchone()
            # Query all waiting sessions if scheduling has not reached the lock yet.
            deadline = monotonic() + 3
            while waiting_pid is None and monotonic() < deadline:
                self.conn.commit()
                sleep(0.01)
                waiting_pid = self.conn.execute("SELECT pid FROM pg_stat_activity WHERE wait_event = 'advisory' AND pid <> pg_backend_pid() LIMIT 1").fetchone()
            self.assertIsNotNone(waiting_pid)
            with self.scoped("app_employee", 12) as other:
                other.execute("SET LOCAL statement_timeout = '500ms'")
                punch(other, 12, PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=reviewer))
            holder.commit()
            _, detail = future.result(timeout=5)
            self.assertEqual(detail["code"], "attendance_changed")

    # spec: F73.ac20
    def test_sweep_waits_for_correction_and_uses_effective_clock_in(self):
        from api.auto_logout import evaluate
        _, body = self.prepare(closed=False)
        holder = self.enterContext(self.scoped())
        correct(holder, self.shift, str(self.actor), body)
        barrier = Barrier(2)
        worker_pid = []

        def sweep():
            with self.scoped() as conn:
                worker_pid.append(conn.info.backend_pid)
                barrier.wait(timeout=3)
                return evaluate(conn, END + timedelta(hours=1))

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(sweep)
            barrier.wait(timeout=3)
            try:
                self.assert_waiting(worker_pid[0])
            finally:
                holder.commit()
            self.assertEqual(future.result(timeout=5)["auto_logged_out"], 1)
        with self.scoped() as conn:
            out = conn.execute("SELECT punched_at FROM time_entries WHERE tenant_id = %s AND kind = 'clock_out'", (self.tenant,)).fetchone()[0]
            self.assertEqual(out, START + timedelta(hours=8, minutes=15))
            with self.assertRaises(AttendanceError) as stale:
                correct(conn, self.shift, str(self.actor), body)
            self.assertEqual(stale.exception.detail["code"], "attendance_changed")

    # spec: F73.ac21
    def test_publication_week_lock_waits_then_recomputes_schedule_inputs(self):
        from api.schedule_publish import publish
        _, body = self.prepare()
        holder = self.enterContext(self.scoped())
        draft = holder.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 1, %s, 'draft') RETURNING schedule_id
        """, (self.tenant, DAY)).fetchone()[0]
        new_shift = holder.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            VALUES (%s, %s, 1, %s, %s, 'Barista') RETURNING shift_id
        """, (self.tenant, draft, START, END + timedelta(minutes=15))).fetchone()[0]
        holder.execute("INSERT INTO shift_assignments (tenant_id, employee_id, shift_id) VALUES (%s, 11, %s)",
                       (self.tenant, new_shift))
        # Isolate publication locking from the compliance matrix exercised by CS-078.
        # The actual publication, snapshots, notifications and supersession still run.
        with patch("api.schedule_publish._check", return_value=[]):
            published = publish(holder, str(self.tenant), str(self.actor), draft)
        self.assertTrue(published["changed"])
        barrier = Barrier(2)
        worker_pid = []

        def approve():
            with self.scoped() as conn:
                worker_pid.append(conn.info.backend_pid)
                barrier.wait(timeout=3)
                try:
                    correct(conn, self.shift, str(self.actor), body)
                except AttendanceError as error:
                    return error.detail

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(approve)
            barrier.wait(timeout=3)
            try:
                self.assert_waiting(worker_pid[0])
            finally:
                holder.commit()
            self.assertEqual(future.result(timeout=5)["code"], "attendance_changed")

    # spec: F73.ac20
    def test_employee_clock_out_invalidates_open_session_review(self):
        _, body = self.prepare(closed=False)
        barrier = Barrier(2)
        holder = self.enterContext(self.scoped("app_employee", 11))
        punch(holder, 11, PunchRequest(kind="clock_out", shift_id=self.shift, request_id=uuid4()))
        worker_pid = []

        def approve():
            with self.scoped() as conn:
                worker_pid.append(conn.info.backend_pid)
                barrier.wait(timeout=3)
                try:
                    correct(conn, self.shift, str(self.actor), body)
                except AttendanceError as error:
                    return error.detail

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(approve)
            barrier.wait(timeout=3)
            try:
                self.assert_waiting(worker_pid[0])
            finally:
                holder.commit()
            self.assertEqual(future.result(timeout=5)["code"], "attendance_changed")

    # spec: F73.ac17
    # spec: F73.ac20
    def test_gateway_preview_is_readonly_and_consistent_during_peer_write(self):
        from api import attendance
        from api.db import GatewayDatabase
        ids, body = self.prepare()
        peer = CorrectionRequest(employee_id=11, punch_id=ids["clock_out"], punched_at=END - timedelta(minutes=10),
                                 note="Concurrent peer")
        with self.scoped() as conn:
            reviewed = attendance.preview_correction(conn, self.shift, str(self.actor), peer)
        peer = peer.model_copy(update={"review_revision": reviewed["review_revision"]})
        self.conn.commit()
        barrier = Barrier(2)
        between = attendance._between
        settings = []

        def pause_snapshot(conn, *args):
            if conn is self.conn:
                settings.append((conn.execute("SHOW transaction_isolation").fetchone()[0],
                                 conn.execute("SHOW transaction_read_only").fetchone()[0]))
                barrier.wait(timeout=3)
                barrier.wait(timeout=3)
            return between(conn, *args)

        gateway = GatewayDatabase()
        pool = Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        with patch.object(gateway, "_pool_for_request", return_value=pool), patch.object(attendance, "_between", side_effect=pause_snapshot):
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(gateway.preview_correction, str(self.tenant), str(self.actor), self.shift, body)
                barrier.wait(timeout=3)
                try:
                    with self.scoped() as writer:
                        correct(writer, self.shift, str(self.actor), peer)
                finally:
                    barrier.wait(timeout=3)
                preview = future.result(timeout=5)
        self.assertEqual(settings, [("repeatable read", "on")])
        self.assertEqual(preview["review_revision"], body.review_revision)
        self.assertEqual(preview["projections"][0]["before"]["actual_minutes"], 480)
        with self.scoped() as conn:
            with self.assertRaises(AttendanceError) as stale:
                correct(conn, self.shift, str(self.actor), body)
            self.assertEqual(stale.exception.detail["code"], "attendance_changed")

    # spec: F73.ac20
    def test_system_punches_after_preview_require_fresh_review(self):
        from api.auto_logout import evaluate
        _, body = self.prepare(closed=False)
        with self.scoped() as writer:
            self.assertEqual(evaluate(writer, END + timedelta(hours=1))["auto_logged_out"], 1)
        with self.scoped() as conn:
            with self.assertRaises(AttendanceError) as stale:
                correct(conn, self.shift, str(self.actor), body)
            self.assertEqual(stale.exception.detail["code"], "attendance_changed")

    # spec: F73.ac20
    # spec: F73.ac21
    def test_direct_approval_cannot_reuse_a_repeatable_read_snapshot(self):
        from data_access.session import open_session_context
        _, body = self.prepare()
        with psycopg.connect(DSN) as conn:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            open_session_context(conn, role="app_rw", tenant_id=self.tenant)
            with self.assertRaises(AttendanceError) as isolation:
                correct(conn, self.shift, str(self.actor), body)
            self.assertEqual(isolation.exception.detail["code"], "review_required")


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
