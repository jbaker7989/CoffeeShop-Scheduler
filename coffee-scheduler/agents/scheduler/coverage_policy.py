"""Shared hard staffing rules and soft utilisation calculations."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from agents.scheduler.inputs import CoverageRuleInput, ThroughputInput
from agents.scheduler.shifts import SolverModelError


def coverage_headcount(row: CoverageRuleInput) -> int:
    try:
        value = Decimal(row.value)
    except (InvalidOperation, ValueError):
        raise SolverModelError(f"coverage_rules rule {row.rule_id!r}: unparseable value {row.value!r}") from None
    if not value.is_finite() or value < 0 or value != value.to_integral_value():
        raise SolverModelError(f"coverage_rules rule {row.rule_id!r}: invalid headcount {row.value!r}")
    return int(value)


def coverage_rules(rows: Iterable[CoverageRuleInput], *terms: str) -> tuple[CoverageRuleInput, ...]:
    terms = tuple(term.lower() for term in terms)
    rows = [
        row for row in rows
        if all(term in " ".join((row.rule_id, row.description, row.basis)).lower() for term in terms)
    ]
    if not rows:
        raise SolverModelError(f"coverage_rules rule {'/'.join(terms)!r}: missing")
    for row in rows:
        # FLAG rules are enabled by their presence and intentionally have no numeric value.
        # In particular, the seeded COV-BREAK-RELIEF row is NULL/FLAG.
        if row.unit != "FLAG":
            coverage_headcount(row)
    return tuple(rows)


def applies_to_store(row: CoverageRuleInput, location_id: int) -> bool:
    return row.location_id is None or row.location_id == location_id


def hard_coverage_rules(rows: tuple[CoverageRuleInput, ...]):
    min_crew = coverage_rules(rows, "min", "crew")
    key_holder = {}
    for edge in ("OPEN", "CLOSE"):
        rule_id = f"COV-KEYHOLDER-{edge}"
        rules = tuple(rule for rule in rows if rule.rule_id == rule_id)
        if len(rules) != 1:
            raise SolverModelError(f"coverage_rules rule {rule_id!r}: expected one rule")
        key_holder[edge] = rules[0]
        coverage_headcount(rules[0])
    fpc = coverage_rules(rows, "fpc")
    peak_skill = coverage_rules(rows, "peak", "skill")
    break_relief = coverage_rules(rows, "break", "relief")
    return min_crew, key_holder, fpc, peak_skill, break_relief


def peak_hours(records, location_id: int, day: date, *, zone: ZoneInfo) -> set[int]:
    values: dict[int, Decimal] = {}
    for record in records:
        local = record.forecast_hour.astimezone(zone)
        if record.location_id == location_id and local.date() == day:
            values[local.hour] = values.get(local.hour, Decimal()) + record.p70
    if not values:
        return set()
    high = max(values.values())
    return {hour for hour, value in values.items() if value == high}


class ObjectiveError(Exception):
    """An objective input cannot be represented safely in the integer model."""


def objective_decimal(value: object, *, description: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ObjectiveError(f"{description}: unparseable value {value!r}") from None
    if not result.is_finite():
        raise ObjectiveError(f"{description}: invalid value {value!r}")
    return result


def required_labour_hours(demand: Iterable[Any], throughput: Iterable[ThroughputInput], *, utilisation_target: Decimal) -> Decimal:
    """Return p70 preparation hours at the supplied utilisation target, without model state."""
    utilisation = objective_decimal(utilisation_target, description="coverage_rules rule 'COV-UTIL-TARGET'")
    if not Decimal() < utilisation <= Decimal(1):
        raise ObjectiveError(f"coverage_rules rule 'COV-UTIL-TARGET': invalid value {utilisation_target!r}")
    standards = {row.product_category: row for row in throughput}
    total_seconds = Decimal()
    for record in demand:
        category = str(record.product_category)
        standard = standards.get(category)
        if standard is None:
            raise ObjectiveError(f"throughput_standards category {category!r}: missing")
        units = objective_decimal(record.p70, description=f"demand category {category!r}")
        seconds = objective_decimal(standard.seconds_per_unit, description=f"throughput_standards category {category!r}")
        if units < 0 or seconds < 0:
            raise ObjectiveError(f"throughput_standards category {category!r}: negative demand or seconds_per_unit")
        total_seconds += units * seconds
    return total_seconds / Decimal(3600) / utilisation


def utilisation_target(rules: Iterable[CoverageRuleInput]) -> Decimal:
    rows = [row for row in rules if row.rule_id == "COV-UTIL-TARGET"]
    if len(rows) != 1:
        raise ObjectiveError("coverage_rules rule 'COV-UTIL-TARGET': missing or duplicated")
    return objective_decimal(rows[0].value, description="coverage_rules rule 'COV-UTIL-TARGET'")


