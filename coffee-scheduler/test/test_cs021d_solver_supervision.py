"""Exact planned supervision coverage in the scheduler model."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from ortools.sat.python import cp_model
from test_cs016b_constraints import DAY, _inputs, _solve

from agents.scheduler.constraints import build_model, diagnose_infeasibility
from agents.scheduler.shifts import ShiftSlot
from compliance import site_supervision
from compliance.supervision import Interval, SupervisorPresence

ZONE = ZoneInfo("America/New_York")
START = datetime(DAY.year, DAY.month, DAY.day, 8, tzinfo=ZONE)
END = START + timedelta(hours=2)
SLOT = ShiftSlot(3, DAY, Decimal(8), Decimal(10))


# spec: F19.ac9 — only designated people covering the exact segment satisfy the verified rule.
def test_model_selects_designated_supervisor_and_counts_distinct_people():
    inputs = _inputs()
    piece = Interval(START, END)
    requirement = site_supervision.Requirement(3, DAY, 1, (piece,), (SupervisorPresence(2, piece),))
    inputs = replace(inputs, supervision_requirements=(requirement,), supervision_timezone=ZONE)
    model = build_model(inputs, slots=(SLOT,))
    model.model.Add(model.assign[(2, 0)] == 0)
    assert _solve(model) == cp_model.INFEASIBLE
    assert site_supervision.RULE_ID in diagnose_infeasibility(model)
    model = build_model(inputs, slots=(SLOT,))
    assert _solve(model) == cp_model.OPTIMAL

    duplicated = replace(requirement, minimum=2, duty=requirement.duty * 2)
    assert _solve(build_model(replace(inputs, supervision_requirements=(duplicated,)), slots=(SLOT,))) == cp_model.INFEASIBLE


# spec: F19.ac9 — a one-second uncovered boundary remains binding through CP-SAT.
@pytest.mark.parametrize("gap_seconds, expected", [(0, cp_model.OPTIMAL), (1, cp_model.INFEASIBLE)])
def test_model_respects_exact_duty_handoff(gap_seconds, expected):
    middle = START + timedelta(hours=1)
    requirement = site_supervision.Requirement(3, DAY, 1, (Interval(START, END),), (
        SupervisorPresence(1, Interval(START, middle)),
        SupervisorPresence(2, Interval(middle + timedelta(seconds=gap_seconds), END)),
    ))
    inputs = replace(_inputs(), supervision_requirements=(requirement,), supervision_timezone=ZONE)
    assert _solve(build_model(inputs, slots=(SLOT,))) == expected


# spec: F19.ac9 — a reviewed closure supersedes the canonical hourly certificate proxy that day.
def test_reviewed_closure_supersedes_only_the_legacy_food_protection_row():
    inputs = _inputs()
    inputs = replace(
        inputs,
        employees=tuple(replace(employee, credentials=()) for employee in inputs.employees),
        coverage_rules=tuple(replace(rule, rule_id="COV-FPC") if rule.rule_id == "fpc" else rule
                             for rule in inputs.coverage_rules),
    )
    assert _solve(build_model(inputs, slots=(SLOT,))) == cp_model.INFEASIBLE
    requirement = site_supervision.Requirement(3, DAY, 1, (), ())
    planned = replace(inputs, supervision_requirements=(requirement,), supervision_timezone=ZONE)
    assert _solve(build_model(planned, slots=(SLOT,))) == cp_model.OPTIMAL

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
