"""Offline contracts for the time-clock approval, auto-logout and password-reset request shapes.

Pure-Python validation that needs no database: the request models reject forged/invalid input, and
the auto-logout sweep's SQL/constants are well-formed. The end-to-end behaviour against real
PostgreSQL lives in ``test/test_timeclock_approvals_db.py``.
"""

import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pydantic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import auto_logout  # noqa: E402
from api.attendance import Punch, ScheduledShift, calculate_variance  # noqa: E402
from api.attendance_request import PunchRequest, UnscheduledApprovalDecision  # noqa: E402
from auth.api import PasswordResetRedeem, PasswordResetRequest  # noqa: E402


# spec: F73.ac11
class PunchRequestContract(unittest.TestCase):
    def test_accepts_optional_manager_id_for_unscheduled_clock_in(self):
        manager = uuid4()
        body = PunchRequest(kind="clock_in", shift_id=None, manager_id=manager)
        self.assertEqual(body.manager_id, manager)
        self.assertIsNone(body.shift_id)

    def test_manager_id_is_optional_and_defaults_none(self):
        self.assertIsNone(PunchRequest(kind="clock_out").manager_id)

    def test_rejects_unknown_fields(self):
        with self.assertRaises(pydantic.ValidationError):
            PunchRequest(kind="clock_in", employee_id=1001)  # type: ignore[call-arg]

    def test_rejects_non_uuid_manager(self):
        with self.assertRaises(pydantic.ValidationError):
            PunchRequest(kind="clock_in", manager_id="not-a-uuid")  # type: ignore[arg-type]


# spec: F73.ac12
class ApprovalDecisionContract(unittest.TestCase):
    def test_accepts_only_approve_or_reject(self):
        self.assertEqual(UnscheduledApprovalDecision(decision="approve").decision, "approve")
        self.assertEqual(UnscheduledApprovalDecision(decision="reject").decision, "reject")

    def test_rejects_other_decisions(self):
        for bad in ("maybe", "", "APPROVE"):
            with self.assertRaises(pydantic.ValidationError):
                UnscheduledApprovalDecision(decision=bad)  # type: ignore[arg-type]


# spec: F73.ac15
class PasswordResetContract(unittest.TestCase):
    def test_request_requires_tenant_and_email(self):
        body = PasswordResetRequest(tenant_slug="maven-demo", email="a@b.com")
        self.assertEqual(body.email, "a@b.com")
        with self.assertRaises(pydantic.ValidationError):
            PasswordResetRequest(tenant_slug="maven-demo")  # type: ignore[call-arg]

    def test_redeem_enforces_minimum_password_length(self):
        long_enough, too_short, code = "x" * 12, "x" * 4, "x" * 20
        PasswordResetRedeem(secret=code, new_password=long_enough)
        with self.assertRaises(pydantic.ValidationError):
            PasswordResetRedeem(secret=code, new_password=too_short)

    def test_rejects_unknown_fields(self):
        with self.assertRaises(pydantic.ValidationError):
            PasswordResetRequest(tenant_slug="t", email="a@b.com", password="x" * 9)  # type: ignore[call-arg]


# spec: F73.ac14
class AutoLogoutConstants(unittest.TestCase):
    def test_eight_hour_cap_and_thirty_minute_meal(self):
        self.assertEqual(auto_logout.SHIFT_CAP_HOURS, 8)
        self.assertEqual(auto_logout.MEAL_BREAK_MINUTES, 30)
        self.assertLess(auto_logout.MEAL_START_HOURS, auto_logout.SHIFT_CAP_HOURS)

    def test_open_stint_query_detects_clockin_without_later_clockout(self):
        # The sweep must target clock-ins with no clock-out after them, tenant-scoped, past the cap.
        sql = auto_logout._OPEN_STINTS
        self.assertIn("kind = 'clock_in'", sql)
        self.assertIn("kind = 'clock_out'", sql)
        self.assertIn("app_current_tenant()", sql)
        self.assertIn("%(cutoff)s", sql)

    def test_generated_punches_are_system_sourced(self):
        self.assertIn("'system'", auto_logout._INSERT_PUNCH)

    def test_evaluate_requires_timezone_aware_now(self):
        from datetime import datetime
        with self.assertRaises(ValueError):
            auto_logout.evaluate(object(), datetime(2026, 1, 1))  # naive datetime


class SessionReviewContract(unittest.TestCase):
    # spec: F73.ac30
    def test_original_pending_and_rejected_reproduction_preserves_eight_hours(self):
        start = datetime(2027, 4, 5, 12, tzinfo=UTC)
        clock_in = Punch(uuid4(), 11, None, "clock_in", start)
        clock_out = Punch(uuid4(), 11, None, "clock_out", start + timedelta(hours=8), source="device")
        for status, label in (("pending", "Pending review"), ("approved", "Approved"), ("rejected", "Disputed")):
            with self.subTest(status=status):
                row, = calculate_variance([], [clock_in, clock_out], "UTC", reviews={
                    (11, clock_in.id): {"status": status},
                })
                self.assertEqual(row.actual_minutes, 480)
                self.assertEqual(row.punches, [clock_in, clock_out])
                session, = row.sessions
                self.assertEqual((session["clock_in_id"], session["recorded_minutes"]), (clock_in.id, 480))
                self.assertEqual((session["approval_status"], session["review_label"]), (status, label))

    # spec: F73.ac31
    # spec: F73.ac32
    def test_exact_clock_in_identity_separates_overnight_missing_and_incomplete_sessions(self):
        start = datetime(2027, 4, 5, 12, tzinfo=UTC)
        ids = [uuid4() for _ in range(7)]
        events = [Punch(ids[i], 11, None, kind, start + timedelta(hours=hour)) for i, (kind, hour) in enumerate([
            ("clock_in", 0), ("clock_out", 2), ("clock_in", 10), ("clock_out", 18),
            ("clock_out", 19), ("clock_in", 20), ("clock_in", 21),
        ])]
        rows = calculate_variance([], events, "UTC", reviews={
            (11, ids[0]): {"status": "approved"}, (11, ids[2]): {"status": "rejected"},
            (12, ids[5]): {"status": "approved"},
        })
        first, later = rows
        self.assertEqual(first.actual_minutes, 600)
        self.assertEqual([s["approval_status"] for s in first.sessions], ["approved", "rejected"])
        self.assertEqual(first.day.isoformat(), "2027-04-05")
        self.assertEqual([s["clock_in_id"] for s in later.sessions], [None, ids[5], ids[6]])
        self.assertTrue(all(s["recorded_minutes"] is None for s in later.sessions))
        self.assertTrue(all(s["review_label"] == "No approval record" for s in later.sessions))

    # spec: F73.ac31
    def test_linked_business_date_mismatch_cannot_inherit_an_unlinked_approval(self):
        shift_id, clock_id = uuid4(), uuid4()
        start = datetime(2027, 4, 5, 12, tzinfo=UTC)
        shifts = [ScheduledShift(shift_id, 11, 1, start, start + timedelta(hours=8))]
        events = [Punch(clock_id, 11, shift_id, "clock_in", start + timedelta(days=1), 1)]
        _, row = calculate_variance(shifts, events, "UTC", reviews={(11, clock_id): {"status": "approved"}})
        session, = row.sessions
        self.assertEqual(session["review_origin"], "business_date_mismatch")
        self.assertEqual(session["approval_status"], "no_record")

    # spec: F73.ac32
    def test_incomplete_break_history_keeps_row_total_but_session_minutes_unknown(self):
        start = datetime(2027, 4, 5, 12, tzinfo=UTC)
        events = [Punch(uuid4(), 11, None, kind, start + timedelta(hours=hour)) for kind, hour in (
            ("clock_in", 0), ("break_start", 4), ("clock_out", 8),
        )]
        row, = calculate_variance([], events, "UTC")
        self.assertEqual(row.actual_minutes, 480)
        self.assertTrue(row.sessions[0]["incomplete"])
        self.assertIsNone(row.sessions[0]["recorded_minutes"])


if __name__ == "__main__":
    unittest.main()
