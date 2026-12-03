"""Check a draft's affected store-hours using the solver's coverage policy."""

from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from psycopg.rows import dict_row

from agents.scheduler.coverage_policy import (
    ObjectiveError,
    applies_to_store,
    coverage_headcount,
    hard_coverage_rules,
    peak_hours,
    required_labour_hours,
    utilisation_target,
)
from agents.scheduler.inputs import SolverInputError, build_coverage_rules, build_stores, load_throughput
from agents.scheduler.shifts import SolverModelError
from compliance import site_supervision
from contracts.forecast import ForecastContractError, from_row
from data_access.session import execute_statement

_UTIL_RULE = "COV-UTIL-TARGET"


def _issue(group, rule_id, reason, start=None):
    return {"group": group, "rule_id": rule_id, "reason": reason, "hour": start.isoformat() if start else None}


def _hour_windows(store, day, zone):
    window = store.open_windows.get(day.weekday())
    if window is None:
        return
    midnight = datetime.combine(day, time())
    closing = store.partial_close_hours.get(day.weekday(), Decimal(window.close_hour))
    start = (midnight + timedelta(hours=window.open_hour)).replace(tzinfo=zone).astimezone(UTC)
    end = (midnight + timedelta(minutes=int(closing * 60))).replace(tzinfo=zone).astimezone(UTC)
    if end <= start:
        raise SolverModelError(f"Store {store.location_id} has an invalid opening window on {day}.")
    while start < end:
        stop = min(end, start + timedelta(hours=1))
        yield start, stop, start.astimezone(zone)
        start = stop


def _hard_hour(location, policy, covering, start, *, peak, opening, closing, capacity):
    min_crew, key_holder, fpc, skill, break_relief = policy
    headcount = len(covering)
    checks = (
        ("coverage_min_crew", min_crew, headcount),
        ("coverage_break_relief", break_relief, headcount),
        ("coverage_fpc", fpc, sum(bool(row["food_protection_cert"]) for row in covering)),
        ("coverage_peak_skill", skill if peak else (), sum(row["skill_level"] == 3 for row in covering)),
        (
            "coverage_key_holder",
            tuple(key_holder[edge] for edge, applies in (("OPEN", opening), ("CLOSE", closing)) if applies),
            sum(bool(row["is_key_holder"]) for row in covering),
        ),
    )
    issues = []
    for group, rules, actual in checks:
        for rule in rules:
            if applies_to_store(rule, location) and not (group == "coverage_break_relief" and rule.unit == "FLAG"):
                minimum = coverage_headcount(rule)
                if actual < minimum:
                    issues.append(_issue(group, rule.rule_id, f"{actual} scheduled, at least {minimum} required.", start))
    if headcount > capacity:
        issues.append(_issue("station_capacity", "station_capacity", f"{headcount} scheduled, maximum {capacity}.", start))
    return issues


def _weekly_forecasts(cursor, location, week, zone):
    start = datetime.combine(week, time(), zone)
    end = datetime.combine(week + timedelta(days=7), time(), zone)
    # A draft has no forecast pin. Select one current stored model for the store/week
    # so overlapping model versions never double-count demand.
    records = execute_statement(cursor, """
        WITH store_forecasts AS (
            SELECT f.*, m.trained_at
            FROM forecasts f
            LEFT JOIN forecast_models m USING (tenant_id, model_version)
            WHERE f.tenant_id = app_current_tenant() AND f.location_id = %s
              AND f.deleted_at IS NULL AND f.forecast_hour >= %s AND f.forecast_hour < %s
        ), chosen AS (
            SELECT model_version FROM store_forecasts
            ORDER BY trained_at DESC NULLS LAST, model_version DESC LIMIT 1
        )
        SELECT location_id, product_category, forecast_hour, p70, lower, upper, model_version, taxonomy_version
        FROM store_forecasts JOIN chosen USING (model_version)
    """, (location, start, end)).fetchall()
    return tuple(from_row(row) for row in records)


def _evaluate_coverage(store, policy_rows, forecasts, throughput, proposed, affected, zone, supervision=()):
    hard, warnings = [], []
    demand_by_hour = defaultdict(list)
    for record in forecasts:
        demand_by_hour[record.forecast_hour.astimezone(UTC)].append(record)

    days = set()
    for row in affected:
        day = row["start_at"].astimezone(zone).date()
        while day <= row["end_at"].astimezone(zone).date():
            days.add(day)
            day += timedelta(days=1)

    soft_unavailable = None
    for day in sorted(days):
        hours = list(_hour_windows(store, day, zone))
        relevant = [
            (index, start, stop, local) for index, (start, stop, local) in enumerate(hours)
            if any(row["start_at"] < stop and row["end_at"] > start for row in affected)
        ]
        if not relevant:
            continue
        covered_by_exact_rule = bool(site_supervision.active_requirements(supervision, day))
        rules = build_coverage_rules(
            row for row in policy_rows if (row["validity"] is None or day in row["validity"])
            and not (covered_by_exact_rule and row["rule_id"] == site_supervision.LEGACY_COVERAGE_RULE)
        )
        policy = hard_coverage_rules(rules)
        peaks = peak_hours(forecasts, store.location_id, day, zone=zone)
        peak_rule = next(
            (rule for rule in policy[3] if applies_to_store(rule, store.location_id) and coverage_headcount(rule) > 0),
            None,
        )
        if peak_rule and any(start not in demand_by_hour for start, _, _ in hours):
            hard.append(_issue("coverage_peak_skill", peak_rule.rule_id, "Peak coverage needs hourly demand for this day."))
        for index, start, stop, local in relevant:
            covering = list({
                row["employee_id"]: row for row in proposed if row["start_at"] <= start and stop <= row["end_at"]
            }.values())
            hard.extend(_hard_hour(
                store.location_id, policy, covering, local,
                peak=local.hour in peaks, opening=index == 0, closing=index == len(hours) - 1,
                capacity=min(store.stations, store.max_staff_on_floor),
            ))
            try:
                if not demand_by_hour[start]:
                    raise ObjectiveError("No forecast is available for some affected hours.")
                required = required_labour_hours(
                    demand_by_hour[start], throughput, utilisation_target=utilisation_target(rules),
                )
                scheduled = Decimal(len(covering)) * Decimal(str((stop - start).total_seconds())) / Decimal(3600)
                if scheduled < required:
                    warnings.append(_issue(
                        "utilisation", _UTIL_RULE,
                        f"{scheduled:g} staff-hours scheduled, {required:.2f} forecast staff-hours needed.", local,
                    ))
            except ObjectiveError as exc:
                soft_unavailable = str(exc)
    if soft_unavailable:
        warnings.append(_issue("utilisation", _UTIL_RULE, soft_unavailable))
    return hard, warnings


def check_coverage(conn, target, zone, proposed, affected):
    location = target["location_id"]
    try:
        with conn.cursor(row_factory=dict_row) as cursor:
            stores = execute_statement(cursor, """
                SELECT location_id, store_location, max_staff_on_floor, stations FROM stores
                WHERE tenant_id = app_current_tenant() AND location_id = %s AND deleted_at IS NULL
            """, (location,)).fetchall()
            hours = execute_statement(cursor, """
                SELECT location_id, day_of_week, open_time, close_time FROM store_hours
                WHERE tenant_id = app_current_tenant() AND location_id = %s AND deleted_at IS NULL
            """, (location,)).fetchall()
            policy_rows = execute_statement(cursor, """
                SELECT rule_id, location_id, description, value, unit, basis, validity FROM coverage_rules
                WHERE tenant_id = app_current_tenant() AND deleted_at IS NULL ORDER BY rule_id
            """).fetchall()
            forecasts = _weekly_forecasts(cursor, location, target["week_start"], zone)
        (store,) = build_stores(stores, hours)
        try:
            throughput = load_throughput(conn)
        except SolverInputError:
            # Throughput is only used for the advisory utilisation calculation.
            throughput = ()
        week = target["week_start"]
        # The edit and claim paths check the exact site rule against planned evidence first.
        supervision = site_supervision.active_rules(conn, week, week + timedelta(days=7))
        return _evaluate_coverage(store, policy_rows, forecasts, throughput, proposed, affected, zone, supervision)
    except (SolverInputError, SolverModelError, ForecastContractError, ValueError, TypeError) as exc:
        return [_issue("coverage", None, str(exc))], []
