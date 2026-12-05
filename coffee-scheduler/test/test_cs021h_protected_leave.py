"""CS-021h producer tests. Set DATABASE_URL to exercise the rollback-only PostgreSQL fixture."""

import os
import unittest
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from test_labor_compliance import TENANT, rule, snapshot

from agents.staff_comms.protected_leave import (
    build_call_out_proposal,
    derive_protected_leave,
    is_protected_category,
)
from compliance.engine import ComplianceUnavailable, evaluate
from data_access.session import open_session_context

DSN = os.environ.get("DATABASE_URL")
EMPLOYEE = 1003
DAY = date(2026, 11, 18)
START = datetime(2026, 11, 18, 9, tzinfo=ZoneInfo("America/New_York"))
SHIFT = UUID("490b800a-527b-42ef-9d39-405fe7b88bbd")
RULE_ID = "NYC-ESSTA-NO-REPLACE"
ESSTA = rule(
    rule_id=RULE_ID, jurisdiction="NYC", enforcement="PROCESS", metric="process",
    operator=None, value_num=None, unit="PROCESS", verification_status="VERIFY",
)
CATEGORIES = ("sick", "safe", "vacation", "personal")


class CategoryMapping(unittest.TestCase):
    # spec: F19.ac13
    def test_known_categories(self):
        for category, expected in zip(CATEGORIES, (True, True, False, False), strict=True):
            self.assertIs(is_protected_category(category), expected)

    # spec: F19.ac15
    def test_unknown_and_missing_category_raise_without_echoing_input(self):
        for category in ("unrecognized-leave-marker", None):
            with self.assertRaisesRegex(ValueError, "^Unknown leave category$"):
                is_protected_category(category)


@unittest.skipUnless(DSN, "DATABASE_URL required for rollback-only PostgreSQL integration")
class ProducerFixture(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(DSN, prepare_threshold=None, connect_timeout=5)
        self.addCleanup(self.conn.close)
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.conn.execute(sql.SQL("""
            CREATE TABLE public.leave_events (
                tenant_id uuid NOT NULL,
                employee_id integer NOT NULL,
                shift_id uuid,
                starts_on date,
                ends_on date,
                category text NOT NULL CONSTRAINT leave_category CHECK (category IN ({})),
                status text NOT NULL CHECK (status IN ('recorded', 'approved', 'pending', 'cancelled', 'rejected')),
                created_at timestamptz NOT NULL DEFAULT now(),
                deleted_at timestamptz,
                deleted_by uuid,
                CHECK (
                    (shift_id IS NOT NULL AND starts_on IS NULL AND ends_on IS NULL)
                    OR (shift_id IS NULL AND starts_on IS NOT NULL AND ends_on >= starts_on AND ends_on IS NOT NULL)
                )
            )
        """).format(sql.SQL(", ").join(map(sql.Literal, CATEGORIES))))
        self.conn.execute("ALTER TABLE public.leave_events ENABLE ROW LEVEL SECURITY")
        self.conn.execute("ALTER TABLE public.leave_events FORCE ROW LEVEL SECURITY")
        self.conn.execute("""
            CREATE POLICY leave_tenant ON public.leave_events
                USING (tenant_id = public.app_current_tenant())
        """)
        self.conn.execute("""
            CREATE POLICY leave_visibility ON public.leave_events AS RESTRICTIVE
                USING (deleted_at IS NULL OR current_setting('app.show_deleted', true) = 'on')
        """)
        self.conn.execute("GRANT SELECT ON public.leave_events TO app_ro")

    def seed(self, category, *, tenant=TENANT, employee=EMPLOYEE, shift=SHIFT,
             starts_on=None, ends_on=None, status="approved", deleted=False):
        self.conn.execute("""
            INSERT INTO public.leave_events
                (tenant_id, employee_id, shift_id, starts_on, ends_on, category, status, deleted_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)
        """, (tenant, employee, shift, starts_on, ends_on, category, status, deleted))

    def derive(self, scope=SHIFT, *, tenant=TENANT):
        return derive_protected_leave(
            self.conn, tenant_id=tenant, employee_id=EMPLOYEE, shift_id_or_day=scope,
        )

    def build(self, **extra):
        return build_call_out_proposal(
            self.conn, tenant_id=TENANT, employee_id=EMPLOYEE, location_id=5, role="Barista",
            start_at=START, end_at=START + timedelta(hours=6), breaks=[],
            shift_day=DAY, requires_employee_to_find_cover=True, **extra,
        )

    # spec: F19.ac11
    # spec: F19.ac13
    def test_authoritative_categories_and_statuses(self):
        for category, expected in zip(CATEGORIES, (True, True, False, False), strict=True):
            for status in ("recorded", "approved"):
                with self.subTest(expected=expected, status=status):
                    with self.conn.transaction(force_rollback=True):
                        self.seed(category, status=status)
                        self.assertIs(self.derive(), expected)

    # spec: F19.ac13
    # spec: F19.ac15
    def test_missing_and_non_authoritative_rows(self):
        self.assertIsNone(self.derive())
        self.seed(CATEGORIES[0], status="pending")
        self.seed(CATEGORIES[1], status="cancelled")
        self.seed(CATEGORIES[2], status="rejected")
        self.assertIsNone(self.derive())
        self.seed(CATEGORIES[3])
        self.assertIs(self.derive(), False)

    # spec: F19.ac13 — derived only from canonical rows (shift id or inclusive day range)
    # spec: F19.ac15 — fail closed when no single authoritative fact applies
    # spec: F19.ac17 — tenant-scoped match on shift id and local day range
    def test_shift_and_inclusive_day_range(self):
        self.seed(CATEGORIES[0], employee=EMPLOYEE + 1)
        self.seed(CATEGORIES[0], shift=uuid4())
        self.assertIsNone(self.derive())
        self.seed(CATEGORIES[1], shift=None, starts_on=DAY - timedelta(days=2), ends_on=DAY)
        self.assertIs(self.derive(DAY), True)
        self.assertIsNone(self.derive(DAY + timedelta(days=1)))
        self.assertIs(self.build(shift_id=SHIFT).protected_leave, True)
        self.seed(CATEGORIES[2])
        self.assertIs(self.derive(), False)
        with self.assertRaises(ComplianceUnavailable):
            evaluate(self.build(shift_id=SHIFT), snapshot=snapshot([ESSTA]))

    # spec: F19.ac15
    def test_contradictory_authoritative_rows_fail_closed(self):
        self.seed(CATEGORIES[0])
        self.seed(CATEGORIES[1], status="recorded")
        self.assertIs(self.derive(), True)
        self.seed(CATEGORIES[2])
        self.assertIsNone(self.derive())
        with self.assertRaisesRegex(ComplianceUnavailable, RULE_ID):
            evaluate(self.build(shift_id=SHIFT), snapshot=snapshot([ESSTA]))

    # spec: F19.ac15
    # spec: F19.ac16
    def test_drift_or_missing_category_fails_closed_without_logging(self):
        self.conn.execute("ALTER TABLE public.leave_events DROP CONSTRAINT leave_category")
        self.conn.execute("ALTER TABLE public.leave_events ALTER COLUMN category DROP NOT NULL")
        self.seed(CATEGORIES[0])
        for category in ("unrecognized-leave-marker", None):
            with self.conn.transaction(force_rollback=True):
                self.seed(category)
                with self.assertNoLogs():
                    self.assertIsNone(self.derive())

    # spec: F19.ac15
    def test_unknown_status_is_not_ignored_even_with_protected_row(self):
        self.conn.execute("ALTER TABLE public.leave_events DROP CONSTRAINT leave_events_status_check")
        self.seed(CATEGORIES[0])
        self.seed(CATEGORIES[2], status="unrecognized-status")
        self.assertIsNone(self.derive())

    # spec: F19.ac15
    # spec: F19.ac17
    def test_unreadable_source_rolls_back_session_context(self):
        self.seed(CATEGORIES[0])
        self.conn.execute("SET LOCAL app.tenant_id TO '00000000-0000-0000-0000-000000000002'")
        self.conn.execute("REVOKE SELECT ON public.leave_events FROM app_ro")
        query = "SELECT current_user, current_setting('app.tenant_id', true)"
        original = self.conn.execute(query).fetchone()
        self.assertIsNone(self.derive())
        self.assertEqual(self.conn.execute(query).fetchone(), original)
        self.conn.execute("GRANT SELECT ON public.leave_events TO app_ro")
        self.assertIs(self.derive(), True)
        self.assertEqual(self.conn.execute(query).fetchone(), original)

    # spec: F19.ac15
    # spec: F19.ac17
    def test_table_without_active_rls_is_untrusted(self):
        self.seed(CATEGORIES[0])
        self.conn.execute("ALTER TABLE public.leave_events DISABLE ROW LEVEL SECURITY")
        self.assertIsNone(self.derive())

    # spec: F19.ac15
    def test_missing_source_fails_closed(self):
        self.conn.execute("ALTER TABLE public.leave_events RENAME TO unavailable_leave_fixture")
        with self.assertNoLogs():
            self.assertIsNone(self.derive())

    # spec: F19.ac12
    def test_spoofed_fields_cannot_enter_call_out_proposal(self):
        request = {
            "protected_leave": True,
            "leave_category": CATEGORIES[0],
            "reason": "request-only-reason-marker",
            "call_out_reason": CATEGORIES[0],
        }
        for expected in (None, False):
            with self.subTest(expected=expected):
                if expected is False:
                    self.seed(CATEGORIES[2], shift=None, starts_on=DAY, ends_on=DAY)
                for field, value in request.items():
                    with self.assertRaisesRegex(TypeError, "unexpected keyword argument"):
                        self.build(**{field: value})
                item = self.build()
                self.assertIs(item.protected_leave, expected)
                self.assertIsNone(item.call_out_reason)
                if expected is None:
                    with self.assertRaises(ComplianceUnavailable):
                        evaluate(item, snapshot=snapshot([ESSTA]))
                else:
                    self.assertEqual(evaluate(item, snapshot=snapshot([ESSTA])).results[0].result, "PASS")

    # spec: F19.ac14
    def test_end_to_end_binding_essta_fail_and_ordinary_pass(self):
        for category, expected in ((CATEGORIES[1], "FAIL"), (CATEGORIES[3], "PASS")):
            with self.subTest(expected=expected):
                with self.conn.transaction(force_rollback=True):
                    self.seed(category, shift=None, starts_on=DAY, ends_on=DAY)
                    item = self.build()
                    evaluation = evaluate(item, snapshot=snapshot([ESSTA]))
                    self.assertEqual([(row.rule_id, row.result) for row in evaluation.results], [(RULE_ID, expected)])
                    self.assertEqual([row.rule_id for row in evaluation.binding], [RULE_ID] if expected == "FAIL" else [])
                    self.assertFalse(evaluation.claims_legal_accuracy)

    # spec: F19.ac16
    def test_cause_free_proposal_results_rule_eval_log_and_logs(self):
        self.conn.execute("ALTER TABLE public.leave_events ADD COLUMN reason text")
        self.seed(CATEGORIES[1], shift=None, starts_on=DAY, ends_on=DAY)
        marker = "source-only-reason-marker"
        self.conn.execute("UPDATE public.leave_events SET reason = %s", (marker,))
        clock = datetime.now(START.tzinfo)
        with self.assertNoLogs():
            item = self.build()
            with self.conn.transaction(force_rollback=True):
                open_session_context(self.conn, role="app_rw", tenant_id=TENANT)
                evaluation = evaluate(item, snapshot=snapshot([ESSTA]), persist=True, conn=self.conn, clock=clock)
                notes = self.conn.execute("""
                    SELECT notes FROM public.rule_eval_log
                    WHERE employee_id = %s AND rule_id = %s AND evaluated_at = %s
                """, (EMPLOYEE, RULE_ID, clock)).fetchall()
                self.assertEqual(notes, [(evaluation.results[0].reason,)])
        self.assertIsNone(item.call_out_reason)
        for output in (item, evaluation, notes):
            for forbidden in (*CATEGORIES, marker):
                self.assertNotIn(forbidden, repr(output).lower())

    # spec: F19.ac11
    # spec: F19.ac17
    def test_cross_tenant_and_soft_deleted_rows_are_never_trusted(self):
        foreign = uuid4()
        self.seed(CATEGORIES[0], tenant=foreign)
        self.seed(CATEGORIES[1], deleted=True)
        self.conn.execute("SET LOCAL app.show_deleted TO 'on'")
        self.assertIsNone(self.derive())
        self.assertIs(self.derive(tenant=foreign), True)
        self.seed(CATEGORIES[2])
        self.assertIs(self.derive(), False)

    # spec: F19.ac17
    def test_unset_tenant_guc_cannot_see_a_proven_visible_row(self):
        self.seed(CATEGORIES[0])
        with self.conn.transaction(force_rollback=True):
            self.conn.execute("SET LOCAL ROLE app_ro")
            who, tenant = self.conn.execute("SELECT current_user, current_setting('app.tenant_id', true)").fetchone()
            self.assertEqual(who, "app_ro")
            self.assertIn(tenant, (None, ""))
            self.assertEqual(self.conn.execute("SELECT count(*) FROM public.leave_events").fetchone(), (0,))
            self.assertIsNone(self.derive(tenant=None))
            self.assertIs(self.derive(), True)
            self.assertEqual(self.conn.execute("SELECT count(*) FROM public.leave_events").fetchone(), (0,))

    # spec: F19.ac18
    def test_canonical_rule_stays_verify(self):
        with self.conn.transaction(force_rollback=True):
            open_session_context(self.conn, role="app_ro", tenant_id=TENANT)
            self.assertEqual(self.conn.execute("""
                SELECT verification_status, verified_on FROM public.labor_rules WHERE rule_id = %s
            """, (RULE_ID,)).fetchall(), [("VERIFY", None)])


if __name__ == "__main__":
    unittest.main()
