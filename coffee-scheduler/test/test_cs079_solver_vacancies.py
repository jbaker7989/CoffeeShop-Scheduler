"""Typed vacancy output from an actual CP-SAT solve."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from test_cs016c_objective import _inputs

from agents.scheduler.constraints import LegalityVerdict
from agents.scheduler.inputs import StationInput, ThroughputInput
from agents.scheduler.runner import run_prepared_schedule


# spec: F75.ac8 — distinct places have deterministic and distinct origins across replay.
def test_solver_deficits_have_typed_role_and_distinct_stable_origins():
    inputs = _inputs(demand=Decimal(2))
    forecast = inputs.demand.records[0]
    inputs = replace(
        inputs, employees=(), stations=(StationInput("espresso", 3, "Coffee", "Barista"),),
        demand=replace(inputs.demand, records=(
            forecast, replace(forecast, forecast_hour=forecast.forecast_hour + timedelta(hours=1)),
        )),
    )
    options = {"model_version": "test", "policy": None, "legality": lambda *_: LegalityVerdict(True)}
    result = run_prepared_schedule(inputs, **options)
    vacancies = result.to_dict()["vacancies"]
    assert [(item["role"], item["start_hour"], item["end_hour"]) for item in vacancies] == [
        ("Barista", "8", "10"), ("Barista", "8", "10"),
    ]
    assert vacancies[0]["origin"] != vacancies[1]["origin"]
    assert run_prepared_schedule(inputs, **options).to_dict()["vacancies"] == vacancies


# spec: F75.ac8 — no claimable slot is inferred from a shorter-than-allowed shortfall.
def test_partial_shortfall_is_not_promoted_to_an_overlong_slot():
    inputs = replace(_inputs(), employees=())
    result = run_prepared_schedule(inputs, model_version="test", policy=None, legality=lambda *_: LegalityVerdict(True))
    assert result.to_dict()["vacancies"] == []


# spec: F75.ac8 — whole positions follow tenant roles and mixed fractions never invent vacancies.
@pytest.mark.parametrize(
    "p70, capacity, expected",
    [
        ("1", 2, [("Barista", "espresso"), ("Register", "checkout")]),
        ("0.25", 2, []),
        ("1", 1, []),
    ],
)
def test_solver_posts_only_unambiguous_whole_positions_in_mixed_demand(p70, capacity, expected):
    inputs = _inputs(demand=Decimal(p70))
    forecast = inputs.demand.records[0]
    next_hour = forecast.forecast_hour + timedelta(hours=1)
    inputs = replace(
        inputs,
        employees=(),
        stores=(replace(inputs.stores[0], max_staff_on_floor=capacity),),
        stations=(StationInput("espresso", 3, "Coffee", "Barista"), StationInput("checkout", 3, "Till", "Register")),
        throughput=(*inputs.throughput, ThroughputInput("Walk-in", "Register", Decimal(3600), Decimal(1))),
        demand=replace(inputs.demand, records=(
            forecast, replace(forecast, forecast_hour=next_hour),
            replace(forecast, product_category="Walk-in"),
            replace(forecast, product_category="Walk-in", forecast_hour=next_hour),
        )),
    )
    result = run_prepared_schedule(inputs, model_version="test", policy=None, legality=lambda *_: LegalityVerdict(True))
    assert [(vacancy.role, vacancy.station_id) for vacancy in result.vacancies] == expected


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
