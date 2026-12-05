"""Offline CP-SAT pricing checks with injected quotes and synthetic solver inputs."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import product
from time import monotonic
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model
from test_cs092_build_scaling import _tiny_inputs

from agents.scheduler.constraints import LegalityVerdict, build_model
from agents.scheduler.objective import (
    ObjectiveError,
    ObjectiveWeights,
    build_objective,
    schedule_scoped_premium_parts,
)
from agents.scheduler.runner import decode_shifts
from agents.scheduler.shifts import ShiftSlot
from compliance import premium_quotes
from contracts.forecast import StoreOpenWindow
from contracts.premium import PremiumQuote

CLOPEN = "NYC-FWW-CLOPEN"
CHANGE = "NYC-FWW-CHANGE-PREMIUM"
WEEKEND = date(2026, 3, 7)  # DST starts between the closing and opening shifts.
PAIR = ((1, 0), (1, 1))
PREMIUM_ONLY = ObjectiveWeights(0, 0, 0, 1, 0, 0)


def _coefficients(model):
    objective = model.model.Proto().objective
    return dict(zip(objective.vars, objective.coeffs, strict=True))


def _solve_fixed(model, selected):
    for key, var in model.assign.items():
        model.model.Add(var == (key in selected))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    return solver, solver.Solve(model.model)


def _slot(day, start, end, store=3):
    return ShiftSlot(store, day, Decimal(start), Decimal(end))


def _solver_inputs(days=2):
    inputs = _tiny_inputs()
    windows = {weekday: StoreOpenWindow(7, 23, frozenset(range(7))) for weekday in range(7)}
    return replace(
        inputs,
        stores=(replace(inputs.stores[0], open_windows=windows),),
        target_window=(WEEKEND, WEEKEND + timedelta(days=days - 1)),
    )


def _slots():
    next_day = WEEKEND + timedelta(days=1)
    return (
        _slot(WEEKEND, 18, 22),
        _slot(next_day, 8, 12),  # 9 elapsed hours of rest, 10 wall-clock hours.
        _slot(next_day, 9, 13),  # Exactly 10 elapsed hours of rest.
        _slot(next_day, "7.5", "11.5"),  # Another short-rest pair with no consent.
    )


def _inject(monkeypatch, *quotes):
    monkeypatch.setattr(premium_quotes, "schedule_scoped_premium_quotes", lambda *_args: quotes)


def _mechanism_model(quote):
    model = cp_model.CpModel()
    return SimpleNamespace(
        model=model,
        assign={key: model.NewBoolVar(f"assign_{key}") for key in ((1, 0), (2, 1), (3, 2), (4, 2))},
        slots=(_slot(WEEKEND, 18, 22), _slot(WEEKEND, 18, 22, store=4), _slot(WEEKEND, 18, 22)),
        premiums={},
        premium_rule_ids=frozenset(),
        premium_quotes=(quote,),
    )


# spec: F11.ac72
@pytest.mark.parametrize(("scope", "identity"), [
    ("pair", ((1, 0), (2, 1))),
    ("crew", ((1, 0), (2, 1), (3, 2))),
])
def test_injected_quote_reifies_exactly_its_assignments(scope, identity):
    quote = PremiumQuote("SYNTHETIC", 137, scope, identity)
    # A cross-store quote uses the location of the first assignment, the scope anchor.
    targets = {3: SimpleNamespace(premium_penalty_weight=3), 4: SimpleNamespace(premium_penalty_weight=11)}
    for chosen in product((False, True), repeat=len(identity)):
        model = _mechanism_model(quote)
        parts = schedule_scoped_premium_parts(model, targets)
        assert len(parts) == 1
        model.model.Minimize(sum(parts))
        (indicator, coefficient), = _coefficients(model).items()
        assert indicator not in {var.Index() for var in model.assign.values()}
        assert coefficient == 3 * 137
        # Maximize too when the condition is false, to catch one-way reification.
        if not all(chosen):
            model.model.Maximize(sum(parts))
        selected = {key for key, is_chosen in zip(identity, chosen, strict=True) if is_chosen}
        solver, status = _solve_fixed(model, selected | {(4, 2)})
        assert status == cp_model.OPTIMAL
        assert solver.ObjectiveValue() == (coefficient if all(chosen) else 0)


# spec: F11.ac73
def test_consented_dst_clopen_adds_exactly_the_quote_cost(monkeypatch):
    quote = PremiumQuote(CLOPEN, 10_000, "pair", PAIR, consent_required=True)
    inputs = replace(_solver_inputs(), premium_consents=frozenset({(quote.rule_id, quote.identity)}))
    _inject(monkeypatch, quote)
    penalty = int(inputs.cost_targets[0].premium_penalty_weight)

    for opening in (1, 2, 3):
        model = build_model(inputs, slots=_slots())
        build_objective(model, inputs, weights=PREMIUM_ONLY)
        assert list(_coefficients(model).values()) == [penalty * quote.amount_cents]
        solver, status = _solve_fixed(model, {(1, 0), (1, opening)})
        if opening == 3:
            assert status == cp_model.INFEASIBLE
        else:
            assert status == cp_model.OPTIMAL
            assert solver.ObjectiveValue() == (penalty * quote.amount_cents if opening == 1 else 0)


# spec: F11.ac73
def test_unconsented_clopen_stays_hard_and_adds_no_objective_term(monkeypatch):
    inputs = _solver_inputs()
    _inject(monkeypatch)
    original = build_model(inputs, slots=_slots())
    build_objective(original, inputs, weights=PREMIUM_ONLY)

    _inject(monkeypatch, PremiumQuote(CLOPEN, 10_000, "pair", PAIR, consent_required=True))
    model = build_model(inputs, slots=_slots())
    build_objective(model, inputs, weights=PREMIUM_ONLY)
    assert str(model.model.Proto().objective) == str(original.model.Proto().objective)
    for candidate in (original, model):
        _, status = _solve_fixed(candidate, set(PAIR))
        assert status == cp_model.INFEASIBLE


# spec: F11.ac73
def test_consent_for_another_rule_does_not_permit_the_pair(monkeypatch):
    # The configured minimum rest permits this pair. The quote imposes its consent condition.
    pair = ((1, 0), (1, 2))
    inputs = replace(_solver_inputs(), premium_consents=frozenset({("OTHER-RULE", pair)}))
    _inject(monkeypatch, PremiumQuote(CLOPEN, 10_000, "pair", pair, consent_required=True))
    model = build_model(inputs, slots=_slots())
    build_objective(model, inputs, weights=PREMIUM_ONLY)
    assert not _coefficients(model)
    _, status = _solve_fixed(model, set(pair))
    assert status == cp_model.INFEASIBLE


# spec: F11.ac73
def test_selected_clopen_is_attributed_once_to_the_anchor_shift(monkeypatch):
    quote = PremiumQuote(CLOPEN, 10_000, "pair", PAIR, consent_required=True)
    inputs = replace(_solver_inputs(), premium_consents=frozenset({(quote.rule_id, quote.identity)}))
    _inject(monkeypatch, quote)

    def legality(_employee, _slot):
        return LegalityVerdict(True, premiums=(("PER-ASSIGNMENT", Decimal(5)),))

    model = build_model(inputs, slots=_slots(), legality=legality)
    build_objective(model, inputs)
    _, status = _solve_fixed(model, set(PAIR))
    assert status == cp_model.OPTIMAL
    close, opening = decode_shifts(model, inputs, SimpleNamespace(assignments=PAIR), legality)
    assert (close.premium_cents, opening.premium_cents) == (10_500, 500)
    assert close.premium_rule_ids == (CLOPEN, "PER-ASSIGNMENT")
    assert opening.premium_rule_ids == ("PER-ASSIGNMENT",)


# spec: F11.ac74
def test_change_quote_is_inert_without_a_baseline(monkeypatch):
    inputs = _solver_inputs()
    _inject(monkeypatch)
    original = build_model(inputs, slots=_slots())
    build_objective(original, inputs)
    quote = PremiumQuote(CHANGE, 7500, "change", ((1, 1),))
    _inject(monkeypatch, quote)
    model = build_model(inputs, slots=_slots())
    assert model.premium_quotes == (quote,)
    build_objective(model, inputs)
    assert str(model.model.Proto()) == str(original.model.Proto())


# spec: F11.ac74
def test_change_quote_is_priced_with_a_baseline(monkeypatch):
    inputs = replace(_solver_inputs(), posted_schedule=())
    quote = PremiumQuote(CHANGE, 7500, "change", ((1, 1),))
    _inject(monkeypatch, quote)
    penalty = int(inputs.cost_targets[0].premium_penalty_weight)
    for opening in (1, 2):
        model = build_model(inputs, slots=_slots())
        build_objective(model, inputs, weights=PREMIUM_ONLY)
        assert list(_coefficients(model).values()) == [penalty * quote.amount_cents]
        solver, status = _solve_fixed(model, {(1, opening)})
        assert status == cp_model.OPTIMAL
        assert solver.ObjectiveValue() == (penalty * quote.amount_cents if opening == 1 else 0)


# spec: F11.ac74
def test_per_assignment_and_scoped_rules_must_be_disjoint(monkeypatch):
    inputs = replace(_solver_inputs(), posted_schedule=())
    _inject(monkeypatch, PremiumQuote(CHANGE, 7500, "change", ((1, 1),)))

    def legality(_employee, _slot):
        return LegalityVerdict(True, premiums=((CHANGE, Decimal(5)),))

    model = build_model(inputs, slots=_slots(), legality=legality)
    with pytest.raises(ObjectiveError, match=CHANGE):
        build_objective(model, inputs)


# spec: F11.ac74
@pytest.mark.parametrize("fields", [{}, *({"amount_cents": value} for value in (0, -1, True, 1.5, "5"))])
def test_invalid_amount_fails_closed(fields):
    quote = SimpleNamespace(rule_id="SYNTHETIC", scope="pair", identity=((1, 0), (2, 1)),
                            consent_required=False, **fields)
    with pytest.raises(ObjectiveError, match="amount_cents"):
        schedule_scoped_premium_parts(_mechanism_model(quote), targets={})


# spec: F11.ac72
@pytest.mark.parametrize("identity", [((1, 0), (2, 99)), ((1, 0), [2, 1]), ((True, 0), (2, 1))])
def test_unresolved_identity_fails_closed(identity):
    quote = PremiumQuote("SYNTHETIC", 137, "pair", identity)
    with pytest.raises(ObjectiveError, match="identity"):
        schedule_scoped_premium_parts(_mechanism_model(quote), targets={})


# spec: F11.ac73
def test_seven_consecutive_pairs_have_linear_cost_terms_and_build_within_cs092_budget(monkeypatch):
    inputs = _solver_inputs(days=8)
    slots = tuple(
        _slot(WEEKEND + timedelta(days=offset), start, end)
        for offset in range(8)
        for start, end in ((8, 12), (18, 22))
    )
    quotes = tuple(
        PremiumQuote(CLOPEN, 10_000, "pair", ((employee.employee_id, 2 * day + 1),
                                              (employee.employee_id, 2 * day + 2)), True)
        for employee in inputs.employees
        for day in range(7)
    )
    inputs = replace(inputs, premium_consents=frozenset((quote.rule_id, quote.identity) for quote in quotes))
    _inject(monkeypatch, *quotes)
    started = monotonic()
    model = build_model(inputs, slots=slots)
    build_objective(model, inputs, weights=PREMIUM_ONLY)
    # CS-092 reports 3.4 seconds for its week build (Backlog.md).
    assert monotonic() - started < 3.4
    assert len(_coefficients(model)) == 7 * len(inputs.employees)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
