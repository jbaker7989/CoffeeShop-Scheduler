"""Offline checks for CS-082 credential validity in CP-SAT."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date, timedelta

from ortools.sat.python import cp_model
from test_cs092_build_scaling import DAY, _allow, _inputs, _solve

from agents.scheduler.constraints import build_model, diagnose_infeasibility, has_valid_credential
from agents.scheduler.inputs import CredentialPeriod
from agents.scheduler.objective import build_objective


class CredentialSolverTests(unittest.TestCase):
    # spec: F77.ac4
    # spec: F77.ac1
    def test_missing_expired_and_future_credentials_all_fail_coverage(self):
        inputs = _inputs(1, 2)
        for credentials in (
            (),
            (CredentialPeriod("food_protection", DAY - timedelta(days=30), DAY),),
            (CredentialPeriod("food_protection", DAY + timedelta(days=1), None),),
        ):
            with self.subTest(credentials=credentials):
                people = tuple(replace(employee, credentials=credentials) for employee in inputs.employees)
                model = build_model(replace(inputs, employees=people), legality=_allow)
                self.assertEqual(diagnose_infeasibility(model), ("coverage_fpc",))

    # spec: F77.ac5
    def test_half_open_at_a_future_date(self):
        start = date(2037, 6, 25)
        end = start + timedelta(days=1)
        employee = replace(_inputs().employees[0], credentials=(CredentialPeriod("food_protection", start, end),))
        self.assertFalse(has_valid_credential(employee, "food_protection", start - timedelta(days=1)))
        self.assertTrue(has_valid_credential(employee, "food_protection", start))
        self.assertFalse(has_valid_credential(employee, "food_protection", end))
        self.assertFalse(has_valid_credential(employee, "minor_work_permit", start))

    # spec: F77.ac7
    # spec: F77.ac3
    def test_permit_required_until_eighteenth_birthday(self):
        inputs = _inputs(3, 2)
        expires = DAY + timedelta(days=1)
        adult_day = expires + timedelta(days=1)
        minor = replace(
            inputs.employees[0], dob=adult_day.replace(year=adult_day.year - 18),
            credentials=(CredentialPeriod("minor_work_permit", DAY, expires),),
        )
        for employee, blocked_days in ((minor, {expires}), (replace(minor, credentials=()), {DAY, expires})):
            with self.subTest(blocked_days=blocked_days):
                model = build_model(replace(inputs, employees=(employee, inputs.employees[1])), legality=_allow)
                rejected = {
                    model.slots[slot].day for (employee_id, slot), verdict in model.excluded.items()
                    if employee_id == minor.employee_id and verdict.binding[0][0] == "minor_work_permit"
                }
                self.assertEqual(rejected, blocked_days)
                expired = next(var for (employee_id, slot), var in model.assign.items()
                               if employee_id == minor.employee_id and model.slots[slot].day == expires)
                model.model.Add(expired == 1)
                self.assertEqual(diagnose_infeasibility(model), ("legality",))

    # spec: F77.ac6
    def test_backfill_shape_preserves_known_objective(self):
        inputs = _inputs(3, 4)
        self.assertTrue(all(employee.credentials == (CredentialPeriod("food_protection", date.min, None),)
                            for employee in inputs.employees))
        model = build_model(inputs, legality=_allow)
        build_objective(model, inputs)
        solver, status = _solve(model, limit=20)
        self.assertIn(status, (cp_model.OPTIMAL, cp_model.FEASIBLE))
        self.assertEqual(int(solver.ObjectiveValue()), 38300)


if __name__ == "__main__":
    unittest.main()
