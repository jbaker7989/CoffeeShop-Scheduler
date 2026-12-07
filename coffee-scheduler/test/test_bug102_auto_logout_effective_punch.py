"""BUG-102 — the auto-logout sweep must close a corrected session from its effective clock-in.

Needs an explicitly configured, disposable PostgreSQL at migration head (``DATABASE_URL``); without
it every case skips before connecting. Single-connection cases are rollback-only. The race case
commits generated fixtures on separate connections and needs a superuser DSN for scoped cleanup.
"""

import sys
import unittest
from datetime import date
from pathlib import Path

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

import test_cs111_correction_preview as cs111
from test_cs111_correction_preview import DSN, as_role, insert_punch, local, seed_tenant

DAY = date(2027, 4, 5)


def correct_clock_in(conn, tenant, shift, actor, punch_id, at):
    """Preview and approve a correction through the CS-111 service, as a manager would."""
    from api.attendance import correct, preview_correction
    from api.attendance_request import CorrectionRequest

    body = CorrectionRequest(employee_id=11, punch_id=punch_id, punched_at=at, note="Badge reader lag")
    as_role(conn, "app_ro", tenant)
    revision = preview_correction(conn, shift, body)["revision"]
    as_role(conn, "app_rw", tenant)
    return correct(conn, shift, str(actor), body.model_copy(update={"revision": revision}))


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL (disposable PostgreSQL at head) and psycopg are required")
class EffectiveClockInSweepTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, (self.actor, _), self.shift = seed_tenant(self.conn)
        # The tenant default is a meal-break jurisdiction; the base cases use one without a mandated meal.
        self.conn.execute("UPDATE tenants SET jurisdiction = 'CA' WHERE id = %s", (self.tenant,))
        self.raw_in = insert_punch(self.conn, self.tenant, self.shift, "clock_in", local(4, 5, 22))
        self.revised = correct_clock_in(self.conn, self.tenant, self.shift, self.actor, self.raw_in,
                                        "2027-04-05T22:15:00-04:00")

    def sweep(self, now):
        from api.auto_logout import evaluate

        as_role(self.conn, "app_rw", self.tenant)
        return evaluate(self.conn, now)["auto_logged_out"]

    def system_punches(self):
        self.conn.execute("RESET ROLE")
        return self.conn.execute("""
            SELECT kind, punched_at FROM time_entries
            WHERE tenant_id = %s AND source = 'system' ORDER BY punched_at, kind
        """, (self.tenant,)).fetchall()

    def alerts(self):
        self.conn.execute("RESET ROLE")
        return self.conn.execute("""
            SELECT clock_in_id, auto_logout_at FROM auto_logout_alerts WHERE tenant_id = %s
        """, (self.tenant,)).fetchall()

    def actual_minutes(self):
        from api.attendance import board

        as_role(self.conn, "app_ro", self.tenant)
        row, = [r for r in board(self.conn, None, DAY)["rows"] if r.employee_id == 11]
        return row.actual_minutes

    # spec: F73.ac14 — BUG-102: the cap runs from the effective clock-in
    def test_the_sweep_waits_for_the_corrected_clock_in_and_links_the_alert_to_it(self):
        self.assertEqual(self.sweep(local(4, 6, 6, 1)), 0)
        self.assertEqual(self.system_punches(), [])
        self.assertEqual(self.alerts(), [])

        self.assertEqual(self.sweep(local(4, 6, 6, 16)), 1)
        self.assertEqual(self.system_punches(), [("clock_out", local(4, 6, 6, 15))])
        self.assertEqual(self.alerts(), [(self.revised["id"], local(4, 6, 6, 15))])
        self.assertEqual(self.actual_minutes(), 480)

    # spec: F73.ac14 — BUG-102: a repeated sweep is idempotent
    def test_repeating_the_sweep_leaves_punches_and_alerts_unchanged(self):
        self.assertEqual(self.sweep(local(4, 6, 6, 16)), 1)
        for now in (local(4, 6, 6, 16), local(4, 6, 9), local(4, 7, 9)):
            with self.subTest(now=now):
                self.assertEqual(self.sweep(now), 0)
                self.assertEqual(len(self.system_punches()), 1)
                self.assertEqual(len(self.alerts()), 1)

    # spec: F73.ac14 — BUG-102: the meal break is placed from the effective clock-in
    def test_a_meal_jurisdiction_spans_eight_hours_from_the_corrected_clock_in(self):
        self.conn.execute("RESET ROLE")
        self.conn.execute("UPDATE tenants SET jurisdiction = 'NY-STATE+NYC' WHERE id = %s", (self.tenant,))
        self.assertEqual(self.sweep(local(4, 6, 6, 16)), 1)
        self.assertEqual(self.system_punches(), [
            ("break_start", local(4, 6, 2, 15)), ("break_end", local(4, 6, 2, 45)),
            ("clock_out", local(4, 6, 6, 15)),
        ])
        self.assertEqual(self.actual_minutes(), 450)


class SweepCorrectionRaceTests(cs111.CorrectionRaceTests):
    """The sweep and a correction of the same open clock-in serialize on the attendance lock."""

    def setUp(self):
        with psycopg.connect(DSN) as conn:
            self.tenant, (self.actor, self.other_actor), self.shift = seed_tenant(conn)
            self.clock_in = insert_punch(conn, self.tenant, self.shift, "clock_in", local(4, 5, 22))
        self.addCleanup(self.cleanup)

    # Inherited CorrectionRaceTests cases assume a closed stream; only the sweep race runs here.
    test_competing_managers_on_one_stream_serialize_and_the_loser_must_re_review = None
    test_a_repeated_submit_race_records_one_replacement = None
    test_an_employee_punch_serializes_with_the_approval = None
    test_the_employee_lock_does_not_block_another_employee_and_publication_blocks_approval = None

    # spec: F73.ac14 — BUG-102: a sweep that scanned before a correction skips the superseded clock-in
    # spec: F73.ac23
    def test_a_sweep_racing_a_correction_never_closes_a_superseded_clock_in(self):
        from api.auto_logout import evaluate

        body = self.request(self.clock_in, "2027-04-05T22:15:00-04:00",
                            self.preview(self.clock_in, "2027-04-05T22:15:00-04:00"))

        def sweep(conn):
            as_role(conn, "app_rw", self.tenant)
            return evaluate(conn, local(4, 6, 6, 1))["auto_logged_out"]

        release, holder = self.hold(*self.attendance_lock())
        results = {}
        correction = self.in_thread(results, "correction", self.correct_as(self.actor, body))
        self.wait_blocked(1)
        swept = self.in_thread(results, "sweep", sweep)
        self.wait_blocked(2)
        release.set()
        for thread in (correction, swept, holder):
            thread.join(30)

        with psycopg.connect(DSN) as conn:
            closed = conn.execute("""
                SELECT a.clock_in_id, p.punched_at FROM auto_logout_alerts a
                JOIN time_entries p ON (p.tenant_id, p.id) = (a.tenant_id, a.clock_out_id)
                WHERE a.tenant_id = %s
            """, (self.tenant,)).fetchall()
        self.assertEqual(results["sweep"][0], "ok", results)
        if results["correction"][0] == "ok":
            # The correction committed first: the 22:00 clock-in is superseded and 22:15 is not due yet.
            self.assertEqual((results["sweep"][1], closed), (0, []))
        else:
            # The sweep committed first: the correction saw a changed stream and must be reviewed again.
            self.assertEqual(results["correction"][1].code, "attendance_changed")
            self.assertEqual(closed, [(self.clock_in, local(4, 6, 6))])


if __name__ == "__main__":
    unittest.main()
