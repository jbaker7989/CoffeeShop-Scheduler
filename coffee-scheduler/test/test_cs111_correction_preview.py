"""CS-111 — preview and approve the same attendance correction.

The pure projection tests run offline. The database tests need an explicitly configured,
disposable PostgreSQL at migration head (``DATABASE_URL``); without it they skip before connecting.
Single-connection cases are rollback-only. The race cases need committed fixtures on separate
connections, so they additionally require a superuser DSN for the scoped cleanup of the
append-only rows they create (every row is keyed by a generated tenant UUID).
"""

import os
import sys
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

from api.attendance import AttendanceError, Punch, ScheduledShift, correction_impact

ZONE = ZoneInfo("America/New_York")
DSN = os.environ.get("DATABASE_URL", "").strip().replace("postgresql+psycopg://", "postgresql://")
SHIFT = uuid4()
DAY = date(2027, 4, 5)


def local(month, day, hour=0, minute=0, *, year=2027, fold=0):
    return datetime(year, month, day, hour, minute, tzinfo=ZONE, fold=fold)


def stream(*events, shift=SHIFT, employee=11, location=1):
    return [
        Punch(UUID(int=index), employee, shift, kind, at, location)
        for index, (kind, at) in enumerate(events, start=1)
    ]


def projection(scheduled, actual, *, incomplete=False, unscheduled=False):
    return {
        "scheduled_minutes": scheduled, "actual_minutes": actual,
        "variance_minutes": None if actual is None else actual - scheduled,
        "incomplete": incomplete, "unscheduled": unscheduled,
    }


OVERNIGHT = ScheduledShift(SHIFT, 11, 1, local(4, 5, 22), local(4, 6, 6))


class CorrectionImpactTests(unittest.TestCase):
    # spec: F73.ac19
    def test_overnight_adjustment_projects_before_and_after_for_the_business_day(self):
        punches = stream(("clock_in", local(4, 5, 22)), ("clock_out", local(4, 6, 6)))
        impact = correction_impact([OVERNIGHT], punches, ZONE, punches[0].id, local(4, 5, 22, 15))
        self.assertIsNone(impact.validation)
        self.assertFalse(impact.date_moved)
        self.assertEqual(impact.rows, [{
            "business_date": DAY, "location_id": 1,
            "before": projection(480, 480), "after": projection(480, 465),
        }])

    # spec: F73.ac19
    def test_other_streams_on_the_same_row_are_included_and_other_rows_are_not(self):
        second = uuid4()
        punches = stream(("clock_in", local(4, 5, 6)), ("clock_out", local(4, 5, 10))) + [
            Punch(uuid4(), 11, second, "clock_in", local(4, 5, 12), 1),
            Punch(uuid4(), 11, second, "clock_out", local(4, 5, 14), 1),
            Punch(uuid4(), 12, None, "clock_in", local(4, 5, 12), None),
        ]
        shifts = [ScheduledShift(SHIFT, 11, 1, local(4, 5, 6), local(4, 5, 10)),
                  ScheduledShift(second, 11, 1, local(4, 5, 12), local(4, 5, 14))]
        impact = correction_impact(shifts, punches, ZONE, punches[1].id, local(4, 5, 9, 30))
        self.assertEqual(impact.rows, [{
            "business_date": DAY, "location_id": 1,
            "before": projection(360, 360), "after": projection(360, 330),
        }])

    # spec: F73.ac20
    def test_audit_reproduction_and_invalid_orders_are_not_approvable(self):
        in_, bs, be, out = local(4, 5, 22), local(4, 6, 1), local(4, 6, 1, 30), local(4, 6, 6)
        punches = stream(("clock_in", in_), ("break_start", bs), ("break_end", be), ("clock_out", out))
        cases = {
            "clock-in after clock-out (480-minute audit)": (0, local(4, 6, 6, 15), "invalid_punch_order"),
            "reversed break": (2, local(4, 6, 0, 30), "invalid_punch_order"),
            "break before the session": (1, local(4, 5, 21, 30), "break_outside_session"),
            "break end after clock-out": (2, local(4, 6, 7), "break_outside_session"),
            "zero-duration session": (3, in_, "zero_duration_session"),
            "new tie with another punch": (1, in_, "ambiguous_timestamp_tie"),
        }
        for name, (index, proposed, code) in cases.items():
            with self.subTest(name):
                impact = correction_impact([OVERNIGHT], punches, ZONE, punches[index].id, proposed)
                self.assertEqual(impact.validation, code)
                self.assertEqual(impact.rows[0]["before"], projection(480, 450))

    # spec: F73.ac20
    def test_repairing_or_keeping_an_existing_incomplete_stream_is_allowed(self):
        broken = stream(("clock_in", local(4, 5, 22)), ("clock_out", local(4, 5, 21)))
        repaired = correction_impact([OVERNIGHT], broken, ZONE, broken[1].id, local(4, 6, 6))
        self.assertIsNone(repaired.validation)
        self.assertEqual(repaired.rows[0]["after"], projection(480, 480))
        self.assertTrue(repaired.rows[0]["before"]["incomplete"])

        open_only = stream(("clock_in", local(4, 5, 22)))
        moved = correction_impact([OVERNIGHT], open_only, ZONE, open_only[0].id, local(4, 5, 22, 5))
        self.assertIsNone(moved.validation)
        self.assertEqual(moved.rows[0]["after"], projection(480, None, incomplete=True))

    # spec: F73.ac20 — BUG-104: trading an incomplete session for a newly orphaned break is rejected
    def test_a_legacy_unpaired_break_cannot_be_moved_outside_its_session(self):
        punches = stream(("clock_in", local(4, 5, 22)), ("break_end", local(4, 5, 23)), ("clock_out", local(4, 6, 6)))
        impact = correction_impact([OVERNIGHT], punches, ZONE, punches[1].id, local(4, 5, 21, 45))
        self.assertEqual(impact.validation, "break_outside_session")

    # spec: F73.ac20 — BUG-104: completing one session by breaking another is rejected
    def test_closing_an_open_session_by_breaking_a_complete_one_is_rejected(self):
        punches = stream(("clock_in", local(4, 5, 22)), ("clock_out", local(4, 6, 2)), ("clock_in", local(4, 6, 3)))
        impact = correction_impact([OVERNIGHT], punches, ZONE, punches[1].id, local(4, 6, 6))
        self.assertEqual(impact.validation, "invalid_punch_order")

    # spec: F73.ac20 — BUG-104: an unrelated existing incomplete session does not block a valid edit
    def test_an_unrelated_incomplete_session_still_permits_a_valid_edit(self):
        punches = stream(("clock_in", local(4, 5, 22)), ("break_end", local(4, 5, 23)), ("clock_out", local(4, 6, 6)))
        impact = correction_impact([OVERNIGHT], punches, ZONE, punches[2].id, local(4, 6, 5, 30))
        self.assertIsNone(impact.validation)
        self.assertEqual(impact.rows[0]["after"], projection(480, 450, incomplete=True))

    # spec: F73.ac21
    def test_moving_a_session_over_local_midnight_lists_both_business_dates(self):
        punches = stream(("clock_in", local(4, 5, 23, 50)), ("clock_out", local(4, 6, 6)))
        impact = correction_impact([OVERNIGHT], punches, ZONE, punches[0].id, local(4, 6, 0, 10))
        self.assertIsNone(impact.validation)
        self.assertTrue(impact.date_moved)
        self.assertEqual(impact.rows, [
            {"business_date": DAY, "location_id": 1,
             "before": projection(480, 370), "after": projection(480, None)},
            {"business_date": date(2027, 4, 6), "location_id": 1,
             "before": None, "after": projection(0, 350, unscheduled=True)},
        ])

    # spec: F73.ac21
    def test_dst_corrections_use_elapsed_utc_time_and_distinguish_repeated_hours(self):
        fall = ScheduledShift(SHIFT, 11, 1, local(11, 6, 22), local(11, 7, 6))
        punches = stream(("clock_in", local(11, 6, 22)), ("clock_out", local(11, 7, 6)))
        for fold, minutes in ((0, 210), (1, 270)):
            with self.subTest(fold=fold):
                impact = correction_impact([fall], punches, ZONE, punches[1].id, local(11, 7, 1, 30, fold=fold))
                self.assertEqual(impact.rows[0]["before"], projection(540, 540))
                self.assertEqual(impact.rows[0]["after"], projection(540, minutes))

        spring = ScheduledShift(SHIFT, 11, 1, local(3, 13, 22), local(3, 14, 6))
        punches = stream(("clock_in", local(3, 13, 22)), ("clock_out", local(3, 14, 6)))
        impact = correction_impact([spring], punches, ZONE, punches[0].id, local(3, 13, 23))
        self.assertEqual((impact.rows[0]["before"], impact.rows[0]["after"]),
                         (projection(420, 420), projection(420, 360)))

    # spec: F73.ac20
    def test_unknown_target_or_naive_proposal_fails_loud(self):
        punches = stream(("clock_in", local(4, 5, 22)))
        with self.assertRaises(ValueError):
            correction_impact([OVERNIGHT], punches, ZONE, uuid4(), local(4, 5, 22, 5))
        with self.assertRaises(ValueError):
            correction_impact([OVERNIGHT], punches, ZONE, punches[0].id, datetime(2027, 4, 5, 22, 5))


def seed_tenant(conn, *, start=None, end=None, timezone="America/New_York"):
    """Create a synthetic tenant with one published overnight shift assigned to employee 11."""
    start = start or local(4, 5, 22)
    end = end or local(4, 6, 6)
    tenant = uuid4()
    conn.execute(
        "INSERT INTO tenants (id, slug, name, status, timezone) VALUES (%s, %s, 'CS-111 test', 'active', %s)",
        (tenant, f"cs111-{tenant.hex}", timezone),
    )
    conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
    for employee in (11, 12):
        conn.execute("""
            INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, first_name)
            VALUES (%s, %s, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, 'Test')
        """, (tenant, employee))
    actors = [conn.execute("""
        INSERT INTO tenant_users (tenant_id, email, password_hash, role)
        VALUES (%s, %s, 'fixture-only', 'manager') RETURNING id
    """, (tenant, f"manager{n}@example.test")).fetchone()[0] for n in (1, 2)]
    week = start.date() - timedelta(days=start.date().weekday())
    shift = conn.execute("""
        WITH schedule AS (
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 1, %s, 'published') RETURNING tenant_id, schedule_id
        )
        INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
        SELECT tenant_id, schedule_id, 1, %s, %s, 'Barista' FROM schedule RETURNING shift_id
    """, (tenant, week, start, end)).fetchone()[0]
    conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, 11)",
                 (tenant, shift))
    return tenant, actors, shift


def insert_punch(conn, tenant, shift, kind, at, employee=11, source="device"):
    return conn.execute("""
        INSERT INTO time_entries (tenant_id, employee_id, shift_id, kind, punched_at, source)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
    """, (tenant, employee, shift, kind, at, source)).fetchone()[0]


def as_role(conn, role, tenant, employee_id=None):
    from data_access.session import open_session_context

    conn.execute("RESET ROLE")
    open_session_context(conn, role=role, tenant_id=tenant, employee_id=employee_id)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class CorrectionPreviewDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, (self.actor, self.other_actor), self.shift = seed_tenant(self.conn)
        self.clock_in = insert_punch(self.conn, self.tenant, self.shift, "clock_in", local(4, 5, 22))
        self.clock_out = insert_punch(self.conn, self.tenant, self.shift, "clock_out", local(4, 6, 6))

    def request(self, punch_id, at, note="Verified with the shift lead", revision=None, employee=11):
        from api.attendance_request import CorrectionRequest

        return CorrectionRequest(employee_id=employee, punch_id=punch_id, punched_at=at, note=note,
                                 revision=revision)

    def preview(self, punch_id, at, **kwargs):
        from api.attendance import preview_correction

        as_role(self.conn, "app_ro", self.tenant)
        return preview_correction(self.conn, self.shift, self.request(punch_id, at, **kwargs))

    def approve(self, body, actor=None):
        from api.attendance import correct

        as_role(self.conn, "app_rw", self.tenant)
        with self.conn.transaction():
            return correct(self.conn, self.shift, str(actor or self.actor), body)

    def counts(self):
        self.conn.execute("RESET ROLE")
        return self.conn.execute("""
            SELECT (SELECT count(*) FROM time_entries WHERE tenant_id = %(t)s),
                   (SELECT count(*) FROM audit_log WHERE tenant_id = %(t)s AND action = 'time_entry.correct')
        """, {"t": self.tenant}).fetchone()

    def board_row(self, day=DAY):
        from api.attendance import board

        as_role(self.conn, "app_ro", self.tenant)
        return [row for row in board(self.conn, None, day)["rows"] if row.employee_id == 11]

    # spec: F73.ac19
    # spec: F73.ac22
    def test_review_writes_nothing_and_the_committed_board_matches_the_preview(self):
        from api.attendance import timesheet

        before = self.counts()
        preview = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")
        self.assertEqual(self.counts(), before)
        self.assertIsNone(preview["validation"])
        self.assertRegex(preview["revision"], r"^[0-9a-f]{64}$")
        self.assertEqual(preview["kind"], "clock_in")
        self.assertEqual(preview["timezone"], "America/New_York")
        self.assertEqual(preview["original_punched_at"].isoformat(), "2027-04-05T22:00:00-04:00")
        self.assertEqual(preview["proposed_punched_at"].isoformat(), "2027-04-05T22:15:00-04:00")
        self.assertEqual(preview["rows"], [{
            "business_date": DAY, "location_id": 1,
            "before": projection(480, 480), "after": projection(480, 465),
        }])

        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=preview["revision"])
        revised = self.approve(body)
        self.assertEqual(revised["corrected_from"], self.clock_in)
        self.assertEqual(self.counts(), (before[0] + 1, 1))
        row, = self.board_row()
        self.assertEqual((row.scheduled_minutes, row.actual_minutes, row.variance_minutes), (480, 465, -15))
        as_role(self.conn, "app_employee", self.tenant, 11)
        self.assertEqual(timesheet(self.conn, 11, DAY)["rows"], [row])

    # spec: F73.ac25 — the refreshed board carries the corrected punch's previous time
    def test_the_board_reports_the_previous_time_of_each_corrected_punch(self):
        from api.attendance import board

        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        revised = self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=reviewed))
        as_role(self.conn, "app_ro", self.tenant)
        result = board(self.conn, None, DAY)
        self.assertEqual(result["previous_punch_times"], {str(self.clock_in): local(4, 5, 22)})
        punches = [p for row in result["rows"] for p in row.punches]
        self.assertIn(revised["id"], [p.id for p in punches])
        self.assertNotIn(self.clock_in, [p.id for p in punches])

    # spec: F73.ac20
    def test_the_480_minute_reproduction_is_rejected_and_leaves_attendance_intact(self):
        preview = self.preview(self.clock_in, "2027-04-06T06:15:00-04:00")
        self.assertIsNone(preview["revision"])
        self.assertEqual(preview["validation"]["code"], "invalid_punch_order")
        self.assertTrue(preview["validation"]["message"])
        before = self.counts()
        for revision in ("0" * 64, "f" * 64):
            with self.subTest(revision=revision), self.assertRaises(AttendanceError) as rejected:
                self.approve(self.request(self.clock_in, "2027-04-06T06:15:00-04:00", revision=revision))
            self.assertEqual((rejected.exception.status, rejected.exception.code), (422, "invalid_punch_order"))
        self.assertEqual(self.counts(), before)
        row, = self.board_row()
        self.assertEqual(row.actual_minutes, 480)

    # spec: F73.ac20 — BUG-104: preview and approval reject the orphaned break and change nothing
    def test_an_orphaned_legacy_break_is_rejected_by_preview_and_approval(self):
        self.conn.execute("RESET ROLE")
        stray = insert_punch(self.conn, self.tenant, self.shift, "break_end", local(4, 5, 23))
        preview = self.preview(stray, "2027-04-05T21:45:00-04:00")
        self.assertEqual((preview["validation"]["code"], preview["revision"]), ("break_outside_session", None))
        before = self.counts()
        with self.assertRaises(AttendanceError) as rejected:
            self.approve(self.request(stray, "2027-04-05T21:45:00-04:00", revision="b" * 64))
        self.assertEqual((rejected.exception.status, rejected.exception.code), (422, "break_outside_session"))
        self.assertEqual(self.counts(), before)
        row, = self.board_row()
        self.assertEqual((row.actual_minutes, row.incomplete), (480, True))

    # spec: F73.ac21
    def test_preview_lists_both_dates_and_offsets_for_a_session_moved_past_midnight(self):
        preview = self.preview(self.clock_in, "2027-04-06T00:10:00-04:00")
        self.assertTrue(preview["date_moved"])
        self.assertEqual([(row["business_date"], row["before"] is None) for row in preview["rows"]],
                         [(DAY, False), (date(2027, 4, 6), True)])
        self.approve(self.request(self.clock_in, "2027-04-06T00:10:00-04:00", revision=preview["revision"]))
        self.assertEqual(self.board_row(date(2027, 4, 6))[0].actual_minutes, 350)
        self.assertIsNone(self.board_row()[0].actual_minutes)

    # spec: F73.ac22
    def test_approval_requires_a_current_revision_for_the_same_proposal(self):
        before = self.counts()
        with self.assertRaises(AttendanceError) as missing:
            self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00"))
        self.assertEqual((missing.exception.status, missing.exception.code), (428, "preview_required"))

        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        for name, body in {
            "altered time": self.request(self.clock_in, "2027-04-05T22:45:00-04:00", revision=reviewed),
            "altered reason": self.request(self.clock_in, "2027-04-05T22:15:00-04:00", note="Other",
                                           revision=reviewed),
            "forged revision": self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision="a" * 64),
        }.items():
            with self.subTest(name), self.assertRaises(AttendanceError) as stale:
                self.approve(body)
            self.assertEqual((stale.exception.status, stale.exception.code), (409, "attendance_changed"))
        self.assertEqual(self.counts(), before)

    # spec: F73.ac22
    def test_a_competing_correction_of_another_punch_in_the_stream_invalidates_the_review(self):
        first = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")
        second = self.preview(self.clock_out, "2027-04-06T05:30:00-04:00")
        self.approve(self.request(self.clock_out, "2027-04-06T05:30:00-04:00", revision=second["revision"]),
                     actor=self.other_actor)
        with self.assertRaises(AttendanceError) as stale:
            self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=first["revision"]))
        self.assertEqual(stale.exception.code, "attendance_changed")
        self.assertEqual(self.counts()[1], 1)

    # spec: F73.ac22
    def test_a_schedule_publication_after_review_requires_re_review(self):
        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        self.conn.execute("RESET ROLE")
        # Publication supersedes the live week and publishes a revision with a shorter shift.
        self.conn.execute("UPDATE schedules SET status = 'superseded' WHERE tenant_id = %s AND status = 'published'",
                          (self.tenant,))
        newer = self.conn.execute("""
            WITH schedule AS (
                INSERT INTO schedules (tenant_id, location_id, week_start, status, created_at)
                VALUES (%s, 1, %s, 'published', clock_timestamp() + interval '1 second')
                RETURNING tenant_id, schedule_id
            )
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT tenant_id, schedule_id, 1, %s, %s, 'Barista' FROM schedule RETURNING shift_id
        """, (self.tenant, DAY, local(4, 5, 22), local(4, 6, 5))).fetchone()[0]
        self.conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, 11)",
                          (self.tenant, newer))
        with self.assertRaises(AttendanceError) as published:
            self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=reviewed))
        self.assertEqual(published.exception.code, "attendance_changed")
        self.assertEqual(self.counts()[1], 0)

    # spec: F73.ac22
    def test_auto_logout_on_the_reviewed_stream_requires_re_review(self):
        from api.auto_logout import evaluate

        self.conn.execute("RESET ROLE")
        open_shift = seed_tenant(self.conn, start=local(4, 8, 9), end=local(4, 8, 17))
        tenant, _, shift = open_shift
        # Re-home the fixture onto this test's tenant by using its own tenant and shift.
        self.tenant, self.shift = tenant, shift
        self.actor = self.conn.execute("SELECT id FROM tenant_users WHERE tenant_id = %s ORDER BY email LIMIT 1",
                                       (tenant,)).fetchone()[0]
        clock_in = insert_punch(self.conn, tenant, shift, "clock_in", local(4, 8, 9))
        reviewed = self.preview(clock_in, "2027-04-08T09:05:00-04:00")
        self.assertIsNone(reviewed["validation"])
        as_role(self.conn, "app_rw", tenant)
        self.assertEqual(evaluate(self.conn, local(4, 8, 18))["auto_logged_out"], 1)
        with self.assertRaises(AttendanceError) as stale:
            self.approve(self.request(clock_in, "2027-04-08T09:05:00-04:00", revision=reviewed["revision"]))
        self.assertEqual(stale.exception.code, "attendance_changed")

    # spec: F73.ac23
    def test_an_unrelated_employee_punch_does_not_invalidate_the_review(self):
        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        self.conn.execute("RESET ROLE")
        insert_punch(self.conn, self.tenant, None, "clock_in", local(4, 5, 22, 30), employee=12)
        revised = self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=reviewed))
        self.assertEqual(revised["corrected_from"], self.clock_in)

    # spec: F73.ac24
    def test_retry_returns_the_recorded_replacement_and_other_proposals_conflict(self):
        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=reviewed)
        first = self.approve(body)
        again = self.approve(body, actor=self.other_actor)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self.counts()[1], 1)
        with self.assertRaises(AttendanceError) as conflict:
            self.approve(self.request(self.clock_in, "2027-04-05T22:20:00-04:00", revision=reviewed))
        self.assertEqual((conflict.exception.status, conflict.exception.code), (409, "attendance_changed"))
        with self.assertRaises(AttendanceError) as superseded:
            self.preview(self.clock_in, "2027-04-05T22:20:00-04:00")
        self.assertEqual(superseded.exception.code, "attendance_changed")
        self.assertEqual(self.counts()[1], 1)

    # spec: F73.ac24
    def test_foreign_tenant_wrong_employee_and_unknown_punches_are_not_found(self):
        self.conn.execute("RESET ROLE")
        foreign_tenant, _, foreign_shift = seed_tenant(self.conn)
        foreign = insert_punch(self.conn, foreign_tenant, foreign_shift, "clock_in", local(4, 5, 22))
        for name, punch_id, employee in (
            ("foreign punch", foreign, 11), ("unknown punch", uuid4(), 11), ("wrong employee", self.clock_in, 12),
        ):
            with self.subTest(name):
                with self.assertRaises(AttendanceError) as preview:
                    self.preview(punch_id, "2027-04-05T22:15:00-04:00", employee=employee)
                self.assertEqual(preview.exception.status, 404)
                with self.assertRaises(AttendanceError) as approval:
                    self.approve(self.request(punch_id, "2027-04-05T22:15:00-04:00", revision="a" * 64,
                                              employee=employee))
                self.assertEqual(approval.exception.status, 404)
        self.assertEqual(self.counts()[1], 0)

    # spec: F73.ac24
    def test_inactive_or_staff_actor_cannot_write_after_a_valid_review(self):
        reviewed = self.preview(self.clock_in, "2027-04-05T22:15:00-04:00")["revision"]
        with self.assertRaises(AttendanceError) as forbidden:
            self.approve(self.request(self.clock_in, "2027-04-05T22:15:00-04:00", revision=reviewed),
                         actor=uuid4())
        self.assertEqual(forbidden.exception.status, 403)
        self.assertEqual(self.counts()[1], 0)


def _is_superuser():
    try:
        with psycopg.connect(DSN, connect_timeout=5) as conn:
            return conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]
    except psycopg.OperationalError:
        return False


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class CorrectionRaceTests(unittest.TestCase):
    """Committed fixtures on separate connections; a held lock acts as the barrier."""

    @classmethod
    def setUpClass(cls):
        if not _is_superuser():
            raise unittest.SkipTest("race tests need a superuser DSN to clean up committed append-only fixtures")

    def setUp(self):
        with psycopg.connect(DSN) as conn:
            self.tenant, (self.actor, self.other_actor), self.shift = seed_tenant(conn)
            self.clock_in = insert_punch(conn, self.tenant, self.shift, "clock_in", local(4, 5, 22))
            self.clock_out = insert_punch(conn, self.tenant, self.shift, "clock_out", local(4, 6, 6))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        with psycopg.connect(DSN) as conn, conn.transaction():
            conn.execute("SET LOCAL session_replication_role = replica")
            for table in ("audit_log", "auto_logout_alerts", "unscheduled_punch_approvals", "time_entries",
                          "shift_assignments", "shifts", "schedules", "tenant_users", "employees", "stores"):
                conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (self.tenant,))
            conn.execute("DELETE FROM tenants WHERE id = %s", (self.tenant,))

    def request(self, punch_id, at, revision):
        from api.attendance_request import CorrectionRequest

        return CorrectionRequest(employee_id=11, punch_id=punch_id, punched_at=at, note="Verified", revision=revision)

    def preview(self, punch_id, at):
        from api.attendance import preview_correction
        from api.attendance_request import CorrectionProposal

        with psycopg.connect(DSN) as conn, conn.transaction():
            as_role(conn, "app_ro", self.tenant)
            body = CorrectionProposal(employee_id=11, punch_id=punch_id, punched_at=at, note="Verified")
            return preview_correction(conn, self.shift, body)["revision"]

    def hold(self, key_sql, params):
        """Hold an advisory lock on its own connection until the returned event is set."""
        acquired, release = threading.Event(), threading.Event()

        def run():
            with psycopg.connect(DSN) as conn, conn.transaction():
                conn.execute(key_sql, params)
                acquired.set()
                release.wait(30)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(acquired.wait(10))
        return release, thread

    def in_thread(self, results, name, work):
        def run():
            try:
                with psycopg.connect(DSN) as conn, conn.transaction():
                    conn.execute("SET LOCAL lock_timeout = '20s'")
                    results[name] = ("ok", work(conn))
            except Exception as exc:  # the outcome under test is the exception type
                results[name] = ("error", exc)

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    def attendance_lock(self, employee=11):
        from api.attendance import attendance_lock_key

        return "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (attendance_lock_key(self.tenant, employee),)

    def correct_as(self, actor, body):
        from api.attendance import correct

        def work(conn):
            as_role(conn, "app_rw", self.tenant)
            return correct(conn, self.shift, str(actor), body)
        return work

    def wait_blocked(self, count):
        """Wait until `count` sessions are waiting on an advisory lock."""
        with psycopg.connect(DSN, autocommit=True) as conn:
            for _ in range(200):
                waiting = conn.execute("""
                    SELECT count(*) FROM pg_stat_activity
                    WHERE wait_event_type = 'Lock' AND wait_event = 'advisory' AND datname = current_database()
                """).fetchone()[0]
                if waiting >= count:
                    return
                threading.Event().wait(0.05)
        self.fail(f"expected {count} sessions blocked on the attendance lock")

    def audit_count(self):
        with psycopg.connect(DSN) as conn:
            return conn.execute("SELECT count(*) FROM audit_log WHERE tenant_id = %s AND action = 'time_entry.correct'",
                                (self.tenant,)).fetchone()[0]

    # spec: F73.ac23
    def test_competing_managers_on_one_stream_serialize_and_the_loser_must_re_review(self):
        first = self.request(self.clock_in, "2027-04-05T22:15:00-04:00",
                             self.preview(self.clock_in, "2027-04-05T22:15:00-04:00"))
        second = self.request(self.clock_out, "2027-04-06T05:30:00-04:00",
                              self.preview(self.clock_out, "2027-04-06T05:30:00-04:00"))
        release, holder = self.hold(*self.attendance_lock())
        results = {}
        threads = [self.in_thread(results, "a", self.correct_as(self.actor, first)),
                   self.in_thread(results, "b", self.correct_as(self.other_actor, second))]
        self.wait_blocked(2)
        release.set()
        for thread in (*threads, holder):
            thread.join(30)
        outcomes = sorted(kind for kind, _ in results.values())
        self.assertEqual(outcomes, ["error", "ok"], results)
        error = next(value for kind, value in results.values() if kind == "error")
        self.assertIsInstance(error, AttendanceError)
        self.assertEqual(error.code, "attendance_changed")
        self.assertEqual(self.audit_count(), 1)

    # spec: F73.ac23
    # spec: F73.ac24
    def test_a_repeated_submit_race_records_one_replacement(self):
        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00",
                            self.preview(self.clock_in, "2027-04-05T22:15:00-04:00"))
        release, holder = self.hold(*self.attendance_lock())
        results = {}
        threads = [self.in_thread(results, name, self.correct_as(self.actor, body)) for name in ("a", "b")]
        self.wait_blocked(2)
        release.set()
        for thread in (*threads, holder):
            thread.join(30)
        self.assertEqual({kind for kind, _ in results.values()}, {"ok"}, results)
        self.assertEqual(results["a"][1]["id"], results["b"][1]["id"])
        self.assertEqual(self.audit_count(), 1)

    # spec: F73.ac23
    def test_an_employee_punch_serializes_with_the_approval(self):
        from api.attendance import punch
        from api.attendance_request import PunchRequest

        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00",
                            self.preview(self.clock_in, "2027-04-05T22:15:00-04:00"))

        def employee_punch(conn):
            as_role(conn, "app_employee", self.tenant, 11)
            # A break on the reviewed shift changes the stream the manager reviewed.
            return punch(conn, 11, PunchRequest(kind="break_start", shift_id=self.shift))

        release, holder = self.hold(*self.attendance_lock())
        results = {}
        correction = self.in_thread(results, "correction", self.correct_as(self.actor, body))
        self.wait_blocked(1)
        clocked = self.in_thread(results, "punch", employee_punch)
        self.wait_blocked(2)
        release.set()
        for thread in (correction, clocked, holder):
            thread.join(30)
        self.assertEqual(results["punch"][0], "ok", results)
        kind, value = results["correction"]
        if kind == "ok":
            self.assertGreater(results["punch"][1]["created_at"], value["created_at"])
        else:
            self.assertEqual(value.code, "attendance_changed")

    # spec: F73.ac23
    def test_the_employee_lock_does_not_block_another_employee_and_publication_blocks_approval(self):
        from api.attendance import punch
        from api.attendance_request import PunchRequest

        release, holder = self.hold(*self.attendance_lock(11))
        try:
            with psycopg.connect(DSN) as conn, conn.transaction():
                conn.execute("SET LOCAL lock_timeout = '2s'")
                as_role(conn, "app_employee", self.tenant, 12)
                self.assertTrue(punch(conn, 12, PunchRequest(kind="clock_in"))["unscheduled"])
        finally:
            release.set()
            holder.join(30)

        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00",
                            self.preview(self.clock_in, "2027-04-05T22:15:00-04:00"))
        week_key = f"schedule-week:{self.tenant}:{DAY.isoformat()}"
        release, holder = self.hold("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (week_key,))
        try:
            with psycopg.connect(DSN) as conn, conn.transaction():
                conn.execute("SET LOCAL lock_timeout = '1s'")
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    self.correct_as(self.actor, body)(conn)
        finally:
            release.set()
            holder.join(30)
        self.assertEqual(self.audit_count(), 0)


if __name__ == "__main__":
    unittest.main()
