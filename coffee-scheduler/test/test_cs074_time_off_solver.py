"""Capped offline solver checks for approved time-off (CS-074, F72.ac11)."""

import sys
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "test"))

from ortools.sat.python import cp_model  # noqa: E402
from test_cs092_build_scaling import DAY, _allow, _inputs, _solve  # noqa: E402

from agents.scheduler import constraints  # noqa: E402
from agents.scheduler.constraints import build_model, diagnose_infeasibility  # noqa: E402
from agents.scheduler.inputs import TimeOffPeriod  # noqa: E402
from agents.scheduler.objective import build_objective  # noqa: E402
from agents.scheduler.shifts import ShiftSlot  # noqa: E402
from contracts.forecast import StoreOpenWindow  # noqa: E402


def _capped(monkeypatch=None):
    make = constraints._solver

    def capped():
        solver = make()
        solver.parameters.max_time_in_seconds = 2
        return solver

    return capped


class TimeOffSolverTests(unittest.TestCase):
    # spec: F72.ac11 — an approved time-off day is a hard exclusion named by the solver.
    def test_approved_time_off_excludes_the_employee_and_names_the_group(self):
        inputs = _inputs(1, 2)
        off = (TimeOffPeriod(DAY, DAY),)
        employees = (replace(inputs.employees[0], time_off=off), inputs.employees[1])
        store = replace(inputs.stores[0], open_windows={0: StoreOpenWindow(8, 12, frozenset({0}))})
        inputs = replace(inputs, employees=employees, stores=(store,))
        slots = (ShiftSlot(3, DAY, Decimal(8), Decimal(12)),)
        model = build_model(inputs, slots=slots, legality=_allow)
        # Employee 2 can still cover the day, so the model is satisfiable overall.
        self.assertEqual(_solve(model, limit=2)[1], cp_model.OPTIMAL)
        # Forcing the on-leave employee onto the slot is infeasible, attributed to time_off.
        model.model.Add(model.assign[(1, 0)] == 1)
        self.assertEqual(_solve(model, limit=2)[1], cp_model.INFEASIBLE)
        original = constraints._solver
        constraints._solver = _capped()
        try:
            self.assertIn("time_off", diagnose_infeasibility(model))
        finally:
            constraints._solver = original

    # spec: F72.ac11 — a request only touching other days leaves the employee schedulable.
    def test_time_off_outside_the_window_does_not_constrain(self):
        inputs = _inputs(1, 2)
        far = DAY + timedelta(days=30)
        employees = (replace(inputs.employees[0], time_off=(TimeOffPeriod(far, far),)), inputs.employees[1])
        store = replace(inputs.stores[0], open_windows={0: StoreOpenWindow(8, 12, frozenset({0}))})
        inputs = replace(inputs, employees=employees, stores=(store,))
        slots = (ShiftSlot(3, DAY, Decimal(8), Decimal(12)),)
        model = build_model(inputs, slots=slots, legality=_allow)
        model.model.Add(model.assign[(1, 0)] == 1)
        self.assertEqual(_solve(model, limit=2)[1], cp_model.OPTIMAL)

    # spec: F72.ac11 — no time-off at all reproduces the known CS-092 objective (no regression).
    def test_no_time_off_preserves_the_known_objective(self):
        inputs = _inputs(3, 4)
        model = build_model(inputs, legality=_allow)
        build_objective(model, inputs)
        solver, status = _solve(model, limit=20)
        self.assertIn(status, (cp_model.OPTIMAL, cp_model.FEASIBLE))
        self.assertEqual(int(solver.ObjectiveValue()), 38300)


if __name__ == "__main__":
    unittest.main()
