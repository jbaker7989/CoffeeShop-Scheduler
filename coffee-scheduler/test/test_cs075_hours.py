"""Offline CS-075 business-day and elapsed-time calculations."""

import sys
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.attendance import Punch, ScheduledShift, calculate_variance

ZONE = ZoneInfo("America/New_York")
SHIFT = uuid4()


def local(month, day, hour=0, minute=0, *, fold=0):
    return datetime(2027, month, day, hour, minute, tzinfo=ZONE, fold=fold)


def punches(*events, shift=SHIFT, location=1):
    return [
        Punch(UUID(int=index), 11, shift, kind, at, location)
        for index, (kind, at) in enumerate(events, start=1)
    ]


class HoursTests(unittest.TestCase):
    # spec: F73.ac6
    # spec: F73.ac7
    def test_overnight_is_assigned_to_the_start_day_and_deducts_only_paired_breaks(self):
        shift = ScheduledShift(SHIFT, 11, 1, local(4, 5, 22), local(4, 6, 6))
        rows = calculate_variance([shift], punches(
            ("clock_out", local(4, 6, 5, 45)),
            ("break_end", local(4, 6, 0, 30)),
            ("clock_in", local(4, 5, 22, 10)),
            ("break_start", local(4, 6)),
        ), ZONE)
        row, = rows
        self.assertEqual((row.employee_id, row.day, row.location_id), (11, date(2027, 4, 5), 1))
        self.assertEqual((row.scheduled_minutes, row.actual_minutes, row.variance_minutes), (480, 425, -55))
        self.assertEqual((row.late_minutes, row.early_leave_minutes, row.overtime_minutes), (10, 15, 0))
        self.assertFalse(row.incomplete)

    # spec: F73.ac6
    # spec: F73.ac7
    def test_spring_forward_and_fall_back_use_elapsed_not_wall_time(self):
        for month, day, scheduled in [(3, 14, 23 * 60), (11, 7, 25 * 60)]:
            with self.subTest(month=month):
                start, end = local(month, day), local(month, day + 1)
                shift = ScheduledShift(SHIFT, 11, 1, start, end)
                worked_end = end + timedelta(minutes=15)
                row, = calculate_variance([shift], punches(("clock_in", start), ("clock_out", worked_end)), ZONE)
                self.assertEqual(row.day, start.date())
                self.assertEqual((row.scheduled_minutes, row.actual_minutes, row.overtime_minutes),
                                 (scheduled, scheduled + 15, 15))

    # spec: F73.ac6
    def test_folded_break_is_sorted_by_instant(self):
        events = punches(
            ("clock_in", local(11, 7)),
            ("break_start", local(11, 7, 1, 45, fold=0)),
            ("break_end", local(11, 7, 1, 15, fold=1)),
            ("clock_out", local(11, 7, 2)),
        )
        row, = calculate_variance([], events, ZONE)
        self.assertEqual(row.actual_minutes, 150)
        self.assertFalse(row.incomplete)

    # spec: F73.ac6
    def test_missing_or_reversed_clock_out_is_incomplete(self):
        start = local(4, 5, 10)
        for invalid in (
            [("clock_in", start)],
            [("clock_in", start), ("clock_out", local(4, 5, 9))],
        ):
            with self.subTest(invalid=invalid):
                row, = calculate_variance([], punches(*invalid), ZONE)
                self.assertTrue(row.incomplete)
                self.assertIsNone(row.actual_minutes)
                self.assertIsNone(row.variance_minutes)

    # spec: F73.ac6
    def test_duplicate_break_edges_and_break_outside_work_never_overdeduct(self):
        events = punches(
            ("break_start", local(4, 5, 8)),
            ("clock_in", local(4, 5, 9)),
            ("break_start", local(4, 5, 9, 10)),
            ("break_start", local(4, 5, 9, 15)),
            ("break_end", local(4, 5, 9, 20)),
            ("break_end", local(4, 5, 9, 25)),
            ("break_start", local(4, 5, 9, 30)),
            ("clock_out", local(4, 5, 10)),
            ("break_end", local(4, 5, 11)),
        )
        row, = calculate_variance([], events, ZONE)
        self.assertTrue(row.incomplete)
        self.assertEqual(row.actual_minutes, 50)
        self.assertCountEqual(row.punches, events)

    # spec: F73.ac6
    def test_matching_half_open_edges_allow_zero_length_session(self):
        instant = local(4, 5, 9)
        row, = calculate_variance([], punches(
            ("clock_out", instant), ("break_start", instant), ("break_end", instant), ("clock_in", instant),
        ), ZONE)
        self.assertFalse(row.incomplete)
        self.assertEqual(row.actual_minutes, 0)

    # spec: F73.ac6
    def test_back_to_back_sessions_share_an_edge_without_double_counting(self):
        events = punches(
            ("clock_in", local(4, 5, 9)), ("clock_out", local(4, 5, 10)),
            ("clock_in", local(4, 5, 10)), ("clock_out", local(4, 5, 11)),
            shift=None, location=None,
        )
        recorded = [replace(p, created_at=local(4, 5, 12, i)) for i, p in enumerate(events)]
        row, = calculate_variance([], reversed(recorded), ZONE)
        self.assertEqual(row.actual_minutes, 120)
        self.assertFalse(row.incomplete)

    # spec: F73.ac8
    def test_unscheduled_work_is_flagged_and_null_locations_stay_distinct(self):
        start, end = local(4, 5, 9), local(4, 5, 10)
        shift = ScheduledShift(SHIFT, 11, 1, start, end)
        events = punches(("clock_in", start), ("clock_out", end), shift=None, location=None)
        scheduled, unscheduled = calculate_variance([shift], events, ZONE)
        self.assertEqual(scheduled.scheduled_minutes, 60)
        self.assertIsNone(scheduled.actual_minutes)
        self.assertIsNone(unscheduled.location_id)
        self.assertTrue(unscheduled.unscheduled)
        self.assertEqual((unscheduled.scheduled_minutes, unscheduled.actual_minutes), (0, 60))

    # spec: F73.ac8
    def test_linked_activity_on_another_business_day_is_retained_at_its_store(self):
        shift = ScheduledShift(SHIFT, 11, 9, local(4, 6), local(4, 6, 2))
        rows = calculate_variance([shift], punches(
            ("clock_in", local(4, 5, 23)), ("clock_out", local(4, 6, 2)), location=9,
        ), ZONE)
        self.assertEqual([(r.day.day, r.location_id, r.unscheduled) for r in rows], [(5, 9, True), (6, 9, False)])
        self.assertEqual(rows[0].actual_minutes, 180)


if __name__ == "__main__":
    unittest.main()
