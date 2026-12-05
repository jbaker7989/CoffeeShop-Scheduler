"""Integer-only soft objective terms for the CP-SAT scheduler."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from ortools.sat.python import cp_model

from agents.scheduler.constraints import SchedulingModel, premium_assignment_keys
from agents.scheduler.coverage_policy import (
    ObjectiveError as ObjectiveError,
)
from agents.scheduler.coverage_policy import (
    objective_decimal as _decimal,
)
from agents.scheduler.coverage_policy import (
    required_labour_hours as required_labour_hours,
)
from agents.scheduler.coverage_policy import (
    utilisation_target,
)
from agents.scheduler.inputs import CostTargetInput, SolverInputs
from compliance.engine import ROLE_VOCABULARY
from contracts.forecast import CANONICAL_TZ

_CENTS = Decimal("100")
_HALF_HOURS_PER_WEEK = 80  # the statutory 40-hour week, in half-hour units
_OVERTIME_MULTIPLIER = Decimal("1.5")  # statutory overtime premium on the hourly rate
_REVENUE_PRIORS_SQL = """
SELECT location_id, product_category,
       AVG(revenue / NULLIF(items, 0))::numeric AS revenue_per_item
FROM forecast_features
WHERE feature_version = %s AND items > 0
GROUP BY location_id, product_category
"""


@dataclass(frozen=True, slots=True)
class ObjectiveWeights:
    """Default relative weights; guarantee 2 weakly favours filling priced half-hours."""

    labour_cost: int = 1
    understaffing: int = 100
    overtime: int = 10
    premium: int = 1
    labour_pct_breach: int = 10
    guaranteed_hours_shortfall: int = 2


@dataclass(frozen=True, slots=True)
class ObjectiveTerms:
    """Inspectable unweighted term expressions, their slacks, and any honest omissions."""

    labour_cost: Any
    understaffing: Any
    overtime: Any
    premium: Any
    labour_pct_breach: Any
    guaranteed_hours_shortfall: Any
    weights: ObjectiveWeights
    understaffing_slack: dict[tuple[int, object, int], cp_model.IntVar]
    overtime_slack: dict[int, cp_model.IntVar]
    overtime_budget_slack: dict[int, cp_model.IntVar]
    labour_pct_breach_slack: dict[int, cp_model.IntVar]
    guaranteed_hours_slack: dict[tuple[int, tuple[int, int]], cp_model.IntVar]
    omitted: tuple[str, ...]
    vacancy_demand: dict[tuple[int, date, int], tuple[tuple[str, int], ...]]


def _integer(value: object, *, description: str, minimum: int = 0) -> int:
    decimal = _decimal(value, description=description)
    if decimal != decimal.to_integral_value() or decimal < minimum:
        raise ObjectiveError(f"{description}: invalid integer value {value!r}")
    return int(decimal)


def _cents(value: Decimal, *, description: str) -> int:
    value = _decimal(value, description=description)
    if not value.is_finite() or value < 0:
        raise ObjectiveError(f"{description}: invalid money value {value!r}")
    return int((value * _CENTS).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def schedule_scoped_premium_parts(
    model: SchedulingModel, targets: Mapping[int, CostTargetInput], *, inputs: SolverInputs | None = None,
) -> list[Any]:
    """Price schedule/crew-scoped ``PremiumQuote`` obligations into objective terms.

    The producer puts the scope's anchor assignment first (the closing shift for clopens).
    Its store sets the penalty weight even when later assignments are at other stores.
    """
    # Validate the whole batch before adding any indicators or constraints.
    priced: list[tuple[str, list[cp_model.IntVar], int | None]] = []
    for quote in model.premium_quotes:
        description = f"schedule-scoped premium {quote.rule_id!r}"
        amount = getattr(quote, "amount_cents", None)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ObjectiveError(f"{description}: amount_cents must be a positive integer")
        if quote.scope not in ("pair", "crew", "change"):
            raise ObjectiveError(f"{description}: unsupported scope {quote.scope!r}")
        keys = premium_assignment_keys(quote)
        if any(key not in model.assign or key[1] >= len(model.slots) for key in keys):
            raise ObjectiveError(f"{description}: unknown assignment identity {keys!r}")
        if quote.scope == "change" and (inputs is None or inputs.posted_schedule is None):
            continue
        variables = [model.assign[key] for key in keys]
        if quote.scope == "pair":
            if not isinstance(quote.consent_required, bool):
                raise ObjectiveError(f"{description}: consent_required must be a boolean")
            if quote.consent_required and (inputs is None or (quote.rule_id, keys) not in inputs.premium_consents):
                priced.append((quote.rule_id, variables, None))
                continue
        if quote.rule_id in model.premium_rule_ids:
            raise ObjectiveError(f"{description}: rule is already priced per assignment")
        location_id = model.slots[keys[0][1]].location_id
        if location_id not in targets:
            raise ObjectiveError(f"{description}: missing cost_targets for scope store {location_id}")
        penalty = _integer(targets[location_id].premium_penalty_weight, description=f"cost_targets store {location_id}")
        coefficient = penalty * amount
        if coefficient > cp_model.INT_MAX:
            raise ObjectiveError(f"{description}: weighted amount_cents exceeds CP-SAT integer range")
        priced.append((quote.rule_id, variables, coefficient))

    parts: list[Any] = []
    for index, (rule_id, variables, coefficient) in enumerate(priced):
        indicator = model.model.NewBoolVar(f"premium_{index}_{rule_id}")
        model.model.AddMinEquality(indicator, variables)
        if coefficient is None:
            model.model.Add(indicator == 0)
        else:
            parts.append(coefficient * indicator)
    return parts


def revenue_priors(conn, history_feature_version: str) -> dict[tuple[int, str], Decimal]:
    """Load observed training revenue-per-item priors; no rows means no usable prior."""
    rows = conn.execute(_REVENUE_PRIORS_SQL, (history_feature_version,)).fetchall()
    return {(int(row[0]), str(row[1])): _decimal(row[2], description="forecast_features revenue prior") for row in rows}


def _cost_targets(inputs: SolverInputs) -> dict[int, CostTargetInput]:
    result = {target.location_id: target for target in inputs.cost_targets}
    for store in inputs.stores:
        if store.location_id not in result:
            raise ObjectiveError(f"cost_targets store {store.location_id}: missing")
        target = result[store.location_id]
        pct = _decimal(target.target_labor_pct_of_sales, description=f"cost_targets store {store.location_id}")
        budget = _decimal(target.weekly_overtime_budget_usd, description=f"cost_targets store {store.location_id}")
        if not Decimal() <= pct <= Decimal(1) or budget < 0:
            raise ObjectiveError(f"cost_targets store {store.location_id}: invalid target or overtime budget")
        _integer(target.understaffing_penalty_weight, description=f"cost_targets store {store.location_id}")
        _integer(target.premium_penalty_weight, description=f"cost_targets store {store.location_id}")
    return result


def _records_here(inputs: SolverInputs, store_id: int, day, hour: int) -> tuple[Any, ...]:
    zone = ZoneInfo(CANONICAL_TZ)
    return tuple(
        record for record in inputs.demand.records
        if record.location_id == store_id
        and record.forecast_hour.astimezone(zone).date() == day
        and record.forecast_hour.astimezone(zone).hour == hour
    )


def build_objective(
    model: SchedulingModel,
    inputs: SolverInputs,
    *,
    weights: ObjectiveWeights = ObjectiveWeights(),
    revenue_priors: Mapping[tuple[int, str], Decimal] | None = None,
) -> ObjectiveTerms:
    """Add weighted soft costs to a feasible hard model and return the separable components."""
    for name, value in (
        ("labour_cost", weights.labour_cost),
        ("understaffing", weights.understaffing),
        ("overtime", weights.overtime),
        ("premium", weights.premium),
        ("labour_pct_breach", weights.labour_pct_breach),
        ("guaranteed_hours_shortfall", weights.guaranteed_hours_shortfall),
    ):
        if not isinstance(value, int) or value < 0:
            raise ObjectiveError(f"objective weight {name!r}: expected non-negative integer")
    targets = _cost_targets(inputs)
    utilisation = utilisation_target(inputs.coverage_rules)
    employees = tuple(sorted(inputs.employees, key=lambda employee: employee.employee_id))
    slots = model.slots
    index = model.index
    labour_parts: list[Any] = []
    labour_by_store: dict[int, list[Any]] = {store.location_id: [] for store in inputs.stores}
    for employee in employees:
        rate = _decimal(employee.hourly_rate, description=f"employee {employee.employee_id} hourly_rate")
        if rate < 0:
            raise ObjectiveError(f"employee {employee.employee_id}: negative hourly_rate")
        for slot_index, slot in enumerate(slots):
            cents = _cents(slot.hours * rate, description=f"employee {employee.employee_id} labour cost")
            part = cents * model.assign[(employee.employee_id, slot_index)]
            labour_parts.append(part)
            labour_by_store[slot.location_id].append(part)

    understaffing_slack: dict[tuple[int, object, int], cp_model.IntVar] = {}
    understaffing_parts: list[Any] = []
    vacancy_demand = {}
    prep_roles = {standard.product_category: standard.prep_role for standard in inputs.throughput}
    for store in sorted(inputs.stores, key=lambda item: item.location_id):
        penalty = _integer(targets[store.location_id].understaffing_penalty_weight,
                           description=f"cost_targets store {store.location_id}")
        store_days = sorted({day for location_id, day, _hour in index.by_store_day_hour if location_id == store.location_id})
        for day in store_days:
            window = store.open_windows.get(day.weekday())
            if window is None:
                continue
            for hour in range(window.open_hour, window.close_hour):
                slot_indices = index.by_store_day_hour.get((store.location_id, day, hour), ())
                vars_here = [
                    model.assign[(employee.employee_id, slot_index)]
                    for employee in employees
                    for slot_index in slot_indices
                ]
                closing = store.partial_close_hours.get(day.weekday(), Decimal(window.close_hour))
                available_hours = min(Decimal(1), closing - hour)
                records = _records_here(inputs, store.location_id, day, hour)
                required_hours = required_labour_hours(records, inputs.throughput, utilisation_target=utilisation)
                needed = int((required_hours / available_hours).to_integral_value(rounding=ROUND_CEILING))
                positive = [record for record in records if record.p70 > 0]
                roles = {prep_roles.get(record.product_category) for record in positive}
                if roles and roles <= ROLE_VOCABULARY:
                    capacity = min(store.stations, store.max_staff_on_floor)
                    if len(roles) == 1:
                        role, = roles
                        vacancy_demand[store.location_id, day, hour] = ((role, min(needed, capacity)),)
                    else:
                        # Combining or rounding fractions from distinct roles would invent a role-specific position.
                        vacancy_demand[store.location_id, day, hour] = tuple(
                            (role, int((required_labour_hours(
                                (record for record in positive if prep_roles[record.product_category] == role),
                                inputs.throughput, utilisation_target=utilisation,
                            ) / available_hours).to_integral_value(rounding=ROUND_FLOOR)))
                            for role in sorted(roles)
                        )
                slack = model.model.NewIntVar(0, max(needed, len(vars_here)), f"understaff_s{store.location_id}_{day}_{hour}")
                model.model.Add(slack >= needed - sum(vars_here))
                understaffing_slack[(store.location_id, day, hour)] = slack
                understaffing_parts.append(penalty * slack)

    overtime_slack: dict[int, cp_model.IntVar] = {}
    overtime_budget_slack: dict[int, cp_model.IntVar] = {}
    overtime_parts: list[Any] = []
    overtime_cost: dict[int, list[Any]] = {store.location_id: [] for store in inputs.stores}
    overtime_ceiling: dict[int, int] = {store.location_id: 0 for store in inputs.stores}
    half_hours_available = sum(int(slot.hours * 2) for slot in slots)
    for employee in employees:
        weekly_slacks: list[cp_model.IntVar] = []
        for iso_week, slot_indices in sorted(index.by_week.items()):
            units_week = sum(
                int(slots[slot_index].hours * 2) * model.assign[(employee.employee_id, slot_index)]
                for slot_index in slot_indices
            )
            available = sum(int(slots[slot_index].hours * 2) for slot_index in slot_indices)
            weekly_slack = model.model.NewIntVar(0, available, f"overtime_e{employee.employee_id}_w{iso_week[0]}_{iso_week[1]}")
            model.model.Add(weekly_slack >= units_week - _HALF_HOURS_PER_WEEK)
            weekly_slacks.append(weekly_slack)
        slack = model.model.NewIntVar(0, half_hours_available, f"overtime_e{employee.employee_id}")
        model.model.Add(slack == sum(weekly_slacks))
        overtime_slack[employee.employee_id] = slack
        target = targets.get(employee.home_location_id)
        if target is None:
            raise ObjectiveError(f"cost_targets store {employee.home_location_id}: missing for employee {employee.employee_id}")
        rate = _decimal(employee.hourly_rate, description=f"employee {employee.employee_id} hourly_rate")
        # An overtime half-hour costs half the hourly rate at the statutory premium. Pricing it at
        # the weekly BUDGET instead would multiply dollars by hours and make one half-hour cost a
        # whole week's allowance; the budget is a threshold, handled as a breach below.
        per_half_hour = _cents(rate * _OVERTIME_MULTIPLIER / Decimal(2),
                               description=f"employee {employee.employee_id} overtime rate")
        cost = per_half_hour * slack
        overtime_parts.append(cost)
        overtime_cost[employee.home_location_id].append(cost)
        overtime_ceiling[employee.home_location_id] += per_half_hour * half_hours_available

    guaranteed_hours_slack: dict[tuple[int, tuple[int, int]], cp_model.IntVar] = {}
    guaranteed_hours_parts: list[Any] = []
    for employee in employees:
        if employee.min_hours_week == 0:
            continue
        rate = _decimal(employee.hourly_rate, description=f"employee {employee.employee_id} hourly_rate")
        per_half_hour = _cents(rate / Decimal(2), description=f"employee {employee.employee_id} guaranteed hours rate")
        required = employee.min_hours_week * 2
        for iso_week in model.full_weeks:
            units_week = sum(
                int(slots[slot_index].hours * 2) * model.assign[(employee.employee_id, slot_index)]
                for slot_index in index.by_week.get(iso_week, ())
            )
            shortfall = model.model.NewIntVar(0, required, f"guaranteed_e{employee.employee_id}_w{iso_week[0]}_{iso_week[1]}")
            model.model.Add(shortfall >= required - units_week)
            guaranteed_hours_slack[(employee.employee_id, iso_week)] = shortfall
            guaranteed_hours_parts.append(per_half_hour * shortfall)

    for store_id, parts in sorted(overtime_cost.items()):
        if not parts:
            continue
        budget = _cents(targets[store_id].weekly_overtime_budget_usd,
                        description=f"cost_targets store {store_id}")
        breach = model.model.NewIntVar(0, max(overtime_ceiling[store_id], budget), f"overtime_budget_s{store_id}")
        model.model.Add(breach >= sum(parts) - budget)
        overtime_budget_slack[store_id] = breach
        overtime_parts.append(breach)

    premium_parts: list[Any] = []
    for (employee_id, index), premium in sorted(model.premiums.items()):
        slot = slots[index]
        penalty = _integer(targets[slot.location_id].premium_penalty_weight,
                           description=f"cost_targets store {slot.location_id}")
        premium_parts.append(penalty * _cents(premium, description=f"premium employee {employee_id}") * model.assign[(employee_id, index)])
    premium_parts.extend(schedule_scoped_premium_parts(model, targets, inputs=inputs))

    priors = revenue_priors or {}
    labour_pct_breach_slack: dict[int, cp_model.IntVar] = {}
    labour_pct_parts: list[Any] = []
    omitted: list[str] = []
    for store in sorted(inputs.stores, key=lambda item: item.location_id):
        records = tuple(record for record in inputs.demand.records if record.location_id == store.location_id)
        categories = sorted({record.product_category for record in records})
        missing = [category for category in categories if (store.location_id, category) not in priors]
        if missing:
            omitted.append(f"labour_pct_breach store {store.location_id}: revenue prior unavailable for {', '.join(missing)}")
            continue
        sales = sum(
            _cents(_decimal(record.p70, description=f"demand category {record.product_category}")
                   * _decimal(priors[(store.location_id, record.product_category)],
                              description=f"revenue prior store {store.location_id}"),
                   description=f"forecast sales store {store.location_id}")
            for record in records
        )
        target_cents = int((Decimal(sales) * _decimal(targets[store.location_id].target_labor_pct_of_sales,
                                                        description=f"cost_targets store {store.location_id}"))
                           .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        slack = model.model.NewIntVar(0, sum(_cents(slot.hours * _decimal(employee.hourly_rate,
                                                                            description=f"employee {employee.employee_id} hourly_rate"),
                                                        description="labour cost")
                                           for employee in employees for slot in slots if slot.location_id == store.location_id),
                                           f"labour_pct_s{store.location_id}")
        model.model.Add(slack >= sum(labour_by_store[store.location_id]) - target_cents)
        labour_pct_breach_slack[store.location_id] = slack
        labour_pct_parts.append(slack)

    terms = ObjectiveTerms(
        sum(labour_parts), sum(understaffing_parts), sum(overtime_parts), sum(premium_parts), sum(labour_pct_parts),
        sum(guaranteed_hours_parts), weights, understaffing_slack, overtime_slack, overtime_budget_slack,
        labour_pct_breach_slack, guaranteed_hours_slack,
        tuple(omitted), vacancy_demand,
    )
    model.model.Minimize(
        weights.labour_cost * terms.labour_cost
        + weights.understaffing * terms.understaffing
        + weights.overtime * terms.overtime
        + weights.premium * terms.premium
        + weights.labour_pct_breach * terms.labour_pct_breach
        + weights.guaranteed_hours_shortfall * terms.guaranteed_hours_shortfall
    )
    return terms
