"""Exercise the real compliance judge with complete, synthetic proposals offline."""

import sys
import unittest
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.schedule_publish import assignment_diff, check_assignments
from compliance import engine


def snapshot():
    rule = engine.Rule(
        "minor-day-cap",
        engine.FEDERAL,
        "HARD",
        None,
        17,
        None,
        None,
        None,
        None,
        "hours_per_day",
        "<=",
        Decimal(4),
        None,
        "HOURS",
        None,
        False,
        False,
        1,
        date(2020, 1, 1),
        None,
        "VERIFIED",
    )
    return engine.Snapshot(
        "tenant",
        "America/New_York",
        (),
        {},
        engine.Employee(11, date(2012, 1, 1), Decimal(20), False, False, False),
        (rule,),
        (),
        {},
        {},
        None,
    )


class PublishGateTests(unittest.TestCase):
    def check(self, end_hour, *, other_shifts=None):
        week = date(2027, 1, 4)
        assignment = {
            "shift_id": str(uuid4()),
            "employee_id": 11,
            "role": "Barista",
            "location_id": 17,
            "start_at": datetime(2027, 1, 4, 14, tzinfo=UTC),
            "end_at": datetime(2027, 1, 4, end_hour, tzinfo=UTC),
            "food_protection_cert": False,
        }
        with patch.object(engine, "load_scoped_snapshot", return_value=snapshot()):
            return check_assignments(None, "tenant", uuid4(), week, 17, week, [assignment], other_shifts)

    # spec: F74.ac3
    def test_hard_minor_rule_is_cited(self):
        issues = self.check(19)
        self.assertEqual([("legality", "minor-day-cap")], [(issue["group"], issue["rule_id"]) for issue in issues])

    # spec: F74.ac3
    def test_clean_assignments_clear_gate(self):
        self.assertEqual([], self.check(18))

    # spec: F74.ac3
    def test_shift_in_another_store_counts_toward_the_same_day_cap(self):
        later = engine.ShiftSpan(datetime(2027, 1, 4, 20, tzinfo=UTC), datetime(2027, 1, 4, 21, tzinfo=UTC))
        self.assertEqual("minor-day-cap", self.check(18, other_shifts={11: [later]})[0]["rule_id"])

    # spec: F74.ac5
    def test_diff_ignores_regenerated_ids_and_keeps_changed_assignment_details(self):
        old = {"shift_id": "old", "employee_id": 11, "station_id": "bar"}
        edited = {"shift_id": "same", "employee_id": 12, "station_id": "bar"}
        replacement = {**old, "shift_id": "new"}
        change = {**edited, "station_id": "register"}
        self.assertEqual(
            {"removed": [], "added": [], "changed": [{"before": edited, "after": change}]},
            assignment_diff([old, edited], [replacement, change]),
        )


if __name__ == "__main__":
    unittest.main()
