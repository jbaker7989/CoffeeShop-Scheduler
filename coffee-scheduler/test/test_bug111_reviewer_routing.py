"""BUG-111 offline contracts: server-enforced reviewer routing for unscheduled clock-ins.

The punch service is driven through a scripted fake of ``api.attendance._query`` so the
statement order (lock -> replay -> eligibility -> insert) and the absence of writes on a
rejected reviewer are asserted deterministically without PostgreSQL. Real-database coverage
under app_employee and the production gateway repository lives in
``test/test_bug111_reviewer_db.py`` (opt-in, disposable database only).
"""

import sys
import unittest
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from api import attendance
from api.app import create_app
from api.attendance import AttendanceError, punch
from api.attendance_request import PunchRequest
from auth.service import Principal, TenantAuthService

EMPLOYEE = 11
REVIEWER = uuid4()
SHIFT = uuid4()
# A fixed server instant returned by the scripted clock capture (BUG-118).
INSTANT = datetime(2027, 4, 6, 4, 0, 1, tzinfo=UTC)


def _label(statement: str) -> str:
    text = " ".join(statement.split())
    if "pg_advisory_xact_lock" in text:
        return "lock"
    if "list_scheduled_managers" in text:
        return "eligibility"
    if "INSERT INTO unscheduled_punch_approvals" in text:
        return "insert_approval"
    if "INSERT INTO time_entries" in text:
        return "insert_punch"
    if text.startswith("SELECT clock_timestamp()"):
        return "clock"
    if "employee_published_schedule" in text:
        return "shift"
    if "FROM employees" in text:
        return "employee"
    if "FROM time_entries" in text:
        return "lookup"
    return "other"


class ScriptedConnection:
    """Records labelled statements and transaction boundaries; answers from a script."""

    def __init__(self, *, replay=None, eligible=True, approval_error=None):
        self.calls: list[tuple[str, tuple]] = []
        self.replay = replay
        self.eligible = eligible
        self.approval_error = approval_error
        self.lookups = 0

    @contextmanager
    def transaction(self):
        self.calls.append(("tx_enter", ()))
        try:
            yield
        except BaseException as error:
            self.calls.append(("tx_rollback", (type(error).__name__,)))
            raise
        self.calls.append(("tx_commit", ()))

    def query(self, conn, statement, params=()):
        label = _label(statement)
        self.calls.append((label, tuple(params)))
        if label == "lookup":
            self.lookups += 1
            return [self.replay] if self.replay is not None and self.lookups == 1 else []
        if label in ("shift", "employee"):
            return [{"?column?": 1}]
        if label == "clock":
            return [{"at": INSTANT}]
        if label == "eligibility":
            return [{"id": params[-1]}] if self.eligible else []
        if label == "insert_punch":
            return [self.row(params)]
        if label == "insert_approval":
            if self.approval_error is not None:
                raise self.approval_error
            return [{"id": uuid4()}]
        return []

    @staticmethod
    def row(params):
        employee_id, request_id, shift_id, kind = params[:4]
        return {
            "id": request_id or uuid4(), "employee_id": employee_id, "shift_id": shift_id, "kind": kind,
            "punched_at": None, "source": "employee", "corrected_from": None, "correction_note": None,
            "created_at": None,
        }

    def labels(self):
        return [label for label, _ in self.calls]


class PunchRoutingCase(unittest.TestCase):
    def run_punch(self, body, **script):
        conn = ScriptedConnection(**script)
        with patch.object(attendance, "_query", conn.query):
            try:
                return conn, punch(conn, EMPLOYEE, body), None
            except AttendanceError as error:
                return conn, None, error

    def assert_no_writes(self, conn):
        self.assertNotIn("insert_punch", conn.labels())
        self.assertNotIn("insert_approval", conn.labels())


# spec: F73.ac36 — A new unscheduled clock-in without a reviewer is rejected without a punch
class MissingReviewerTests(PunchRoutingCase):
    def test_missing_reviewer_is_rejected_with_specific_4xx_and_no_writes(self):
        for request_id in (None, uuid4()):
            with self.subTest(request_id=request_id):
                conn, row, error = self.run_punch(PunchRequest(kind="clock_in", request_id=request_id))
                self.assertIsNone(row)
                self.assertIsNotNone(error, "an unscheduled clock-in without manager_id must be rejected")
                self.assertTrue(400 <= error.status < 500, error.status)
                self.assertEqual(error.detail["code"], "reviewer_required")
                self.assertTrue(error.detail["message"])
                self.assert_no_writes(conn)

    def test_missing_reviewer_is_rejected_after_lock_and_replay_lookup(self):
        request_id = uuid4()
        conn, _, error = self.run_punch(PunchRequest(kind="clock_in", request_id=request_id))
        self.assertEqual(error.detail["code"], "reviewer_required")
        labels = conn.labels()
        self.assertEqual(labels[:2], ["lock", "lookup"])
        self.assertEqual(conn.calls[1][1], (EMPLOYEE, request_id))


# spec: F73.ac37 — An ineligible reviewer is rejected without a punch or approval
class IneligibleReviewerTests(PunchRoutingCase):
    def test_reviewer_outside_canonical_source_is_rejected_without_writes(self):
        conn, row, error = self.run_punch(
            PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=REVIEWER), eligible=False,
        )
        self.assertIsNone(row)
        self.assertIsNotNone(error, "a reviewer absent from the canonical source must be rejected")
        self.assertTrue(400 <= error.status < 500, error.status)
        self.assertEqual(error.detail["code"], "reviewer_ineligible")
        eligibility, = [params for label, params in conn.calls if label == "eligibility"]
        self.assertEqual(eligibility[-1], REVIEWER)
        self.assert_no_writes(conn)

    def test_eligibility_reuses_the_picker_canonical_statement(self):
        canonical = getattr(attendance, "ELIGIBLE_REVIEWERS_SQL", None)
        self.assertIsNotNone(canonical, "the picker and validation must share one canonical statement")

        from api.db import GatewayDatabase

        gateway = GatewayDatabase()
        executed = []
        cursor = Mock()
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        conn = Mock()
        conn.cursor.return_value = cursor
        result = Mock()
        result.fetchall.return_value = []
        with (
            patch.object(gateway, "_publication_session", return_value=nullcontext(conn)),
            patch("api.db.execute_statement", side_effect=lambda _cur, sql, *_: executed.append(sql) or result),
        ):
            self.assertEqual(gateway.fetch_tenant_managers(str(uuid4()), EMPLOYEE), [])
        self.assertEqual(len(executed), 1)
        self.assertIn(canonical.strip(), executed[0])

        script = ScriptedConnection()
        statements = []

        def recording(conn, statement, params=()):
            statements.append(statement)
            return script.query(conn, statement, params)

        with patch.object(attendance, "_query", recording):
            punch(script, EMPLOYEE, PunchRequest(kind="clock_in", manager_id=REVIEWER))
        eligibility, = [statement for statement in statements if _label(statement) == "eligibility"]
        self.assertIn(canonical.strip(), eligibility)


# spec: F73.ac42 — One post-lock server instant sets both the reviewer day and punched_at
class CapturedInstantTests(PunchRoutingCase):
    def test_unscheduled_clock_in_validates_and_records_one_post_lock_instant(self):
        conn, row, error = self.run_punch(PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=REVIEWER))
        self.assertIsNone(error)
        labels = conn.labels()
        self.assertEqual(labels.count("clock"), 1, "capture exactly one server instant")
        self.assertLess(labels.index("lookup"), labels.index("clock"))
        self.assertLess(labels.index("clock"), labels.index("eligibility"))
        eligibility, = [params for label, params in conn.calls if label == "eligibility"]
        self.assertEqual(eligibility, (INSTANT, REVIEWER))
        inserted, = [params for label, params in conn.calls if label == "insert_punch"]
        self.assertEqual(inserted[-1], INSTANT)

    def test_rejected_instant_day_writes_nothing(self):
        conn, _, error = self.run_punch(PunchRequest(kind="clock_in", manager_id=REVIEWER), eligible=False)
        self.assertEqual(error.detail["code"], "reviewer_ineligible")
        self.assertIn(("eligibility", (INSTANT, REVIEWER)), conn.calls)
        self.assert_no_writes(conn)

    def test_scheduled_non_clock_in_and_replay_keep_database_clock(self):
        cases = {
            "scheduled": (PunchRequest(kind="clock_in", shift_id=SHIFT, manager_id=REVIEWER), {}),
            "clock_out": (PunchRequest(kind="clock_out"), {}),
            "replay": (
                PunchRequest(kind="clock_in", request_id=(replayed := uuid4()), manager_id=REVIEWER),
                {"replay": ScriptedConnection.row((EMPLOYEE, replayed, None, "clock_in"))},
            ),
        }
        for name, (body, script) in cases.items():
            with self.subTest(case=name):
                conn, _, error = self.run_punch(body, **script)
                self.assertIsNone(error)
                self.assertNotIn("clock", conn.labels())
                for label, params in conn.calls:
                    if label == "insert_punch":
                        self.assertIsNone(params[-1], "insert keeps clock_timestamp() when no instant is captured")

    def test_picker_uses_current_wall_clock_through_the_shared_statement(self):
        canonical = attendance.ELIGIBLE_REVIEWERS_SQL
        self.assertIn("clock_timestamp()", canonical)
        self.assertNotIn("now()", canonical)

        from api.db import GatewayDatabase

        gateway = GatewayDatabase()
        executed = []
        cursor = Mock()
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        conn = Mock()
        conn.cursor.return_value = cursor
        result = Mock()
        result.fetchall.return_value = []
        with (
            patch.object(gateway, "_publication_session", return_value=nullcontext(conn)),
            patch("api.db.execute_statement", side_effect=lambda _cur, sql, *args: executed.append((sql, args)) or result),
        ):
            gateway.fetch_tenant_managers(str(uuid4()), EMPLOYEE)
        self.assertEqual(executed, [(canonical, ((None,),))])


# spec: F73.ac38 — A canonical eligible reviewer creates one punch and one pending approval atomically
class EligibleReviewerTests(PunchRoutingCase):
    def test_eligible_reviewer_orders_lock_replay_eligibility_then_atomic_inserts(self):
        request_id = uuid4()
        conn, row, error = self.run_punch(PunchRequest(kind="clock_in", request_id=request_id, manager_id=REVIEWER))
        self.assertIsNone(error)
        self.assertEqual(row["id"], request_id)
        self.assertTrue(row["unscheduled"])
        labels = conn.labels()
        self.assertEqual(labels[:2], ["lock", "lookup"])
        self.assertLess(labels.index("eligibility"), labels.index("tx_enter"))
        self.assertEqual(
            labels[labels.index("tx_enter"):],
            ["tx_enter", "insert_punch", "insert_approval", "tx_commit"],
        )
        approval, = [params for label, params in conn.calls if label == "insert_approval"]
        self.assertEqual(approval, (EMPLOYEE, request_id, REVIEWER))


# spec: F73.ac39 — Replaying an accepted request returns its recorded result without duplicate rows
class ReplayTests(PunchRoutingCase):
    def test_replay_precedes_validation_even_when_reviewer_is_now_ineligible_or_missing(self):
        request_id = uuid4()
        recorded = ScriptedConnection.row((EMPLOYEE, request_id, None, "clock_in"))
        for manager in (REVIEWER, None, uuid4()):
            with self.subTest(manager=manager):
                conn, row, error = self.run_punch(
                    PunchRequest(kind="clock_in", request_id=request_id, manager_id=manager),
                    replay=recorded, eligible=False,
                )
                self.assertIsNone(error)
                self.assertEqual(row["id"], request_id)
                self.assertEqual(conn.labels(), ["lock", "lookup"])

    def test_replay_with_changed_kind_still_conflicts_without_writes(self):
        request_id = uuid4()
        recorded = ScriptedConnection.row((EMPLOYEE, request_id, None, "clock_in"))
        conn, _, error = self.run_punch(
            PunchRequest(kind="clock_out", request_id=request_id), replay=recorded,
        )
        self.assertEqual(error.status, 409)
        self.assert_no_writes(conn)


# spec: F73.ac40 — Scheduled punches and non-clock-in actions retain their contracts
class UnchangedContractTests(PunchRoutingCase):
    def test_scheduled_clock_in_ignores_reviewer_and_never_checks_eligibility(self):
        for manager in (None, REVIEWER):
            with self.subTest(manager=manager):
                conn, row, error = self.run_punch(
                    PunchRequest(kind="clock_in", shift_id=SHIFT, manager_id=manager), eligible=False,
                )
                self.assertIsNone(error)
                self.assertFalse(row["unscheduled"])
                self.assertNotIn("eligibility", conn.labels())
                self.assertNotIn("insert_approval", conn.labels())

    def test_unscheduled_non_clock_in_kinds_need_no_reviewer(self):
        for kind in ("clock_out", "break_start", "break_end"):
            with self.subTest(kind=kind):
                conn, row, error = self.run_punch(PunchRequest(kind=kind), eligible=False)
                self.assertIsNone(error)
                self.assertTrue(row["unscheduled"])
                self.assertNotIn("eligibility", conn.labels())
                self.assertEqual(conn.labels().count("insert_punch"), 1)
                self.assertNotIn("insert_approval", conn.labels())


# spec: F73.ac41 — Failed approval insertion rolls back the punch
class ApprovalFailureTests(PunchRoutingCase):
    def test_approval_failure_aborts_the_transaction_that_inserted_the_punch(self):
        failure = RuntimeError("approval insert failed")
        conn = ScriptedConnection(approval_error=failure)
        with patch.object(attendance, "_query", conn.query), self.assertRaises(RuntimeError):
            punch(conn, EMPLOYEE, PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=REVIEWER))
        labels = conn.labels()
        self.assertEqual(
            labels[labels.index("tx_enter"):],
            ["tx_enter", "insert_punch", "insert_approval", "tx_rollback"],
        )

    def test_approval_privilege_failure_maps_to_403_after_rollback(self):
        from psycopg.errors import InsufficientPrivilege

        conn, _, error = self.run_punch(
            PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=REVIEWER),
            approval_error=InsufficientPrivilege("denied"),
        )
        self.assertEqual(error.status, 403)
        self.assertEqual(conn.labels()[-1], "tx_rollback")


def _client(storage):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal(str(uuid4()), str(uuid4()), "staff", employee_id=EMPLOYEE)
    app = create_app(
        auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
        availability_database=storage, onboarding_service=Mock(),
    )
    return TestClient(app, headers={"Authorization": "Bearer signed"})


# spec: F73.ac36 — Reviewer rejection reaches the client as a specific 4xx detail
# spec: F73.ac37 — A malformed reviewer ID is rejected before the repository is called
class GatewayContractTests(unittest.TestCase):
    def test_reviewer_errors_surface_code_and_message(self):
        storage = Mock()
        for code in ("reviewer_required", "reviewer_ineligible"):
            with self.subTest(code=code):
                storage.record_punch.side_effect = AttendanceError(422, {"code": code, "message": "Choose a manager."})
                response = _client(storage).post("/me/punch", json={"kind": "clock_in"})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"]["code"], code)

    def test_malformed_reviewer_never_reaches_repository(self):
        storage = Mock()
        for manager in ("not-a-uuid", 7, "", "00000000-0000-0000-0000-00000000000"):
            with self.subTest(manager=manager):
                response = _client(storage).post("/me/punch", json={"kind": "clock_in", "manager_id": manager})
                self.assertEqual(response.status_code, 422)
        storage.record_punch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
