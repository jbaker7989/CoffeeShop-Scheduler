"""Capped offline solver checks for effective-dated availability."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from ortools.sat.python import cp_model
from test_cs092_build_scaling import DAY, _allow, _inputs, _solve

from agents.scheduler import constraints
from agents.scheduler.constraints import build_model, diagnose_infeasibility
from agents.scheduler.inputs import AvailabilityWindow
from agents.scheduler.objective import build_objective
from agents.scheduler.shifts import ShiftSlot
from contracts.forecast import StoreOpenWindow


def window(start, end, *, day=0, available=True, effective_from=DAY, effective_to=None):
    return AvailabilityWindow(day, start, end, available, effective_from, effective_to)


def without_coverage_minima(inputs):
    return replace(inputs, coverage_rules=tuple(replace(rule, value="0") for rule in inputs.coverage_rules))


@pytest.mark.parametrize(("windows", "status"), [
    ((window(480, 720),), cp_model.OPTIMAL),
    ((window(480, 600), window(600, 720)), cp_model.OPTIMAL),
    ((window(480, 600), window(601, 720)), cp_model.INFEASIBLE),
    ((window(481, 720),), cp_model.INFEASIBLE),
    ((window(480, 719),), cp_model.INFEASIBLE),
    ((window(0, 1440, day=6),), cp_model.INFEASIBLE),
    ((window(480, 720, available=False),), cp_model.INFEASIBLE),
])
def test_explicit_weekly_availability_contains_the_whole_shift(windows, status, monkeypatch):
    # spec: F72.ac3 — an excluded assignment names availability in the infeasibility core.
    inputs = _inputs(1, 2)
    employees = (replace(inputs.employees[0], availability=windows), inputs.employees[1])
    # Keep coverage satisfiable by the other employee even if the first is fully unavailable.
    slots = (ShiftSlot(3, DAY, Decimal(8), Decimal(12)),)
    store = replace(inputs.stores[0], open_windows={0: StoreOpenWindow(8, 12, frozenset({0}))})
    inputs = replace(inputs, employees=employees, stores=(store,))
    model = build_model(inputs, slots=slots, legality=_allow)
    assert _solve(model, limit=2)[1] == cp_model.OPTIMAL
    model.model.Add(model.assign[(1, 0)] == 1)
    assert _solve(model, limit=2)[1] == status
    if status == cp_model.INFEASIBLE:
        make_solver = constraints._solver

        def capped_solver():
            solver = make_solver()
            solver.parameters.max_time_in_seconds = 2
            return solver

        monkeypatch.setattr(constraints, "_solver", capped_solver)
        assert diagnose_infeasibility(model) == ("availability",)


def test_closed_store_day_availability_cannot_create_slots():
    # spec: F72.ac3 — availability is intersected with the candidate grid.
    inputs = without_coverage_minima(_inputs(7, 1))
    employee = replace(inputs.employees[0], availability=(window(0, 1440, day=6),))
    model = build_model(replace(inputs, employees=(employee,)), legality=_allow)
    assert model.slots
    assert {slot.day.weekday() for slot in model.slots} == set(range(5))
    solver, status = _solve(model, limit=2)
    assert status == cp_model.OPTIMAL
    assert all(solver.Value(variable) == 0 for variable in model.assign.values())


def test_no_applicable_rows_preserve_the_persona_model_and_known_objective():
    # spec: F72.ac4 / F72.ac5 — future or expired rows do not affect the active dates.
    inputs = _inputs(3, 4)
    original = build_model(inputs, legality=_allow)
    windows = (window(0, 1440, effective_from=DAY + timedelta(days=30)),
               window(0, 1440, effective_from=DAY - timedelta(days=30), effective_to=DAY))
    employees = (replace(inputs.employees[0], availability=windows), *inputs.employees[1:])
    dated = build_model(replace(inputs, employees=employees), legality=_allow)
    assert "availability" not in original.assumptions
    assert str(dated.model.Proto()) == str(original.model.Proto())
    build_objective(original, inputs)
    solver, status = _solve(original, limit=20)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    assert solver.ObjectiveValue() == 38300


def test_superseding_pattern_applies_on_its_first_date():
    # spec: F72.ac5 — the end date of the earlier pattern is exclusive.
    inputs = without_coverage_minima(_inputs(2, 1))
    tomorrow = DAY + timedelta(days=1)
    employee = replace(inputs.employees[0], availability=(
        window(480, 720, effective_to=tomorrow),
        window(540, 720, day=1, effective_from=tomorrow),
    ))
    slots = (ShiftSlot(3, DAY, Decimal(8), Decimal(12)), ShiftSlot(3, tomorrow, Decimal(8), Decimal(12)))
    model = build_model(replace(inputs, employees=(employee,)), slots=slots, legality=_allow)
    model.model.Maximize(sum(model.assign.values()))
    solver, status = _solve(model, limit=2)
    assert status == cp_model.OPTIMAL
    assert [solver.Value(model.assign[(1, index)]) for index in range(2)] == [1, 0]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
