"""Rollback-only edit and migration checks against a PostgreSQL DB at head.

The DATABASE_URL role must be able to seed fixtures and assume app_ro and app_rw.
"""

import os
import sys
import unittest
from contextlib import contextmanager
from datetime import date
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

try:
    import psycopg
except ImportError:
    psycopg = None

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DSN = os.environ.get("DATABASE_URL")
WEEK = date(2027, 1, 4)
START = "2027-01-04T14:00:00Z"
END = "2027-01-04T18:00:00Z"


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class DraftEditTests(unittest.TestCase):
    def setUp(self):
        from api.db import GatewayDatabase

        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant = uuid4()
        self.db = GatewayDatabase()
        self.enterContext(patch.object(self.db, "_pool_for_request", return_value=Mock(connection=self.borrow)))
        self.seed()

    @contextmanager
    def borrow(self):
        # The gateway commits to a savepoint inside the rollback-only fixture.
        with self.conn.transaction():
            yield self.conn
            self.conn.execute("RESET ROLE")
            self.conn.execute("SELECT set_config('app.tenant_id', '', true)")

    def seed(self):
        self.conn.execute("""
            INSERT INTO tenants (id, slug, name, status, timezone)
            VALUES (%s, %s, 'Draft edit test', 'active', 'America/New_York')
        """, (self.tenant, f"draft-edit-{self.tenant.hex}"))
        self.conn.execute("""
            INSERT INTO stores (tenant_id, location_id, stations, max_staff_on_floor) VALUES (%s, 17, 3, 3)
        """, (self.tenant,))
        self.conn.execute("""
            INSERT INTO store_hours (tenant_id, location_id, day_of_week, open_time, close_time)
            VALUES (%s, 17, 'Monday', '09:00', '13:00')
        """, (self.tenant,))
        self.conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s, 'test')", (self.tenant,))
        self.conn.execute("""
            INSERT INTO employees (tenant_id, employee_id, dob, hourly_rate, is_enrolled, role)
            VALUES (%s, 11, '2012-01-01', 20, false, 'Barista'), (%s, 12, '2000-01-01', 20, false, 'Barista')
        """, (self.tenant, self.tenant))
        self.conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, applies_age_max,
                                     metric, operator, value_num, unit, effective_from, verification_status)
            VALUES (%s, 'draft-minor-cap', 'US-FED', 'HARD', 17, 'hours_per_day', '<=', 4, 'HOURS',
                    '2020-01-01', 'VERIFIED')
        """, (self.tenant,))
        self.conn.execute("""
            INSERT INTO coverage_rules (tenant_id, rule_id, value, unit)
            SELECT %s, rule_id, value, unit FROM (VALUES
                ('COV-MIN-CREW', '1', 'HEADCOUNT'),
                ('COV-KEYHOLDER-OPEN', '0', 'HEADCOUNT'), ('COV-KEYHOLDER-CLOSE', '0', 'HEADCOUNT'),
                ('COV-FPC', '0', 'HEADCOUNT'), ('COV-PEAK-SKILL', '0', 'HEADCOUNT'),
                ('COV-BREAK-RELIEF', NULL, 'FLAG'), ('COV-UTIL-TARGET', '0.8', 'RATIO')
            ) AS fixture(rule_id, value, unit)
        """, (self.tenant,))
        self.actor = self.conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role)
            VALUES (%s, 'manager@example.test', 'fixture', 'manager') RETURNING id
        """, (self.tenant,)).fetchone()[0]
        self.schedule = self.conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s, 17, %s, 'draft') RETURNING schedule_id
        """, (self.tenant, WEEK)).fetchone()[0]
        self.baseline = self.conn.execute("""
            INSERT INTO shifts (tenant_id, schedule_id, location_id, start_at, end_at, role)
            VALUES (%s, %s, 17, %s, %s, 'Barista') RETURNING shift_id
        """, (self.tenant, self.schedule, START, END)).fetchone()[0]
        self.conn.execute("""
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, 12)
        """, (self.tenant, self.baseline))

    def add(self, revision=1, end=END):
        from api.schedule_edit_request import AssignmentAdd

        return self.edit(revision, operation="add", payload=AssignmentAdd(
            employee_id=11, role="Barista", start_at=START, end_at=end,
        ))

    def edit(self, revision, **kwargs):
        return self.db.edit_schedule_assignment(str(self.tenant), str(self.actor), self.schedule, revision, **kwargs)

    def roster(self):
        return self.db.fetch_schedule(str(self.tenant), location_id=17, week_start=WEEK, include_draft=True)

    def state(self):
        return self.conn.execute("""
            SELECT row_version, status, version,
                   (SELECT count(*) FROM shifts WHERE tenant_id = %s),
                   (SELECT count(*) FROM shift_assignments WHERE tenant_id = %s),
                   (SELECT count(*) FROM audit_log WHERE tenant_id = %s)
            FROM schedules WHERE tenant_id = %s AND schedule_id = %s
        """, (self.tenant, self.tenant, self.tenant, self.tenant, self.schedule)).fetchone()

    # spec: F74.ac9
    def test_add_move_remove_bump_revision_and_write_audit(self):
        from api.schedule_edit_request import AssignmentSpan

        added = self.add()
        self.assertEqual(added["row_version"], 2)
        self.assertEqual([warning["rule_id"] for warning in added["warnings"]], ["COV-UTIL-TARGET"])
        old_id = UUID(added["assignment_id"].split(":")[0])
        self.assertIn(old_id, [shift["shift_id"] for shift in self.roster()["shifts"]])
        moved = self.edit(2, operation="move", assignment=(old_id, 11), payload=AssignmentSpan(
            start_at="2027-01-04T15:00:00Z", end_at=END,
        ))
        new_id = UUID(moved["assignment_id"].split(":")[0])
        roster = self.roster()
        self.assertEqual(roster["row_version"], 3)
        self.assertEqual({shift["shift_id"] for shift in roster["shifts"]}, {self.baseline, new_id})
        self.assertEqual(self.edit(3, operation="remove", assignment=(new_id, 11))["row_version"], 4)
        self.assertEqual([shift["shift_id"] for shift in self.roster()["shifts"]], [self.baseline])
        self.assertEqual(self.state(), (4, "draft", 1, 3, 3, 3))
        self.assertEqual(self.conn.execute("""
            SELECT actor_id, actor_type, action, before->>'row_version',
                   after->>'row_version', after->>'operation'
            FROM audit_log WHERE tenant_id = %s AND target_id = %s ORDER BY id
        """, (self.tenant, self.schedule)).fetchall(), [
            (self.actor, "tenant_user", "schedule.edit", "1", "2", "add"),
            (self.actor, "tenant_user", "schedule.edit", "2", "3", "move"),
            (self.actor, "tenant_user", "schedule.edit", "3", "4", "remove"),
        ])

    # spec: F74.ac7
    def test_minor_cap_refuses_and_cites_the_rule(self):
        from api.schedule_publish import PublicationError

        before = self.state()
        with self.assertRaises(PublicationError) as raised:
            self.add(end="2027-01-04T19:00:00Z")
        self.assertEqual(raised.exception.status, 422)
        self.assertEqual(raised.exception.detail["issues"][0]["rule_id"], "draft-minor-cap")
        self.assertEqual(self.state(), before)

    # spec: F74.ac9
    def test_removing_the_only_crew_member_is_refused(self):
        from api.schedule_publish import PublicationError

        before = self.state()
        with self.assertRaises(PublicationError) as raised:
            self.edit(1, operation="remove", assignment=(self.baseline, 12))
        self.assertEqual(raised.exception.status, 422)
        self.assertEqual({issue["rule_id"] for issue in raised.exception.detail["issues"]}, {"COV-MIN-CREW"})
        self.assertEqual(self.state(), before)
        self.assertEqual(len(self.roster()["shifts"]), 1)

    # spec: F74.ac8
    def test_published_and_superseded_are_immutable_and_other_tenants_are_invisible(self):
        from api.schedule_publish import PublicationError

        with self.assertRaises(PublicationError) as foreign:
            self.db.edit_schedule_assignment(
                str(uuid4()), str(self.actor), self.schedule, 1, operation="remove", assignment=(self.baseline, 12),
            )
        self.assertEqual(foreign.exception.status, 404)
        for status in ("published", "superseded"):
            with self.subTest(status=status):
                self.conn.execute("""
                    UPDATE schedules SET status = %s WHERE tenant_id = %s AND schedule_id = %s
                """, (status, self.tenant, self.schedule))
                before = self.state()
                with self.assertRaises(PublicationError) as raised:
                    self.add()
                self.assertEqual((raised.exception.status, raised.exception.detail["code"]), (409, "not_draft"))
                self.assertEqual(self.state(), before)

    # spec: F74.ac10
    def test_stale_revision_does_not_write_and_fresh_revision_succeeds(self):
        from api.schedule_publish import PublicationError

        added = self.add()
        key = (UUID(added["assignment_id"].split(":")[0]), 11)
        before = self.state()
        with self.assertRaises(PublicationError) as raised:
            self.edit(1, operation="remove", assignment=key)
        self.assertEqual((raised.exception.status, raised.exception.detail["code"]), (409, "stale_version"))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.edit(2, operation="remove", assignment=key)["row_version"], 3)

    # spec: F74.ac9
    def test_audit_failure_rolls_back_the_assignment_and_revision(self):
        self.conn.execute("UPDATE tenant_users SET is_active = false WHERE id = %s", (self.actor,))
        before = self.state()
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.add()
        self.assertEqual(self.state(), before)
        self.assertEqual([shift["shift_id"] for shift in self.roster()["shifts"]], [self.baseline])

    # spec: F74.ac11
    def test_migration_round_trip_preserves_existing_assignment_grants(self):
        migration = import_module("db.migrations.versions.0031_cs077_draft_edit")

        def objects():
            return self.conn.execute("""
                SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                               AND table_name = 'schedules' AND column_name = 'row_version'),
                       to_regprocedure('public.record_schedule_edit(uuid,uuid,text,integer,uuid,uuid)') IS NOT NULL,
                       has_table_privilege('app_rw', 'public.shifts', 'INSERT')
                       AND has_table_privilege('app_rw', 'public.shifts', 'UPDATE')
                       AND has_table_privilege('app_rw', 'public.shifts', 'DELETE')
                       AND has_table_privilege('app_rw', 'public.shift_assignments', 'INSERT')
                       AND has_table_privilege('app_rw', 'public.shift_assignments', 'UPDATE')
                       AND has_table_privilege('app_rw', 'public.shift_assignments', 'DELETE')
            """).fetchone()

        self.assertEqual(objects(), (True, True, True))
        with self.conn.transaction(force_rollback=True), patch.object(migration.op, "execute", self.conn.execute):
            migration.downgrade()
            self.assertEqual(objects(), (False, False, True))
            migration.upgrade()
            self.assertEqual(objects(), (True, True, True))
            self.assertEqual(self.state()[0], 1)


if __name__ == "__main__":
    unittest.main()
