"""CS-021d reviewed planned-supervision evidence paths through explanation grounding.

After the canonical ``NYC-FPC-COVERAGE`` activation the verified rule binds on every NYC store-day,
and the per-shift explanation path (``agents.explanation.grounding``) threads reviewed planned
supervision into ``engine.judge``. Reviewed duty records who was *designated* to supervise; it is
presence only where an actual same-store roster assignment overlaps that reviewed on-duty time —
exactly the intersection the publication preflight (``site_supervision.issues_for_week``) applies —
so an explanation never claims continuous coverage for a roster that publication would refuse.

These rollback-only PostgreSQL checks drive the real ``gather_evidence`` entry point against the
canonical seed with scoped synthetic reviewed evidence (never fabricated actual-presence
observations, never mutating canonical verification) and prove:

* continuous — reviewed duty with adjacent same-store assignments covering it → FPC PASS.
* designated-but-unassigned — reviewed duty with no assignment for that supervisor → gap (FAIL).
* partial — an assignment covering only part of the reviewed duty → gap (FAIL).
* foreign-store — an assignment at a different store does not count → gap (FAIL).
* missing — no reviewed evidence → fail-closed (helper returns ``None``; solver inputs refuse; the
  explanation yields no live facts, keeping planned and actual separate).

The module requires a disposable database and skips only when ``DATABASE_URL`` is unset. A set but
unreachable or misconfigured ``DATABASE_URL`` is surfaced as an error rather than silently skipped.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date, datetime, time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from compliance import site_supervision  # noqa: E402

DATABASE_URL = os.environ.get("DATABASE_URL")
TENANT = "00000000-0000-0000-0000-000000000001"
ZONE = ZoneInfo("America/New_York")
LOCATION = 3
FOREIGN_LOCATION = 5
DAY = date(2026, 12, 7)


def _at(hour):
    return datetime.combine(DAY, time(hour), ZONE)


class _Rollback(Exception):
    pass


@unittest.skipUnless(DATABASE_URL, "DATABASE_URL required for PostgreSQL integration")
class SupervisionEvidencePaths(unittest.TestCase):
    def _session(self, conn):
        from data_access.session import open_session_context

        open_session_context(conn, role="app_rw", tenant_id=TENANT)

    def _explained_employee(self, conn, exclude):
        cutoff = DAY.replace(year=DAY.year - 18)
        employee_id, = conn.execute(
            """
            SELECT employee_id FROM employees
            WHERE tenant_id = %s AND home_location_id = %s AND deleted_at IS NULL
              AND is_enrolled = false AND dob IS NOT NULL AND dob <= %s
              AND hourly_rate IS NOT NULL AND employee_id <> %s
            ORDER BY employee_id LIMIT 1
            """,
            (TENANT, LOCATION, cutoff, exclude),
        ).fetchone()
        return employee_id

    def _build(self, conn, supervisor_shifts):
        """Seed one reviewed store-day (operating + duty for a supervisor) plus a draft schedule
        with an explained shift, and assign the reviewed supervisor to ``supervisor_shifts`` (a list
        of ``(location_id, start, end)``). Returns the explained shift id."""
        from supervision_fixtures import seed_planned_coverage

        supervisor = seed_planned_coverage(conn, tenant_id=TENANT, location_id=LOCATION, day=DAY,
                                            zone=ZONE, window=(9, 11))
        explained = self._explained_employee(conn, exclude=supervisor)
        schedule = uuid4()
        conn.execute(
            "INSERT INTO schedules (tenant_id, schedule_id, location_id, week_start, status) "
            "VALUES (%s, %s, %s, %s, 'draft')",
            (TENANT, schedule, LOCATION, DAY),
        )
        shift = uuid4()
        conn.execute(
            "INSERT INTO shifts (tenant_id, shift_id, schedule_id, location_id, start_at, end_at, role) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'Barista')",
            (TENANT, shift, schedule, LOCATION, _at(9), _at(11)),
        )
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, %s)",
                     (TENANT, shift, explained))
        for location_id, begin, finish in supervisor_shifts:
            peer = uuid4()
            conn.execute(
                "INSERT INTO shifts (tenant_id, shift_id, schedule_id, location_id, start_at, end_at, role) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'Barista')",
                (TENANT, peer, schedule, location_id, begin, finish),
            )
            conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, %s)",
                         (TENANT, peer, supervisor))
        return shift

    def _fpc(self, conn, shift):
        from agents.explanation.grounding import gather_evidence

        evidence = gather_evidence(conn, TENANT, shift)
        return [fact for fact in evidence.facts if fact.rule_id == site_supervision.RULE_ID]

    # spec: F19.ac9 — reviewed duty with adjacent same-store assignments covering it passes.
    def test_continuous_adjacent_assignment_passes(self):
        import psycopg

        try:
            with psycopg.connect(DATABASE_URL) as conn, conn.transaction():
                self._session(conn)
                shift = self._build(conn, [(LOCATION, _at(9), _at(10)), (LOCATION, _at(10), _at(11))])
                facts = self._fpc(conn, shift)
                self.assertTrue(facts, "the verified FPC rule must appear in the explanation")
                self.assertTrue(all(fact.result == "PASS" for fact in facts), facts)
                raise _Rollback()
        except _Rollback:
            pass

    # spec: F19.ac9 — a designated supervisor with no assignment in this schedule is not presence.
    def test_designated_but_unassigned_supervisor_is_a_gap(self):
        import psycopg

        try:
            with psycopg.connect(DATABASE_URL) as conn, conn.transaction():
                self._session(conn)
                shift = self._build(conn, [])
                facts = self._fpc(conn, shift)
                self.assertTrue(facts)
                self.assertTrue(all(fact.result == "FAIL" for fact in facts), facts)
                raise _Rollback()
        except _Rollback:
            pass

    # spec: F19.ac9 — an assignment covering only part of the reviewed duty leaves a gap.
    def test_partial_same_store_assignment_is_a_gap(self):
        import psycopg

        try:
            with psycopg.connect(DATABASE_URL) as conn, conn.transaction():
                self._session(conn)
                shift = self._build(conn, [(LOCATION, _at(9), _at(10))])
                facts = self._fpc(conn, shift)
                self.assertTrue(facts)
                self.assertTrue(all(fact.result == "FAIL" for fact in facts), facts)
                raise _Rollback()
        except _Rollback:
            pass

    # spec: F19.ac9 — an assignment at a different store does not satisfy same-store coverage.
    def test_foreign_store_assignment_does_not_cover(self):
        import psycopg

        try:
            with psycopg.connect(DATABASE_URL) as conn, conn.transaction():
                self._session(conn)
                shift = self._build(conn, [(FOREIGN_LOCATION, _at(9), _at(11))])
                facts = self._fpc(conn, shift)
                self.assertTrue(facts)
                self.assertTrue(all(fact.result == "FAIL" for fact in facts), facts)
                raise _Rollback()
        except _Rollback:
            pass

    # spec: F19.ac9 — missing reviewed evidence fails closed and yields no live explanation facts.
    def test_missing_reviewed_evidence_fails_closed(self):
        import psycopg

        from agents.scheduler.inputs import MissingInputError, _load_supervision

        try:
            with psycopg.connect(DATABASE_URL) as conn, conn.transaction():
                self._session(conn)
                self.assertIsNone(
                    site_supervision.planned_supervision(conn, TENANT, LOCATION, DAY, ZONE, [])
                )
                with self.assertRaises(MissingInputError):
                    _load_supervision(conn, [SimpleNamespace(location_id=LOCATION)], (DAY, DAY))
                # The explanation path judges live without reviewed evidence: judge fails closed, so
                # gather_evidence returns no facts (planned and actual stay separate; no silent pass).
                schedule = uuid4()
                conn.execute(
                    "INSERT INTO schedules (tenant_id, schedule_id, location_id, week_start, status) "
                    "VALUES (%s, %s, %s, %s, 'draft')",
                    (TENANT, schedule, LOCATION, DAY),
                )
                shift = uuid4()
                conn.execute(
                    "INSERT INTO shifts (tenant_id, shift_id, schedule_id, location_id, start_at, end_at, role) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 'Barista')",
                    (TENANT, shift, schedule, LOCATION, _at(9), _at(11)),
                )
                conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s, %s, %s)",
                             (TENANT, shift, self._explained_employee(conn, exclude=0)))
                self.assertEqual(self._fpc(conn, shift), [])
                raise _Rollback()
        except _Rollback:
            pass


if __name__ == "__main__":
    unittest.main()
