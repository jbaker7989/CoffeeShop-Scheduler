"""CS-112 — show approval status alongside recorded unscheduled hours.

The session projection tests run offline. The database tests need an explicitly configured,
disposable PostgreSQL at migration head (``DATABASE_URL``); without it they skip before connecting.
Single-connection cases are rollback-only, including the in-transaction migration round trip. The
decision race commits generated fixtures on separate connections and needs a superuser DSN for
the scoped cleanup of the append-only rows it creates.
"""

import sys
import threading
import unittest
from datetime import date
from importlib import import_module
from pathlib import Path
from uuid import UUID, uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

from test_cs111_correction_preview import ZONE, _is_superuser, as_role, local, seed_tenant

from api.attendance import AttendanceError, Punch, ScheduledShift, apply_session_reviews, calculate_variance

DAY = date(2027, 4, 5)
SHIFT = uuid4()


def punch(index, kind, at, *, shift=None, employee=11, location=None):
    return Punch(UUID(int=index), employee, shift, kind, at, location)


class SessionProjectionTests(unittest.TestCase):
    # spec: F73.ac27
    def test_sessions_keep_their_own_identity_origin_date_and_minutes(self):
        other_day = uuid4()
        rows = calculate_variance(
            [ScheduledShift(SHIFT, 11, 1, local(4, 5, 9), local(4, 5, 13)),
             ScheduledShift(other_day, 11, 1, local(4, 4, 9), local(4, 4, 13))],
            [punch(1, "clock_in", local(4, 5, 9), shift=SHIFT, location=1),
             punch(2, "clock_out", local(4, 5, 13), shift=SHIFT, location=1),
             punch(3, "clock_in", local(4, 5, 14)), punch(4, "clock_out", local(4, 5, 16)),
             punch(5, "clock_in", local(4, 5, 22)), punch(6, "clock_out", local(4, 6, 2)),
             punch(7, "clock_in", local(4, 5, 17), shift=other_day, location=1)],
            ZONE,
        )
        scheduled = next(r for r in rows if r.day == DAY and r.location_id == 1)
        unlinked = next(r for r in rows if r.day == DAY and r.location_id is None)
        self.assertEqual([(s.clock_in_id, s.origin, s.recorded_minutes, s.incomplete) for s in scheduled.sessions], [
            (UUID(int=1), "scheduled", 240, False),
            (UUID(int=7), "off_schedule_day", None, True),
        ])
        self.assertEqual([(s.clock_in_id, s.origin, s.recorded_minutes) for s in unlinked.sessions], [
            (UUID(int=3), "unscheduled", 120), (UUID(int=5), "unscheduled", 240),
        ])
        self.assertEqual(unlinked.actual_minutes, 360)
        self.assertEqual(unlinked.sessions[1].clock_out_at, local(4, 6, 2))
        self.assertFalse(any(r.day == date(2027, 4, 6) for r in rows))

    # spec: F73.ac26
    # spec: F73.ac28
    def test_reviews_attach_by_exact_clock_in_and_the_employee_view_omits_the_actor(self):
        actor, approval = uuid4(), uuid4()
        row, = calculate_variance([], [
            punch(1, "clock_in", local(4, 5, 8)), punch(2, "clock_out", local(4, 5, 16)),
            punch(3, "clock_in", local(4, 5, 18)), punch(4, "clock_out", local(4, 5, 19)),
            punch(5, "clock_in", local(4, 5, 21)),
        ], ZONE)
        decided = local(4, 6, 9)
        reviews = {UUID(int=3): {"id": approval, "status": "rejected", "decided_at": decided, "decided_by": actor}}
        manager, = apply_session_reviews([row], reviews, include_actor=True)
        self.assertEqual([s.review for s in manager.sessions], [
            {"status": "none", "approval_id": None, "decided_at": None, "decided_by": None},
            {"status": "rejected", "approval_id": approval, "decided_at": decided, "decided_by": actor},
            {"status": "none", "approval_id": None, "decided_at": None, "decided_by": None},
        ])
        self.assertEqual([s.recorded_minutes for s in manager.sessions], [480, 60, None])
        self.assertEqual(manager.actual_minutes, 540)
        employee, = apply_session_reviews([row], reviews, include_actor=False)
        self.assertEqual(employee.sessions[1].review, {"status": "rejected", "decided_at": decided})

    # spec: F73.ac28 — BUG-107: an open break makes the session's own minutes unavailable
    def test_an_unclosed_break_nulls_session_minutes_but_keeps_the_row_aggregate(self):
        row, = calculate_variance([], [
            punch(1, "clock_in", local(4, 5, 8)), punch(2, "break_start", local(4, 5, 10)),
            punch(3, "clock_out", local(4, 5, 16)),
            punch(4, "clock_in", local(4, 5, 17)), punch(5, "clock_out", local(4, 5, 19)),
        ], ZONE)
        reviews = {UUID(int=4): {"id": uuid4(), "status": "approved", "decided_at": None, "decided_by": None}}
        for include_actor in (True, False):
            view, = apply_session_reviews([row], reviews, include_actor=include_actor)
            self.assertEqual([(s.recorded_minutes, s.incomplete, s.review["status"]) for s in view.sessions],
                             [(None, True, "none"), (120, False, "approved")])
            self.assertEqual((view.actual_minutes, view.incomplete), (600, True))

    # spec: F73.ac27
    def test_only_unlinked_sessions_carry_a_review(self):
        rows = calculate_variance([ScheduledShift(SHIFT, 11, 1, local(4, 5, 9), local(4, 5, 13))], [
            punch(1, "clock_in", local(4, 5, 9), shift=SHIFT, location=1),
            punch(2, "clock_out", local(4, 5, 13), shift=SHIFT, location=1),
        ], ZONE)
        row, = apply_session_reviews(rows, {UUID(int=1): {"id": uuid4(), "status": "approved",
                                                          "decided_at": None, "decided_by": None}},
                                     include_actor=True)
        self.assertIsNone(row.sessions[0].review)


def seed(conn):
    tenant, (actor, other_actor), shift = seed_tenant(conn)
    for employee in (13, 14):
        conn.execute("""
            INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, first_name)
            VALUES (%s, %s, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, 'Test')
        """, (tenant, employee))
    return tenant, actor, other_actor, shift


def unscheduled_session(conn, tenant, employee, start, end, manager, *, approval=True):
    """Record an unlinked session as raw device punches plus the employee's pending approval."""
    conn.execute("RESET ROLE")
    clock_in = conn.execute("""
        INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
        VALUES (%s, %s, 'clock_in', %s, 'device') RETURNING id
    """, (tenant, employee, start)).fetchone()[0]
    if end is not None:
        conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
            VALUES (%s, %s, 'clock_out', %s, 'device')
        """, (tenant, employee, end))
    if not approval:
        return clock_in, None
    approval_id = conn.execute("""
        INSERT INTO unscheduled_punch_approvals (tenant_id, employee_id, time_entry_id, manager_id)
        VALUES (%s, %s, %s, %s) RETURNING id
    """, (tenant, employee, clock_in, manager)).fetchone()[0]
    return clock_in, approval_id


@unittest.skipUnless(psycopg and __import__("test_cs111_correction_preview").DSN,
                     "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class SessionReviewDatabaseTests(unittest.TestCase):
    def setUp(self):
        from test_cs111_correction_preview import DSN

        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.conn.execute("RESET ROLE")
        self.tenant, self.actor, self.other_actor, self.shift = seed(self.conn)

    def decide(self, approval_id, decision, actor=None):
        from api.attendance import decide_unscheduled

        as_role(self.conn, "app_rw", self.tenant)
        with self.conn.transaction():
            return decide_unscheduled(self.conn, approval_id, str(actor or self.actor), decision)

    def board_rows(self, day=DAY, employee=None):
        from api.attendance import board

        as_role(self.conn, "app_ro", self.tenant)
        return [r for r in board(self.conn, None, day)["rows"] if employee in (None, r.employee_id)]

    def timesheet_rows(self, employee, week=DAY):
        from api.attendance import timesheet

        as_role(self.conn, "app_employee", self.tenant, employee)
        return timesheet(self.conn, employee, week)["rows"]

    def audit_rows(self, approval_id):
        self.conn.execute("RESET ROLE")
        return self.conn.execute("""
            SELECT actor_id, action, before->>'status', after->>'status', after->>'decided_by'
            FROM audit_log WHERE tenant_id = %s AND target_id = %s
        """, (self.tenant, approval_id)).fetchall()

    # spec: F73.ac26
    def test_pending_approved_and_rejected_sessions_all_keep_480_recorded_minutes(self):
        fixtures = {}
        # Employee 11 also holds the fixture's scheduled shift, so these use the unassigned staff.
        for employee, decision in ((12, None), (13, "approve"), (14, "reject")):
            clock_in, approval = unscheduled_session(self.conn, self.tenant, employee, local(4, 5, 22),
                                                     local(4, 6, 6), self.actor)
            if decision:
                self.decide(approval, decision)
            fixtures[employee] = clock_in
        for employee, status in ((12, "pending"), (13, "approved"), (14, "rejected")):
            with self.subTest(status=status):
                row, = self.board_rows(employee=employee)
                session, = row.sessions
                self.assertEqual((row.actual_minutes, session.recorded_minutes), (480, 480))
                self.assertEqual((session.clock_in_id, session.origin), (fixtures[employee], "unscheduled"))
                self.assertEqual(session.review["status"], status)
                own, = self.timesheet_rows(employee)
                self.assertEqual(own.sessions[0].review["status"], status)
                self.assertEqual(own.actual_minutes, 480)
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute("""
            SELECT count(*) FROM time_entries WHERE tenant_id = %s AND corrected_from IS NULL
        """, (self.tenant,)).fetchone()[0], 6)

    # spec: F73.ac27
    def test_two_unscheduled_sessions_and_a_scheduled_one_keep_separate_statuses(self):
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
            VALUES (%s, 11, %s, 'clock_in', %s, 'device'), (%s, 11, %s, 'clock_out', %s, 'device')
        """, (self.tenant, self.shift, local(4, 5, 22), self.tenant, self.shift, local(4, 6, 6)))
        day_in, day_approval = unscheduled_session(self.conn, self.tenant, 11, local(4, 5, 13),
                                                   local(4, 5, 17), self.actor)
        night_in, _ = unscheduled_session(self.conn, self.tenant, 11, local(4, 5, 18), local(4, 6, 0, 30),
                                          self.actor)
        other_in, other_approval = unscheduled_session(self.conn, self.tenant, 12, local(4, 5, 13),
                                                       local(4, 5, 17), self.actor)
        self.decide(day_approval, "approve")
        self.decide(other_approval, "reject")
        rows = {r.location_id: r for r in self.board_rows(employee=11)}
        self.assertEqual(rows[1].sessions[0].origin, "scheduled")
        self.assertIsNone(rows[1].sessions[0].review)
        self.assertEqual(rows[1].actual_minutes, 480)
        unlinked = rows[None]
        self.assertEqual([(s.clock_in_id, s.recorded_minutes, s.review["status"]) for s in unlinked.sessions],
                         [(day_in, 240, "approved"), (night_in, 390, "pending")])
        self.assertEqual(unlinked.actual_minutes, 630)
        self.assertEqual(self.board_rows(date(2027, 4, 6), employee=11), [])
        self.assertNotIn(other_in, [s.clock_in_id for s in unlinked.sessions])

    # spec: F73.ac28
    def test_legacy_incomplete_and_missing_records_show_explicit_states(self):
        self.conn.execute("RESET ROLE")
        legacy_in, legacy = unscheduled_session(self.conn, self.tenant, 12, local(4, 5, 8), local(4, 5, 12),
                                                self.actor)
        self.conn.execute("""
            UPDATE unscheduled_punch_approvals SET status = 'approved', decided_at = %s WHERE id = %s
        """, (local(4, 5, 13), legacy))
        missing_in, _ = unscheduled_session(self.conn, self.tenant, 12, local(4, 5, 13), local(4, 5, 14),
                                            self.actor, approval=False)
        open_in, _ = unscheduled_session(self.conn, self.tenant, 12, local(4, 5, 22), None, self.actor)
        row, = self.board_rows(employee=12)
        sessions = {s.clock_in_id: s for s in row.sessions}
        self.assertEqual(sessions[legacy_in].review,
                         {"status": "approved", "approval_id": legacy, "decided_at": local(4, 5, 13),
                          "decided_by": None})
        self.assertEqual(sessions[missing_in].review["status"], "none")
        self.assertEqual((sessions[open_in].recorded_minutes, sessions[open_in].review["status"]), (None, "pending"))
        own, = self.timesheet_rows(12)
        for session in own.sessions:
            self.assertEqual(set(session.review), {"status", "decided_at"})

    # spec: F73.ac28 — BUG-107: both projections null an incomplete session's minutes
    def test_an_unclosed_break_is_incomplete_in_both_projections(self):
        clock_in, _ = unscheduled_session(self.conn, self.tenant, 12, local(4, 5, 8), local(4, 5, 16), self.actor)
        self.conn.execute("""
            INSERT INTO time_entries (tenant_id, employee_id, kind, punched_at, source)
            VALUES (%s, 12, 'break_start', %s, 'device')
        """, (self.tenant, local(4, 5, 10)))
        for row in (self.board_rows(employee=12)[0], self.timesheet_rows(12)[0]):
            session, = row.sessions
            self.assertEqual((session.clock_in_id, session.recorded_minutes, session.incomplete), (clock_in, None, True))
            self.assertEqual(session.review["status"], "pending")
            self.assertEqual((row.actual_minutes, row.incomplete), (480, True))

    # spec: F73.ac29
    def test_a_decision_records_actor_time_and_one_audit_row_and_retries_are_idempotent(self):
        _, approval = unscheduled_session(self.conn, self.tenant, 11, local(4, 5, 22), local(4, 6, 6), self.actor)
        first = self.decide(approval, "approve", self.other_actor)
        self.assertEqual((first["status"], first["decided_by"], first["replayed"]),
                         ("approved", self.other_actor, False))
        self.assertIsNotNone(first["decided_at"])
        again = self.decide(approval, "approve", self.actor)
        self.assertEqual((again["decided_by"], again["decided_at"], again["replayed"]),
                         (self.other_actor, first["decided_at"], True))
        with self.assertRaises(AttendanceError) as conflict:
            self.decide(approval, "reject")
        self.assertEqual((conflict.exception.status, conflict.exception.code), (409, "decision_conflict"))
        self.assertEqual(conflict.exception.extra["decision"]["status"], "approved")
        self.assertEqual(conflict.exception.extra["decision"]["decided_by"], self.other_actor)
        self.assertEqual(self.audit_rows(approval), [
            (self.other_actor, "unscheduled_punch.decide", "pending", "approved", str(self.other_actor)),
        ])

    # spec: F73.ac30
    def test_authorization_and_row_security_deny_forged_decisions_and_reads(self):
        own_in, approval = unscheduled_session(self.conn, self.tenant, 11, local(4, 5, 22), local(4, 6, 6),
                                               self.actor)
        foreign_tenant, foreign_actor, _, _ = seed(self.conn)
        _, foreign = unscheduled_session(self.conn, foreign_tenant, 11, local(4, 5, 22), local(4, 6, 6),
                                         foreign_actor)
        for approval_id in (foreign, uuid4()):
            with self.subTest(approval_id=approval_id), self.assertRaises(AttendanceError) as missing:
                self.decide(approval_id, "approve")
            self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(AttendanceError) as forbidden:
            self.decide(approval, "approve", actor=uuid4())
        self.assertEqual(forbidden.exception.status, 403)
        self.conn.execute("RESET ROLE")
        staff = self.conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role, employee_id)
            VALUES (%s, 'staff@example.test', 'fixture-only', 'staff', 11) RETURNING id
        """, (self.tenant,)).fetchone()[0]
        with self.assertRaises(AttendanceError) as staff_denied:
            self.decide(approval, "approve", actor=staff)
        self.assertEqual(staff_denied.exception.status, 403)

        as_role(self.conn, "app_rw", self.tenant)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            self.conn.execute("UPDATE unscheduled_punch_approvals SET status = 'approved' WHERE id = %s", (approval,))

        as_role(self.conn, "app_employee", self.tenant, 11)
        for columns, values in (
            ("status, decided_at", "'approved', now()"),
            ("decided_by", f"'{self.actor}'"),
        ):
            with self.subTest(columns=columns), self.assertRaises(psycopg.errors.InsufficientPrivilege), \
                    self.conn.transaction():
                self.conn.execute(f"""
                    INSERT INTO unscheduled_punch_approvals
                        (tenant_id, employee_id, time_entry_id, manager_id, {columns})
                    VALUES (%s, 11, %s, %s, {values})
                """, (self.tenant, uuid4(), self.actor))
        self.assertEqual(self.conn.execute("SELECT time_entry_id FROM unscheduled_punch_approvals").fetchall(),
                         [(own_in,)])
        as_role(self.conn, "app_employee", self.tenant, 12)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM unscheduled_punch_approvals").fetchone()[0], 0)
        self.assertEqual(self.audit_rows(approval), [])

    # spec: F73.ac30
    def test_an_employee_unscheduled_clock_in_still_files_a_pending_request(self):
        from api.attendance import punch as record
        from api.attendance_request import PunchRequest

        as_role(self.conn, "app_employee", self.tenant, 11)
        clock_in = record(self.conn, 11, PunchRequest(kind="clock_in", manager_id=self.actor))
        status, decided_by = self.conn.execute("""
            SELECT status, decided_by FROM unscheduled_punch_approvals WHERE time_entry_id = %s
        """, (clock_in["id"],)).fetchone()
        self.assertEqual((status, decided_by), ("pending", None))


@unittest.skipUnless(psycopg and __import__("test_cs111_correction_preview").DSN,
                     "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class DecisionMigrationTests(unittest.TestCase):
    # spec: F73.ac31
    def test_round_trip_keeps_historic_decisions_audit_and_restores_the_actor_column(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine
        from test_cs111_correction_preview import DSN

        migration = import_module("db.migrations.versions.0063_cs112_unscheduled_decision_actor")
        self.assertEqual(migration.down_revision, "0061")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            raw = conn.connection.driver_connection
            try:
                tenant, actor, _, _ = seed(raw)
                _, pending = unscheduled_session(raw, tenant, 11, local(4, 5, 22), local(4, 6, 6), actor)
                _, legacy = unscheduled_session(raw, tenant, 12, local(4, 5, 22), local(4, 6, 6), actor)
                raw.execute("UPDATE unscheduled_punch_approvals SET status = 'rejected', decided_at = %s "
                            "WHERE id = %s", (local(4, 6, 7), legacy))
                _, current = unscheduled_session(raw, tenant, 13, local(4, 5, 22), local(4, 6, 6), actor)
                raw.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
                raw.execute("SELECT * FROM public.decide_unscheduled_punch_approval(%s, 'approved', %s)",
                            (current, actor))

                migration.downgrade()
                states = {row[0]: row[1:] for row in raw.execute("""
                    SELECT id, status, decided_at IS NOT NULL FROM unscheduled_punch_approvals
                    WHERE tenant_id = %s
                """, (tenant,)).fetchall()}
                self.assertEqual(states, {pending: ("pending", False), legacy: ("rejected", True),
                                          current: ("approved", True)})
                self.assertEqual(raw.execute("""
                    SELECT count(*) FROM audit_log WHERE tenant_id = %s AND action = 'unscheduled_punch.decide'
                """, (tenant,)).fetchone()[0], 1)
                privileges = raw.execute("""
                    SELECT has_table_privilege('app_rw', 'public.unscheduled_punch_approvals', 'UPDATE'),
                           to_regprocedure('public.decide_unscheduled_punch_approval(uuid,text,uuid)') IS NULL,
                           EXISTS (SELECT 1 FROM information_schema.columns
                                   WHERE table_name = 'unscheduled_punch_approvals' AND column_name = 'decided_by')
                """).fetchone()
                self.assertEqual(privileges, (True, True, False))

                migration.upgrade()
                self.assertEqual(raw.execute("""
                    SELECT count(*) FROM unscheduled_punch_approvals WHERE tenant_id = %s AND decided_by IS NULL
                """, (tenant,)).fetchone()[0], 3)
                raw.execute("SELECT * FROM public.decide_unscheduled_punch_approval(%s, 'rejected', %s)",
                            (pending, actor))
                self.assertEqual(raw.execute("SELECT decided_by FROM unscheduled_punch_approvals WHERE id = %s",
                                             (pending,)).fetchone()[0], actor)
                security = raw.execute("""
                    SELECT relrowsecurity, relforcerowsecurity,
                           has_table_privilege('app_rw', oid, 'UPDATE'),
                           has_column_privilege('app_employee', oid, 'status', 'INSERT'),
                           has_column_privilege('app_employee', oid, 'time_entry_id', 'INSERT'),
                           (SELECT confdeltype FROM pg_constraint
                            WHERE conrelid = 'public.unscheduled_punch_approvals'::regclass
                              AND conname = 'unscheduled_punch_approvals_decided_by_fkey')
                    FROM pg_class WHERE oid = 'public.unscheduled_punch_approvals'::regclass
                """).fetchone()
                self.assertEqual(security, (True, True, False, False, True, "a"))
            finally:
                conn.rollback()


@unittest.skipUnless(psycopg and __import__("test_cs111_correction_preview").DSN,
                     "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class DecisionRaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _is_superuser():
            raise unittest.SkipTest("race tests need a superuser DSN to clean up committed append-only fixtures")

    def setUp(self):
        from test_cs111_correction_preview import DSN

        self.dsn = DSN
        with psycopg.connect(DSN) as conn:
            self.tenant, self.actor, self.other_actor, _ = seed(conn)
            _, self.approval = unscheduled_session(conn, self.tenant, 11, local(4, 5, 22), local(4, 6, 6),
                                                   self.actor)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        with psycopg.connect(self.dsn) as conn, conn.transaction():
            conn.execute("SET LOCAL session_replication_role = replica")
            for table in ("audit_log", "unscheduled_punch_approvals", "time_entries", "shift_assignments",
                          "shifts", "schedules", "tenant_users", "employees", "stores"):
                conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (self.tenant,))
            conn.execute("DELETE FROM tenants WHERE id = %s", (self.tenant,))

    def race(self, first, second):
        """Hold the approval row lock, queue both decisions behind it, then release."""
        from api.attendance import decide_unscheduled

        locked, release = threading.Event(), threading.Event()

        def holder():
            with psycopg.connect(self.dsn) as conn, conn.transaction():
                conn.execute("SELECT 1 FROM unscheduled_punch_approvals WHERE id = %s FOR UPDATE", (self.approval,))
                locked.set()
                release.wait(30)

        results = {}

        def decide(name, actor, decision):
            try:
                with psycopg.connect(self.dsn) as conn, conn.transaction():
                    conn.execute("SET LOCAL lock_timeout = '20s'")
                    as_role(conn, "app_rw", self.tenant)
                    results[name] = ("ok", decide_unscheduled(conn, self.approval, str(actor), decision))
            except Exception as exc:  # the outcome under test is the exception type
                results[name] = ("error", exc)

        hold = threading.Thread(target=holder)
        hold.start()
        self.assertTrue(locked.wait(10))
        threads = [threading.Thread(target=decide, args=("a", self.actor, first)),
                   threading.Thread(target=decide, args=("b", self.other_actor, second))]
        for thread in threads:
            thread.start()
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            for _ in range(200):
                if conn.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                                "AND datname = current_database()").fetchone()[0] >= 2:
                    break
                threading.Event().wait(0.05)
        release.set()
        for thread in (*threads, hold):
            thread.join(30)
        with psycopg.connect(self.dsn) as conn:
            audits = conn.execute("SELECT count(*) FROM audit_log WHERE tenant_id = %s AND target_id = %s",
                                  (self.tenant, self.approval)).fetchone()[0]
        return results, audits

    # spec: F73.ac29
    def test_concurrent_same_decisions_make_one_transition_and_one_audit_row(self):
        results, audits = self.race("approve", "approve")
        self.assertEqual({kind for kind, _ in results.values()}, {"ok"}, results)
        self.assertEqual(sorted(value["replayed"] for _, value in results.values()), [False, True])
        self.assertEqual(len({value["decided_by"] for _, value in results.values()}), 1)
        self.assertEqual(audits, 1)

    # spec: F73.ac29
    def test_concurrent_opposite_decisions_keep_the_first_actor_and_time(self):
        results, audits = self.race("approve", "reject")
        outcomes = sorted(kind for kind, _ in results.values())
        self.assertEqual(outcomes, ["error", "ok"], results)
        winner = next(value for kind, value in results.values() if kind == "ok")
        loser = next(value for kind, value in results.values() if kind == "error")
        self.assertEqual(loser.code, "decision_conflict")
        self.assertEqual(loser.extra["decision"]["decided_by"], winner["decided_by"])
        self.assertEqual(loser.extra["decision"]["decided_at"], winner["decided_at"])
        self.assertEqual(audits, 1)


if __name__ == "__main__":
    unittest.main()
