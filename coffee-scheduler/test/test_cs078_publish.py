"""CS-078 integration tests. Set DATABASE_URL to a migrated PostgreSQL test DB.

All fixture changes and publishes are rolled back. The connection must be able to
seed the fixtures and assume app_ro, app_rw, and app_employee.
"""

import os
import sys
import unittest
from contextlib import contextmanager
from datetime import date, datetime
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

try:
    import psycopg
except ImportError:
    psycopg = None

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DSN = os.environ.get("DATABASE_URL")
WEEK = date(2027, 1, 4)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class SchedulePublicationTests(unittest.TestCase):
    def setUp(self):
        from api.db import GatewayDatabase

        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, self.other_tenant = uuid4(), uuid4()
        self.actor = self.seed(self.tenant)
        self.other_actor = self.seed(self.other_tenant)
        self.db = GatewayDatabase()
        self.enterContext(patch.object(self.db, "_pool_for_request", return_value=Mock(connection=self.borrow)))

    @contextmanager
    def borrow(self):
        # Keep successful gateway changes in our rollback-only outer transaction.
        with self.conn.transaction():
            yield self.conn
            self.conn.execute("RESET ROLE")
            self.conn.execute("SELECT set_config('app.tenant_id', '', true), set_config('app.employee_id', '', true)")

    def seed(self, tenant):
        self.conn.execute(
            """
            INSERT INTO tenants (id, slug, name, status, timezone)
            VALUES (%s, %s, 'Publish test', 'active', 'America/New_York')
        """,
            (tenant, f"publish-test-{tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 17)", (tenant,))
        self.conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s, 'synthetic')", (tenant,))
        self.conn.execute(
            """
            INSERT INTO employees (tenant_id, employee_id, dob, hourly_rate, is_enrolled, role)
            VALUES (%s, 11, '2012-01-01', 20, false, 'Barista'), (%s, 12, '2000-01-01', 20, false, 'Barista')
        """,
            (tenant, tenant),
        )
        self.conn.execute(
            """
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, applies_age_max,
                                     metric, operator, value_num, unit, effective_from, verification_status)
            VALUES (%s,'f74-minor-day','US-FED','HARD',17,'hours_per_day','<=',4,'HOURS','2020-01-01','VERIFIED')
        """,
            (tenant,),
        )
        return self.conn.execute(
            """
            INSERT INTO tenant_users (tenant_id, email, password_hash, role)
            VALUES (%s, 'manager@example.test', 'fixture', 'manager') RETURNING id
        """,
            (tenant,),
        ).fetchone()[0]

    def draft(self, employee=11, end="18:00", *, tenant=None):
        tenant = tenant or self.tenant
        schedule_id = self.conn.execute(
            """
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 17, %s, 'draft') RETURNING schedule_id
        """,
            (tenant, WEEK),
        ).fetchone()[0]
        shift_id = self.conn.execute(
            """
            INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, start_at, end_at, role)
            VALUES (%s, %s, 17, 'bar', '2027-01-04T14:00:00Z', %s, 'Barista') RETURNING shift_id
        """,
            (tenant, schedule_id, datetime.fromisoformat(f"2027-01-04T{end}:00+00:00")),
        ).fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id, is_meal_break_covered)
            VALUES (%s, %s, %s, true)
        """,
            (tenant, shift_id, employee),
        )
        return schedule_id, shift_id

    def publish(self, schedule):
        return self.db.publish_schedule(str(self.tenant), str(self.actor), schedule)

    # spec: F74.ac1
    # spec: F74.ac6
    def test_publish_metadata_snapshot_grants_and_audit(self):
        schedule, shift = self.draft()
        published = self.publish(schedule)
        self.assertEqual(
            ("published", 1, str(self.actor)), (published["status"], published["version"], published["published_by"])
        )
        history = self.db.fetch_schedule_versions(str(self.tenant), schedule)
        self.assertEqual(1, len(history))
        self.assertEqual(published["published_at"], history[0]["published_at"])
        self.assertEqual(self.actor, history[0]["published_by"])
        self.assertIsNone(history[0]["diff"])
        self.assertEqual(
            [
                {
                    "shift_id": str(shift),
                    "location_id": 17,
                    "employee_id": 11,
                    "role": "Barista",
                    "station_id": "bar",
                    "start_at": "2027-01-04T14:00:00+00:00",
                    "end_at": "2027-01-04T18:00:00+00:00",
                    "is_meal_break_covered": True,
                }
            ],
            history[0]["snapshot"],
        )
        self.assertEqual(
            (False, False, False),
            self.conn.execute("""
            SELECT has_table_privilege('app_rw', 'schedule_versions', 'UPDATE'),
                   has_table_privilege('app_rw', 'schedule_versions', 'DELETE'),
                   has_table_privilege('app_rw', 'audit_log', 'INSERT')
        """).fetchone(),
        )
        self.assertEqual(
            [(True, True), (True, True)],
            self.conn.execute("""
            SELECT relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE oid IN ('public.schedule_versions'::regclass, 'public.schedule_notifications'::regclass)
        """).fetchall(),
        )
        self.assertEqual(
            (self.actor, "tenant_user", "schedule.publish", {"version": 1, "changed": True}),
            self.conn.execute(
                """
            SELECT actor_id, actor_type, action, after FROM audit_log WHERE tenant_id = %s AND target_id = %s
        """,
                (self.tenant, schedule),
            ).fetchone(),
        )

    # spec: F74.ac2
    # spec: F74.ac5
    def test_republish_replaces_roster_and_preserves_diff(self):
        first, shift = self.draft()
        self.publish(first)
        second, replacement = self.draft(employee=12)
        self.assertEqual(2, self.publish(second)["version"])
        history = self.db.fetch_schedule_versions(str(self.tenant), second)
        self.assertEqual([2, 1], [row["version"] for row in history])
        self.assertEqual(
            history[0]["diff"],
            {
                "added": history[0]["snapshot"],
                "removed": history[1]["snapshot"],
                "changed": [],
            },
        )
        self.assertEqual(str(shift), history[0]["diff"]["removed"][0]["shift_id"])
        self.assertEqual(
            ("superseded",),
            self.conn.execute(
                "SELECT status FROM schedules WHERE tenant_id = %s AND schedule_id = %s",
                (self.tenant, first),
            ).fetchone(),
        )
        self.assertEqual([], self.db.fetch_employee_schedule(str(self.tenant), 11, WEEK)["shifts"])
        self.assertEqual(
            [replacement],
            [row["shift_id"] for row in self.db.fetch_employee_schedule(str(self.tenant), 12, WEEK)["shifts"]],
        )
        with self.assertRaises(psycopg.errors.UniqueViolation), self.conn.transaction():
            self.conn.execute(
                """
                INSERT INTO schedules (tenant_id, location_id, week_start, status) VALUES (%s, 17, %s, 'published')
            """,
                (self.tenant, WEEK),
            )

    # spec: F74.ac4
    def test_retry_identical_draft_and_notification_scope(self):
        first, _ = self.draft()
        self.publish(first)
        self.assertFalse(self.publish(first)["changed"])
        duplicate, _ = self.draft()
        self.assertFalse(self.publish(duplicate)["changed"])
        second, _ = self.draft(employee=12)
        self.publish(second)
        foreign, _ = self.draft(tenant=self.other_tenant)
        self.db.publish_schedule(str(self.other_tenant), str(self.other_actor), foreign)
        from api.schedule_publish import PublicationError

        with self.assertRaises(PublicationError) as not_found:
            self.db.fetch_schedule_versions(str(self.tenant), foreign)
        self.assertEqual(404, not_found.exception.status)
        self.assertEqual(
            [second, first],
            [
                row["schedule_id"]
                for row in sorted(
                    self.db.fetch_employee_notifications(str(self.tenant), 11),
                    key=lambda row: -row["version"],
                )
            ],
        )
        (own,) = self.db.fetch_employee_notifications(str(self.tenant), 12)
        (other,) = self.db.fetch_employee_notifications(str(self.other_tenant), 11)
        self.assertIsNone(self.db.mark_employee_notification_read(str(self.tenant), 11, own["id"]))
        self.assertIsNone(self.db.mark_employee_notification_read(str(self.tenant), 11, other["id"]))
        from data_access.session import open_session_context

        with self.conn.transaction(force_rollback=True):
            open_session_context(self.conn, role="app_employee", tenant_id=self.tenant, employee_id=11)
            self.assertEqual(2, self.conn.execute("SELECT count(*) FROM schedule_notifications").fetchone()[0])
            self.assertEqual(
                0,
                self.conn.execute(
                    "UPDATE schedule_notifications SET read_at = now() WHERE id IN (%s, %s)",
                    (own["id"], other["id"]),
                ).rowcount,
            )
        read = self.db.mark_employee_notification_read(str(self.tenant), 12, own["id"])
        self.assertIsNotNone(read["read_at"])
        self.assertEqual(read, self.db.mark_employee_notification_read(str(self.tenant), 12, own["id"]))

    # spec: F74.ac3
    def test_hard_cap_refuses_publish_and_clean_draft_passes(self):
        from api.schedule_publish import PublicationError, preflight

        def check_draft(schedule):
            # This fixture lends an open rollback-only transaction. Exercise the same
            # preflight under app_ro without changing that transaction after seeding.
            with self.db._publication_session("app_ro", str(self.tenant)) as conn:
                return preflight(conn, str(self.tenant), schedule)

        draft, _ = self.draft(end="19:00")
        check = check_draft(draft)
        self.assertFalse(check["can_publish"])
        with self.assertRaises(PublicationError) as caught:
            self.publish(draft)
        self.assertEqual(409, caught.exception.status)
        self.assertEqual(check["issues"], caught.exception.detail["issues"])
        self.assertEqual("f74-minor-day", check["issues"][0]["rule_id"])
        self.assertEqual([], self.db.fetch_schedule_versions(str(self.tenant), draft))
        self.assertEqual(
            ("draft", None),
            self.conn.execute(
                """
            SELECT status, published_at FROM schedules WHERE tenant_id = %s AND schedule_id = %s
        """,
                (self.tenant, draft),
            ).fetchone(),
        )
        clean, _ = self.draft()
        self.assertTrue(check_draft(clean)["can_publish"])
        self.assertTrue(self.publish(clean)["changed"])

    # spec: F74.ac6
    def test_failure_at_audit_rolls_back_all_publication_writes(self):
        first, _ = self.draft()
        self.publish(first)
        second, _ = self.draft(employee=12)
        self.conn.execute("UPDATE tenant_users SET is_active = false WHERE id = %s", (self.actor,))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.publish(second)
        self.assertEqual(
            [first], [row["schedule_id"] for row in self.db.fetch_schedule_versions(str(self.tenant), second)]
        )
        self.assertEqual([], self.db.fetch_employee_notifications(str(self.tenant), 12))
        self.assertEqual(
            {"published", "draft"},
            {
                row[0]
                for row in self.conn.execute(
                    "SELECT status FROM schedules WHERE tenant_id = %s",
                    (self.tenant,),
                )
            },
        )

    # spec: F74.ac6
    def test_migration_round_trip(self):
        migration = import_module("db.migrations.versions.0030_cs078_schedule_publish")
        dependents = (import_module(f"db.migrations.versions.{name}") for name in (
            # CS-021i 0058 adds roster triggers that use lock_schedule_evidence_write() (0038).
            "0058_cs021i_duty_producer",
            # CS-021j 0057 adds a trigger that uses lock_schedule_evidence_write() (0038).
            "0057_cs021j_equipment_catalog",
            "0054_cs021f_meal_policy", "0053_cs018b_callout_intake", "0051_cs021e_employer_workday_authority",
            # CS-021c 0050 adds triggers that use lock_schedule_evidence_write() (0038), so it must be
            # torn down before 0038's function can drop.
            "0050_cs021c_minor_duty_evidence",
            "0046_cs079_due_reservation_lookup", "0045_cs079_claim_outcome_inbox", "0044_cs021d_actual_review_lookup",
            "0043_cs079_quote_acknowledgement", "0042_cs021d_actual_supervision", "0041_cs021d_publication_evidence", "0040_cs021d_supervision_intake", "0039_cs021d_site_supervision",
            "0038_cs079_claims", "0037_cs079_open_shift_postings",
        ))

        def check_objects(expected):
            self.assertEqual(
                (expected,) * 5,
                self.conn.execute("""
                SELECT to_regclass('public.schedule_versions') IS NOT NULL,
                       to_regclass('public.schedule_notifications') IS NOT NULL,
                       to_regclass('public.schedules_one_publication') IS NOT NULL,
                       to_regprocedure('public.record_schedule_publish(uuid,uuid,boolean)') IS NOT NULL,
                       EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_schema = 'public' AND table_name = 'schedules' AND column_name = 'version')
            """).fetchone(),
            )

        check_objects(True)
        with self.conn.transaction(force_rollback=True), patch.object(migration.op, "execute", self.conn.execute):
            for dependent in dependents:
                dependent.downgrade()
            migration.downgrade()
            check_objects(False)
            migration.upgrade()
            check_objects(True)


if __name__ == "__main__":
    unittest.main()
