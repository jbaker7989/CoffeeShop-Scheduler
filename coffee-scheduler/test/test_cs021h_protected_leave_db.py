"""CS-021h — trusted protected-leave producer against real PostgreSQL (disposable DATABASE_URL).

Proves the canonical reader + guarded self-cover boundary under the actual deployed RLS roles:
the protected fact is resolved only from a tenant-scoped canonical authority, a forged request /
free-text time-off reason cannot create it, an unprivileged session cannot write it, tenant and
employee isolation hold, a stale reclassification is re-read inside the action transaction, and the
refusal is a stable minimal response that leaks no cause, classification or record lineage.

The canonical source for the classification is not yet approved (NYC-ESSTA-NO-REPLACE stays VERIFY),
so a RESTRICTED SYNTHETIC FIXTURE table `protected_leave_facts` stands in for it here under test
authority only — no production migration grants write access. Fixtures run inside one rollback-only
transaction; role scope is switched with SET ROLE / RESET ROLE (the seeding superuser bypasses RLS,
app_rw / app_employee are subject to it).

Run: DATABASE_URL=postgresql://... python3 -m pytest test/test_cs021h_protected_leave_db.py -q
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import psycopg
except ImportError:
    psycopg = None

from api.leave_cover import (  # noqa: E402
    ESSTA_RULE_ID,
    LeaveFactsUnavailable,
    SelfCoverForbidden,
    classify_leave,
    guard_self_cover,
)

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
NY = ZoneInfo("America/New_York")
SHIFT_START = datetime(2027, 6, 7, 9, 0, tzinfo=NY)
SHIFT_END = SHIFT_START + timedelta(hours=6)


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class ProtectedLeaveDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        if not self._relation_present():
            self.fail("migration 0052 must be applied to the disposable database")
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant = self.seed_tenant()

    def _relation_present(self) -> bool:
        return bool(self.conn.execute("SELECT to_regclass('public.protected_leave_facts')").fetchone()[0])

    def seed_tenant(self):
        tenant = uuid4()
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, jurisdiction, timezone) "
            "VALUES (%s, %s, 'ESSTA test', 'active', 'NY-STATE+NYC', 'America/New_York')",
            (tenant, f"essta-{tenant.hex}"),
        )
        self.conn.execute(
            "INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s, %s, false)",
            (tenant, uuid4()),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 5)", (tenant,))
        for emp in (1003, 1004):
            self.conn.execute("""
                INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                    hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled)
                VALUES (%s,%s,'Barista',3,5,20,'open',0,40,'1990-01-01',false)
            """, (tenant, emp))
        self.conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, applies_school_status,
                applies_day_type, metric, value_text, unit, consequence, priority, effective_from,
                verification_status, verified_on, source_citation, source_url)
            VALUES (%s, %s, 'NYC', 'PROCESS', 'ANY', 'ANY', 'process',
                'Cannot require employee to find replacement', 'PROCESS', 'Agent owns coverage search',
                80, '2020-01-01', 'VERIFIED', '2020-01-01', 'Synthetic approval',
                'https://example.test/synthetic-rule')
        """, (tenant, ESSTA_RULE_ID))
        return tenant

    def _fact(self, employee_id, classification, start, end, source="nyc-essta-attestation", version="v1"):
        self.conn.execute("RESET ROLE")
        self.conn.execute(
            "INSERT INTO public.protected_leave_facts (tenant_id, employee_id, classification, "
            "effective_start, effective_end, source, source_version) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (self.tenant, employee_id, classification, start, end, source, version),
        )

    def _time_off(self, employee_id, reason):
        self.conn.execute("RESET ROLE")
        self.conn.execute(
            "INSERT INTO time_off_requests (tenant_id, employee_id, start_date, end_date, reason) "
            "VALUES (%s,%s,%s,%s,%s)",
            (self.tenant, employee_id, SHIFT_START.date(), SHIFT_END.date(), reason),
        )

    def as_rw(self, tenant=None):
        self.conn.execute("RESET ROLE")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant or self.tenant),))
        self.conn.execute("SET ROLE app_rw")

    def as_employee(self, employee_id):
        self.conn.execute("RESET ROLE")
        self.conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(self.tenant),))
        self.conn.execute("SELECT set_config('app.employee_id', %s, false)", (str(employee_id),))
        self.conn.execute("SET ROLE app_employee")

    def _guard(self, employee_id=1003, requires_self_cover=True):
        return guard_self_cover(
            self.conn, tenant_id=self.tenant, location_id=5, employee_id=employee_id, role="Barista",
            shift_start=SHIFT_START, shift_end=SHIFT_END, requires_self_cover=requires_self_cover,
        )

    # spec: F19.ac7 — the canonical reader classifies a protected fact under the deployed RLS role.
    def test_reader_classifies_protected(self):
        self._fact(1003, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        self.assertEqual(classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END).status, "protected")

    # spec: F19.ac7 — end to end, a canonical protected leave denies mandatory self-cover BEFORE side effects.
    def test_protected_denies_required_self_cover(self):
        self._fact(1003, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        with self.assertRaises(SelfCoverForbidden):
            self._guard()

    # spec: F19.ac7 — an ordinary canonical change may require finding cover and succeeds when authorized.
    def test_ordinary_allows_required_self_cover(self):
        self._fact(1003, "ordinary", SHIFT_START - timedelta(hours=1), SHIFT_END + timedelta(hours=1))
        self.as_rw()
        self.assertTrue(self._guard()["allowed"])

    # spec: F19.ac11 — a historical version cannot hide the approved applicable rule.
    def test_selects_active_verified_rule_over_expired_version(self):
        self._fact(1003, "ordinary", SHIFT_START, SHIFT_END)
        self.conn.execute("""
            UPDATE labor_rules SET effective_to = '2026-01-01' WHERE tenant_id = %s
        """, (self.tenant,))
        self.conn.execute("""
            INSERT INTO labor_rules (
                tenant_id, rule_id, jurisdiction, enforcement, metric, effective_from,
                verification_status, verified_on, source_citation, source_url,
                applies_school_status, applies_day_type, value_text, unit, consequence, priority
            )
            SELECT tenant_id, rule_id, jurisdiction, enforcement, metric, '2026-01-01',
                   verification_status, verified_on, source_citation, source_url,
                   applies_school_status, applies_day_type, value_text, unit, consequence, priority
            FROM labor_rules WHERE tenant_id = %s
        """, (self.tenant,))
        self.as_rw()
        self.assertTrue(self._guard()["allowed"])

    # spec: F19.ac11 — an ordinary classification cannot open a staged rule.
    def test_unverified_active_rule_denies_required_cover(self):
        self._fact(1003, "ordinary", SHIFT_START, SHIFT_END)
        self.conn.execute("""
            UPDATE labor_rules SET verification_status = 'VERIFY' WHERE tenant_id = %s
        """, (self.tenant,))
        self.as_rw()
        with self.assertRaises(SelfCoverForbidden):
            self._guard()

    # spec: F19.ac11 — a shift that spans rule versions needs a single approved scope.
    def test_shift_spanning_rule_versions_denies_required_cover(self):
        start = SHIFT_START.replace(hour=23)
        end = start + timedelta(hours=6)
        self._fact(1003, "ordinary", start, end)
        self.conn.execute("""
            UPDATE labor_rules SET effective_to = '2027-06-08' WHERE tenant_id = %s
        """, (self.tenant,))
        self.conn.execute("""
            INSERT INTO labor_rules (
                tenant_id, rule_id, jurisdiction, enforcement, metric, effective_from,
                verification_status, verified_on, source_citation, source_url,
                applies_school_status, applies_day_type, value_text, unit, consequence, priority
            )
            SELECT tenant_id, rule_id, jurisdiction, enforcement, metric, '2027-06-08',
                   verification_status, verified_on, source_citation, source_url,
                   applies_school_status, applies_day_type, value_text, unit, consequence, priority
            FROM labor_rules WHERE tenant_id = %s
        """, (self.tenant,))
        self.as_rw()
        with self.assertRaises(SelfCoverForbidden):
            guard_self_cover(
                self.conn, tenant_id=self.tenant, location_id=5, employee_id=1003, role="Barista",
                shift_start=start, shift_end=end, requires_self_cover=True,
            )

    # spec: F19.ac12 — the action's tenant must match its database scope.
    def test_guard_rejects_mismatched_authorized_tenant(self):
        self._fact(1003, "ordinary", SHIFT_START, SHIFT_END)
        other = self.seed_tenant_other()
        self.as_rw()
        with self.assertRaises(SelfCoverForbidden):
            guard_self_cover(
                self.conn, tenant_id=other, location_id=5, employee_id=1003, role="Barista",
                shift_start=SHIFT_START, shift_end=SHIFT_END, requires_self_cover=True,
            )

    # spec: F19.ac7 — a free-text "sick" time-off reason is NOT an authoritative fact; it fails closed.
    def test_free_text_reason_is_insufficient(self):
        self._time_off(1003, "sick")  # ordinary time-off record with a protected-sounding reason
        self.as_rw()
        self.assertEqual(classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END).status, "unknown")
        with self.assertRaises(SelfCoverForbidden):
            self._guard()

    # spec: F19.ac7 — an explicit "unknown" fact overlapping an ordinary one never reads as ordinary.
    def test_explicit_unknown_over_ordinary_fails_closed(self):
        self._fact(1003, "ordinary", SHIFT_START - timedelta(hours=1), SHIFT_END + timedelta(hours=1))
        self._fact(1003, "unknown", SHIFT_START + timedelta(hours=1), SHIFT_START + timedelta(hours=2))
        self.as_rw()
        self.assertEqual(classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END).status, "unknown")
        with self.assertRaises(SelfCoverForbidden):
            self._guard()

    # spec: F19.ac7 — a fall-back DST shift span (01:45 fold=0 -> 01:15 fold=1) covered by a protected
    # fact is ordered by absolute time and denies mandatory self-cover (not rejected as reversed).
    def test_dst_fall_back_span_denies_self_cover(self):
        start = datetime(2027, 11, 7, 1, 45, tzinfo=NY, fold=0)
        end = datetime(2027, 11, 7, 1, 15, tzinfo=NY, fold=1)
        self._fact(1003, "protected", start - timedelta(hours=1), end + timedelta(hours=1))
        self.as_rw()
        self.assertEqual(classify_leave(self.conn, 1003, start, end).status, "protected")
        with self.assertRaises(SelfCoverForbidden):
            guard_self_cover(
                self.conn, tenant_id=self.tenant, location_id=5, employee_id=1003, role="Barista",
                shift_start=start, shift_end=end, requires_self_cover=True,
            )

    # spec: F19.ac7 — an unscoped (no role/tenant) session cannot read authoritative facts.
    def test_unscoped_read_fails_closed(self):
        self.conn.execute("RESET ROLE")  # superuser, no app.tenant_id scope set
        self.conn.execute("SELECT set_config('app.tenant_id', '', false)")
        with self.assertRaises(LeaveFactsUnavailable):
            classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END)

    # spec: F19.ac7 — a missing canonical source (accessor absent in production) fails closed.
    def test_absent_source_fails_closed(self):
        self.conn.execute("RESET ROLE")
        self.conn.execute("DROP FUNCTION public.read_protected_leave_facts(integer, timestamptz, timestamptz)")
        self.as_rw()
        with self.assertRaises(LeaveFactsUnavailable):
            classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END)
        with self.assertRaises(SelfCoverForbidden):
            self._guard()

    # spec: F19.ac7 — classifications are private: no app role may SELECT the base relation directly.
    def test_base_relation_is_not_directly_readable_by_app_roles(self):
        self._fact(1003, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.conn.execute("SELECT classification FROM public.protected_leave_facts")

    # spec: F19.ac7 — tenant isolation: tenant B's protected fact is invisible to tenant A (fails closed).
    def test_tenant_isolation(self):
        other = self.seed_tenant_other()
        self.conn.execute("RESET ROLE")
        self.conn.execute(
            "INSERT INTO public.protected_leave_facts (tenant_id, employee_id, classification, "
            "effective_start, effective_end, source, source_version) VALUES (%s,1003,'protected',%s,%s,'x','v1')",
            (other, SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1)),
        )
        self.as_rw()  # tenant A
        self.assertEqual(classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END).status, "unknown")

    def seed_tenant_other(self):
        tenant = uuid4()
        self.conn.execute("RESET ROLE")
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status, jurisdiction, timezone) "
            "VALUES (%s, %s, 'other', 'active', 'NY-STATE+NYC', 'America/New_York')",
            (tenant, f"other-{tenant.hex}"),
        )
        self.conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 5)", (tenant,))
        self.conn.execute("""
            INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled)
            VALUES (%s,1003,'Barista',3,5,20,'open',0,40,'1990-01-01',false)
        """, (tenant,))  # the composite FK requires the employee to exist in the other tenant
        return tenant

    # spec: F19.ac7 — employee isolation: another employee's protected fact does not protect this one.
    def test_employee_isolation(self):
        self._fact(1004, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        self.assertEqual(classify_leave(self.conn, 1003, SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — no app role is a writer: even app_rw (the most privileged) cannot create a fact.
    def test_no_app_role_can_write_a_fact(self):
        for setup in (self.as_rw, lambda: self.as_employee(1003)):
            setup()
            # A savepoint contains the expected privilege abort so the next role can be checked.
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO public.protected_leave_facts (tenant_id, employee_id, classification, "
                    "effective_start, effective_end, source, source_version) "
                    "VALUES (%s,1003,'ordinary',%s,%s,'x','v1')",
                    (self.tenant, SHIFT_START, SHIFT_END),
                )

    # spec: F19.ac7 — a stale reclassification is re-read inside the action transaction (retry-safe).
    def test_stale_reclassification_is_rechecked(self):
        self._fact(1003, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        with self.assertRaises(SelfCoverForbidden):
            self._guard()
        self.conn.execute("RESET ROLE")
        self.conn.execute(
            "UPDATE public.protected_leave_facts SET classification = 'ordinary' WHERE employee_id = 1003"
        )
        self.as_rw()
        self.assertTrue(self._guard()["allowed"])

    # spec: F19.ac11 — a downgrade cannot erase the evidence needed for verified decisions.
    def test_migration_refuses_to_discard_retained_facts(self):
        from importlib import import_module
        from unittest.mock import patch

        self._fact(1003, "protected", SHIFT_START, SHIFT_END)
        migration = import_module("db.migrations.versions.0052_cs021h_protected_leave_facts")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "retained protected-leave"):
            with self.conn.transaction(), patch.object(migration.op, "execute", self.conn.execute):
                migration.downgrade()
        self.assertTrue(self._relation_present())

    # spec: F19.ac7 — privacy: the refusal and the fixture relation carry no leave cause / reason.
    def test_refusal_and_relation_leak_no_cause(self):
        self._fact(1003, "protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))
        self.as_rw()
        try:
            self._guard()
            self.fail("expected SelfCoverForbidden")
        except SelfCoverForbidden as err:
            blob = f"{err} {err.code} {err.alternatives}".lower()
            for leak in ("protected", "sick", "safe", "prenatal", "medical", "reason", "attestation"):
                self.assertNotIn(leak, blob)
        self.conn.execute("RESET ROLE")
        columns = {
            row[0] for row in self.conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'protected_leave_facts'"
            ).fetchall()
        }
        self.assertNotIn("reason", columns)  # the canonical fact is cause-free by construction
        self.assertNotIn("cause", columns)


if __name__ == "__main__":
    unittest.main()
