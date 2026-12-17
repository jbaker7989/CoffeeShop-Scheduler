"""BUG-111 PostgreSQL checks for server-enforced unscheduled clock-in reviewer routing.

Opt-in and disposable only. Both variables are required; nothing connects otherwise:

    BUG111_DATABASE_INTEGRATION=1
    DATABASE_URL=postgresql://<owner>@<host>:<port>/<disposable db>   # migrated to head (>= 0063)

The DSN must belong to the schema owner (the role that ran ``alembic upgrade head``), because
fixtures insert tenants/users directly and the rollback test creates a transaction-local trigger.
Requests then run through the production gateway repository (``GatewayDatabase``) under
``app_employee``. Most tests run inside one forced-rollback transaction; the concurrent
request-ID test commits a uniquely named synthetic tenant, as the existing CS-075 race tests do.
All identities are generated synthetic fixtures.
"""

import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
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

ENABLED = os.environ.get("BUG111_DATABASE_INTEGRATION") == "1"
DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://") if ENABLED else ""
SKIP_REASON = "set BUG111_DATABASE_INTEGRATION=1 and a disposable DATABASE_URL (psycopg required)"
PUNCHER = 11


def seed_tenant(conn, timezone="America/New_York"):
    """A synthetic tenant with store 1 and the punching staff employee 11."""
    conn.execute("RESET ROLE")
    tenant = uuid4()
    conn.execute(
        "INSERT INTO tenants (id, slug, name, status, timezone) VALUES (%s, %s, 'BUG-111 test', 'active', %s)",
        (tenant, f"bug111-{tenant.hex}", timezone),
    )
    conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
    add_employee(conn, tenant, PUNCHER)
    return tenant


def add_employee(conn, tenant, employee_id):
    conn.execute("""
        INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
            hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, first_name)
        VALUES (%s, %s, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, 'Synthetic')
        ON CONFLICT DO NOTHING
    """, (tenant, employee_id))


def add_reviewer(conn, tenant, employee_id, *, role="manager", active=True, linked=True,
                 day_offset=0, local_time="12:00", scheduled=True, assignment_deleted=False):
    """A tenant user optionally linked to an employee assigned a shift on a tenant-local day.

    ``day_offset`` is relative to the tenant-local current date, which is exactly the day the
    canonical ``list_scheduled_managers`` lookup evaluates.
    """
    conn.execute("RESET ROLE")
    if linked:
        add_employee(conn, tenant, employee_id)
    user = conn.execute("""
        INSERT INTO tenant_users (tenant_id, email, password_hash, role, is_active, employee_id)
        VALUES (%s, %s, 'fixture-only', %s, %s, %s) RETURNING id
    """, (tenant, f"reviewer-{uuid4().hex[:12]}@example.test", role, active,
          employee_id if linked else None)).fetchone()[0]
    if linked and scheduled:
        shift = conn.execute("""
            WITH zone AS (
                SELECT timezone, (now() AT TIME ZONE timezone)::date + %s AS day FROM tenants WHERE id = %s
            ), schedule AS (
                INSERT INTO schedules (tenant_id, location_id, week_start, status)
                SELECT %s, 1, day, 'draft' FROM zone RETURNING tenant_id, schedule_id
            )
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT s.tenant_id, s.schedule_id, 1, (z.day + %s::time) AT TIME ZONE z.timezone,
                   (z.day + %s::time) AT TIME ZONE z.timezone + interval '4 hours', 'Manager'
            FROM schedule s, zone z RETURNING shift_id
        """, (day_offset, tenant, tenant, local_time, local_time)).fetchone()[0]
        conn.execute("""
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id, deleted_at)
            VALUES (%s, %s, %s, CASE WHEN %s THEN now() END)
        """, (tenant, shift, employee_id, assignment_deleted))
    return user


def gateway_client(conn_factory, tenant, employee_id=PUNCHER):
    """The authenticated production HTTP gateway and repository; only the pool is substituted."""
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.db import GatewayDatabase
    from auth.service import Principal, TenantAuthService

    gateway = GatewayDatabase()
    pool = Mock()
    pool.connection.side_effect = conn_factory
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal(
        str(tenant), str(uuid4()), "staff", employee_id=employee_id,
    )
    app = create_app(
        auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
        availability_database=gateway, onboarding_service=Mock(),
    )
    patcher = patch.object(gateway, "_pool_for_request", return_value=pool)
    return gateway, patcher, TestClient(app, headers={"Authorization": "Bearer fixture"})


@unittest.skipUnless(DSN and psycopg, SKIP_REASON)
class ReviewerRoutingDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant = seed_tenant(self.conn)
        self.gateway, patcher, self.client = gateway_client(lambda: nullcontext(self.conn), self.tenant)
        self.enterContext(patcher)
        self.enterContext(self.client)

    def counts(self, tenant=None):
        self.conn.execute("RESET ROLE")
        return self.conn.execute("""
            SELECT (SELECT count(*) FROM time_entries WHERE tenant_id = %(t)s),
                   (SELECT count(*) FROM unscheduled_punch_approvals WHERE tenant_id = %(t)s)
        """, {"t": tenant or self.tenant}).fetchone()

    def post(self, **payload):
        return self.client.post("/me/punch", json={"kind": "clock_in", "request_id": str(uuid4())} | payload)

    def listed(self):
        response = self.client.get("/me/managers")
        self.assertEqual(response.status_code, 200, response.text)
        return {row["id"] for row in response.json()["managers"]}

    # spec: F73.ac36 — A new unscheduled clock-in without a reviewer is rejected without a punch
    def test_missing_reviewer_is_rejected_without_writes(self):
        add_reviewer(self.conn, self.tenant, 21)
        for payload in ({}, {"manager_id": None}, {"request_id": None}):
            with self.subTest(payload=payload):
                response = self.post(**payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"]["code"], "reviewer_required")
        self.assertEqual(self.counts(), (0, 0))

    # spec: F73.ac37 — An ineligible reviewer is rejected without a punch or approval
    def test_ineligible_reviewers_are_rejected_without_writes(self):
        foreign = seed_tenant(self.conn)
        candidates = {
            "staff": add_reviewer(self.conn, self.tenant, 23, role="staff"),
            "read_only": add_reviewer(self.conn, self.tenant, 24, role="read_only"),
            "inactive_manager": add_reviewer(self.conn, self.tenant, 25, active=False),
            "unscheduled_manager": add_reviewer(self.conn, self.tenant, 26, day_offset=2),
            "unlinked_manager": add_reviewer(self.conn, self.tenant, 27, linked=False),
            "deleted_assignment": add_reviewer(self.conn, self.tenant, 28, assignment_deleted=True),
            "foreign_tenant_manager": add_reviewer(self.conn, foreign, 21),
            "unknown": uuid4(),
        }
        self.assertEqual(self.listed(), set())
        for name, reviewer in candidates.items():
            with self.subTest(reviewer=name):
                response = self.post(manager_id=str(reviewer))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"]["code"], "reviewer_ineligible")
        with self.subTest(reviewer="malformed"):
            self.assertEqual(self.post(manager_id="not-a-uuid").status_code, 422)
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.counts(foreign), (0, 0))

    # spec: F73.ac37 — Zero scheduled managers leaves no eligible reviewer and no fallback
    def test_no_scheduled_managers_rejects_every_reviewer(self):
        idle = add_reviewer(self.conn, self.tenant, 21, scheduled=False)
        self.assertEqual(self.listed(), set())
        response = self.post(manager_id=str(idle))
        self.assertEqual(response.json()["detail"]["code"], "reviewer_ineligible")
        self.assertEqual(self.counts(), (0, 0))

    # spec: F73.ac38 — A canonical eligible reviewer creates one punch and one pending approval atomically
    def test_eligible_owner_and_manager_each_create_one_punch_and_pending_approval(self):
        reviewers = {
            "manager": add_reviewer(self.conn, self.tenant, 21),
            "owner": add_reviewer(self.conn, self.tenant, 22, role="owner"),
        }
        self.assertEqual(self.listed(), {str(user) for user in reviewers.values()})
        recorded = {}
        for name, reviewer in reviewers.items():
            with self.subTest(reviewer=name):
                response = self.post(manager_id=str(reviewer))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["unscheduled"])
                recorded[response.json()["id"]] = reviewer
        self.conn.execute("RESET ROLE")
        rows = self.conn.execute("""
            SELECT a.time_entry_id::text, a.manager_id, a.status, a.decided_at, a.decided_by, t.shift_id, t.kind
            FROM unscheduled_punch_approvals a
            JOIN time_entries t ON (t.tenant_id, t.id) = (a.tenant_id, a.time_entry_id)
            WHERE a.tenant_id = %s
        """, (self.tenant,)).fetchall()
        self.assertEqual(
            sorted(rows),
            sorted((entry, reviewer, "pending", None, None, None, "clock_in") for entry, reviewer in recorded.items()),
        )
        self.assertEqual(self.counts(), (2, 2))

    # spec: F73.ac37 — Acceptance equals membership in the picker's canonical GET /me/managers list
    # spec: F73.ac38
    def test_validation_scope_equals_picker_scope_for_every_tenant_user(self):
        users = [
            add_reviewer(self.conn, self.tenant, 21),
            add_reviewer(self.conn, self.tenant, 22, role="owner"),
            add_reviewer(self.conn, self.tenant, 23, role="staff"),
            add_reviewer(self.conn, self.tenant, 25, active=False),
            add_reviewer(self.conn, self.tenant, 26, day_offset=-1),
            add_reviewer(self.conn, self.tenant, 27, linked=False),
        ]
        listed = self.listed()
        for user in users:
            with self.subTest(user=str(user)):
                accepted = self.post(manager_id=str(user)).status_code == 200
                self.assertEqual(accepted, str(user) in listed)
        self.assertEqual(self.counts(), (len(listed), len(listed)))

    # spec: F73.ac37 — Eligibility uses the tenant-local scheduled day, not the UTC date
    # spec: F73.ac38
    def test_tenant_local_day_near_utc_midnight(self):
        # UTC+14: a 00:30 local shift on the tenant-local day starts on the previous UTC date,
        # and a 23:30 local shift the day before shares that UTC date but is a different local day.
        tenant = seed_tenant(self.conn, "Pacific/Kiritimati")
        _, patcher, client = gateway_client(lambda: nullcontext(self.conn), tenant)
        self.enterContext(patcher)
        self.enterContext(client)
        today = add_reviewer(self.conn, tenant, 21, local_time="00:30")
        yesterday = add_reviewer(self.conn, tenant, 22, day_offset=-1, local_time="23:30")
        self.conn.execute("RESET ROLE")
        utc_dates = self.conn.execute("""
            SELECT DISTINCT (s.start_at AT TIME ZONE 'UTC')::date FROM shifts s WHERE s.tenant_id = %s
        """, (tenant,)).fetchall()
        self.assertEqual(len(utc_dates), 1, "fixture must place both shifts on one UTC date")
        listed = {row["id"] for row in client.get("/me/managers").json()["managers"]}
        self.assertEqual(listed, {str(today)})
        rejected = client.post("/me/punch", json={"kind": "clock_in", "manager_id": str(yesterday)})
        self.assertEqual(rejected.json()["detail"]["code"], "reviewer_ineligible")
        accepted = client.post("/me/punch", json={"kind": "clock_in", "manager_id": str(today)})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(self.counts(tenant), (1, 1))

    # spec: F73.ac42 — Validation follows the post-lock captured instant's tenant-local day
    def test_validation_follows_captured_instant_across_tenant_local_midnight(self):
        # Controlled seam: api.attendance._server_instant is the single post-lock clock read. The
        # test substitutes one second past the next tenant-local midnight while the transaction's
        # now() and the OS clock stay on the current day, so a now()-based day would pick today.
        from datetime import datetime

        from api import attendance

        today = add_reviewer(self.conn, self.tenant, 21)
        tomorrow = add_reviewer(self.conn, self.tenant, 22, day_offset=1, local_time="00:30")
        self.assertEqual(self.listed(), {str(today)}, "the picker reads the current wall clock")
        self.conn.execute("RESET ROLE")
        instant = self.conn.execute("""
            SELECT ((now() AT TIME ZONE timezone)::date + 1 + time '00:00:01') AT TIME ZONE timezone
            FROM tenants WHERE id = %s
        """, (self.tenant,)).fetchone()[0]
        with patch.object(attendance, "_server_instant", return_value=instant, create=True):
            rejected = self.post(manager_id=str(today))
            accepted = self.post(manager_id=str(tomorrow))
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(rejected.json()["detail"]["code"], "reviewer_ineligible")
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(datetime.fromisoformat(accepted.json()["punched_at"]), instant)
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute(
            "SELECT manager_id FROM unscheduled_punch_approvals WHERE tenant_id = %s", (self.tenant,),
        ).fetchall(), [(tomorrow,)])
        self.assertEqual(self.counts(), (1, 1))

    # spec: F73.ac42 — The recorded punch time is the same post-lock instant used for validation
    def test_recorded_punch_time_is_the_validated_server_instant(self):
        from datetime import datetime

        from api import attendance

        reviewer = add_reviewer(self.conn, self.tenant, 21)
        real = getattr(attendance, "_server_instant", None)
        self.assertIsNotNone(real, "punch() must capture one server instant after the lock")
        captured = []

        def spy(conn):
            captured.append(real(conn))
            return captured[-1]

        transaction_start = self.conn.execute("SELECT now()").fetchone()[0]
        with patch.object(attendance, "_server_instant", side_effect=spy):
            response = self.post(manager_id=str(reviewer))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(captured), 1)
        self.assertGreater(captured[0], transaction_start, "a wall-clock read, not the transaction start")
        self.assertEqual(datetime.fromisoformat(response.json()["punched_at"]), captured[0])

    # spec: F73.ac39 — Replaying an accepted request returns its recorded result without duplicate rows
    def test_replay_after_eligibility_change_returns_recorded_result_and_routing(self):
        reviewer = add_reviewer(self.conn, self.tenant, 21)
        other = add_reviewer(self.conn, self.tenant, 22, role="owner")
        request_id = str(uuid4())
        first = self.post(request_id=request_id, manager_id=str(reviewer))
        self.assertEqual(first.status_code, 200, first.text)
        self.conn.execute("RESET ROLE")
        self.conn.execute("UPDATE tenant_users SET is_active = false WHERE tenant_id = %s AND id = %s",
                          (self.tenant, reviewer))
        for payload in ({"manager_id": str(reviewer)}, {"manager_id": str(other)}, {}):
            with self.subTest(payload=payload):
                again = self.post(request_id=request_id, **payload)
                self.assertEqual(again.status_code, 200, again.text)
                self.assertEqual(again.json(), first.json())
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute(
            "SELECT manager_id FROM unscheduled_punch_approvals WHERE tenant_id = %s", (self.tenant,),
        ).fetchall(), [(reviewer,)])
        self.assertEqual(self.counts(), (1, 1))

    # spec: F73.ac40 — Scheduled punches and non-clock-in actions retain their contracts
    def test_scheduled_and_non_clock_in_punches_need_no_reviewer(self):
        staff = add_reviewer(self.conn, self.tenant, 23, role="staff")
        self.conn.execute("RESET ROLE")
        shift = self.conn.execute("""
            WITH schedule AS (
                INSERT INTO schedules (tenant_id, location_id, week_start, status)
                VALUES (%s, 1, '2027-04-05', 'published') RETURNING tenant_id, schedule_id
            )
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            SELECT tenant_id, schedule_id, 1, '2027-04-05T09:00:00-04:00', '2027-04-05T17:00:00-04:00', 'Barista'
            FROM schedule RETURNING shift_id
        """, (self.tenant,)).fetchone()[0]
        self.conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, %s)",
                          (self.tenant, shift, PUNCHER))
        scheduled = self.post(shift_id=str(shift), manager_id=str(staff))
        self.assertEqual(scheduled.status_code, 200, scheduled.text)
        self.assertFalse(scheduled.json()["unscheduled"])
        for kind in ("clock_out", "break_start", "break_end"):
            with self.subTest(kind=kind):
                response = self.post(kind=kind)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["unscheduled"])
        self.assertEqual(self.counts(), (4, 0))

    # spec: F73.ac41 — Failed approval insertion rolls back the punch
    def test_approval_insert_failure_rolls_back_the_punch(self):
        from api.attendance import AttendanceError
        from api.attendance_request import PunchRequest

        reviewer = add_reviewer(self.conn, self.tenant, 21)
        self.conn.execute("RESET ROLE")
        # Transaction-local fault injection: the outer forced rollback removes both objects.
        self.conn.execute("""
            CREATE FUNCTION pg_temp.bug111_fail_approval() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF current_setting('bug111.fault', true) = 'privilege' THEN
                    RAISE EXCEPTION 'injected' USING ERRCODE = 'insufficient_privilege';
                END IF;
                RAISE EXCEPTION 'injected approval failure';
            END $$;
            CREATE TRIGGER bug111_fail_approval BEFORE INSERT ON public.unscheduled_punch_approvals
                FOR EACH ROW EXECUTE FUNCTION pg_temp.bug111_fail_approval();
        """)
        body = PunchRequest(kind="clock_in", request_id=uuid4(), manager_id=reviewer)
        with self.assertRaises(psycopg.errors.RaiseException):
            self.gateway.record_punch(str(self.tenant), PUNCHER, body)
        self.assertEqual(self.counts(), (0, 0))
        self.conn.execute("SELECT set_config('bug111.fault', 'privilege', true)")
        with self.assertRaises(AttendanceError) as denied:
            self.gateway.record_punch(str(self.tenant), PUNCHER, body)
        self.assertEqual(denied.exception.status, 403)
        self.assertEqual(self.counts(), (0, 0))


@unittest.skipUnless(DSN and psycopg, SKIP_REASON)
class ReviewerRoutingConcurrencyTests(unittest.TestCase):
    # spec: F73.ac39 — Concurrent identical request IDs record one punch and one approval
    # spec: F73.ac38
    def test_concurrent_identical_request_ids_record_one_punch_and_one_approval(self):
        with psycopg.connect(DSN) as setup:
            tenant = seed_tenant(setup)
            reviewer = add_reviewer(setup, tenant, 21)
        _, patcher, client = gateway_client(lambda: psycopg.connect(DSN), tenant)
        self.enterContext(patcher)
        self.enterContext(client)
        payload = {"kind": "clock_in", "request_id": str(uuid4()), "manager_id": str(reviewer)}
        barrier = Barrier(4)

        def submit(_):
            barrier.wait(timeout=10)
            return client.post("/me/punch", json=payload)

        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(submit, range(4)))
        self.assertEqual({response.status_code for response in responses}, {200}, [r.text for r in responses])
        self.assertEqual(len({response.text for response in responses}), 1)
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("""
                SELECT (SELECT count(*) FROM time_entries WHERE tenant_id = %(t)s),
                       (SELECT count(*) FROM unscheduled_punch_approvals WHERE tenant_id = %(t)s)
            """, {"t": tenant}).fetchone(), (1, 1))


if __name__ == "__main__":
    unittest.main()
