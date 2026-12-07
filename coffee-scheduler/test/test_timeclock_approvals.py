"""Offline contracts for the time-clock approval, auto-logout and password-reset request shapes.

Pure-Python validation that needs no database: the request models reject forged/invalid input, and
the auto-logout sweep's SQL/constants are well-formed. The end-to-end behaviour against real
PostgreSQL lives in ``test/test_timeclock_approvals_db.py``.
"""

import sys
import unittest
from pathlib import Path
from uuid import uuid4

import pydantic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import auto_logout  # noqa: E402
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


# spec: F73.ac29
# spec: F73.ac30
class DecisionRouteContract(unittest.TestCase):
    TENANT, ACTOR, APPROVAL = str(uuid4()), str(uuid4()), uuid4()

    def client(self, role):
        from unittest.mock import Mock

        from fastapi.testclient import TestClient

        from api.app import create_app
        from auth.service import Principal, TenantAuthService

        auth = Mock(spec=TenantAuthService)
        auth.authorize_access_request.return_value = Principal(
            self.TENANT, self.ACTOR, role, employee_id=11 if role == "staff" else None)
        storage = Mock()
        app = create_app(auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
                         availability_database=storage, onboarding_service=Mock())
        return TestClient(app, headers={"Authorization": "Bearer signed"}), storage

    def decide(self, client, decision="approve", **body):
        return client.post(f"/attendance/unscheduled-approvals/{self.APPROVAL}/decide",
                           json={"decision": decision, **body})

    def test_managers_decide_as_the_authenticated_actor(self):
        for role in ("owner", "manager"):
            with self.subTest(role=role):
                client, storage = self.client(role)
                storage.decide_unscheduled_approval.return_value = {"id": str(self.APPROVAL), "status": "approved"}
                response = self.decide(client)
                self.assertEqual(response.status_code, 200)
                storage.decide_unscheduled_approval.assert_called_once_with(
                    self.TENANT, self.ACTOR, self.APPROVAL, "approve")

    def test_staff_read_only_and_forged_actor_fields_never_reach_storage(self):
        for role in ("staff", "read_only"):
            with self.subTest(role=role):
                client, storage = self.client(role)
                self.assertEqual(self.decide(client).status_code, 403)
                self.assertEqual(storage.mock_calls, [])
        client, storage = self.client("manager")
        self.assertEqual(self.decide(client, decided_by=str(uuid4())).status_code, 422)
        self.assertEqual(storage.mock_calls, [])

    def test_conflicts_return_the_recorded_decision_and_unknown_ids_are_not_found(self):
        from api.attendance import AttendanceError

        client, storage = self.client("manager")
        recorded = {"status": "approved", "decided_at": "2027-04-06T13:00:00Z", "decided_by": self.ACTOR}
        storage.decide_unscheduled_approval.side_effect = AttendanceError(
            409, "This request was already approved.", code="decision_conflict", extra={"decision": recorded})
        response = self.decide(client, "reject")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], {
            "code": "decision_conflict", "message": "This request was already approved.", "decision": recorded})
        storage.decide_unscheduled_approval.side_effect = AttendanceError(404, "Approval request not found.")
        response = self.decide(client)
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "Approval request not found."))


# spec: F73.ac29
class DecisionConflictEncoding(DecisionRouteContract):
    """The recorded decision carries database types; the conflict response must still encode them."""

    def test_managers_decide_as_the_authenticated_actor(self):
        pass

    def test_staff_read_only_and_forged_actor_fields_never_reach_storage(self):
        pass

    def test_conflicts_return_the_recorded_decision_and_unknown_ids_are_not_found(self):
        from datetime import UTC, datetime
        from uuid import UUID

        from api.attendance import AttendanceError

        client, storage = self.client("manager")
        actor = UUID(self.ACTOR)
        storage.decide_unscheduled_approval.side_effect = AttendanceError(
            409, "This request was already disputed.", code="decision_conflict",
            extra={"decision": {"status": "rejected", "decided_at": datetime(2027, 4, 6, 13, tzinfo=UTC),
                                "decided_by": actor}})
        response = self.decide(client)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["decision"], {
            "status": "rejected", "decided_at": "2027-04-06T13:00:00+00:00", "decided_by": self.ACTOR})


if __name__ == "__main__":
    unittest.main()
