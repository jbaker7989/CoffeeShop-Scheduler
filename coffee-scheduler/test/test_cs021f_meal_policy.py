"""CS-021f approval boundaries and trusted PostgreSQL policy lookup."""

import os
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_cs021_compliance_verification import NY, TENANT, _proposal, _rule, _snapshot

from compliance.engine import Break, ComplianceUnavailable, MealPeriodPolicy, evaluate
from data_access.session import open_session_context

OVERNIGHT = "NY-MEAL-EARLY-LATE-START"
NOON = "NY-MEAL-NOON"
POLICY = MealPeriodPolicy(TENANT, 5, date(2026, 12, 4))
DSN = os.environ.get("DATABASE_URL")
DB_TEST = pytest.mark.skipif(
    not DSN or os.environ.get("CS061B_DATABASE_INTEGRATION") != "1",
    reason="requires a disposable migrated database",
)
RULES = (
    _rule(
        rule_id=OVERNIGHT, metric="break_minutes", operator=">=", unit="MINUTES", value_num=45,
        value_text="start 13:00-06:00", consequence="Shift >6 hrs needs a meal midway",
        verification_status="VERIFY",
    ),
    _rule(rule_id=NOON, metric="break_minutes", operator=">=", unit="MINUTES", value_num=30,
          value_text="11:00-14:00", consequence="Shift >6 hours needs a lunch break"),
)


def local(hour, minute=0, *, day=10, second=0):
    return datetime(2027, 1, day, hour, minute, second, tzinfo=NY)


def check(start, end, *meals, location=5, policy=POLICY):
    return evaluate(
        _proposal(location_id=location, start_at=start, end_at=end,
                  breaks=[Break(lo, hi) for lo, hi in meals]),
        snapshot=_snapshot(RULES, meal_period_policy=policy),
    )


def verdict(evaluation, rule_id):
    return next(row.result for row in evaluation.results if row.rule_id == rule_id)


# spec: F19.ac22 — inclusive start endpoints and exact elapsed seconds.
@pytest.mark.parametrize(("offset", "expected"), [
    (-3601, "FAIL"), (-3600, "PASS"), (3600, "PASS"), (3601, "FAIL"),
])
def test_overnight_start_window(offset, expected):
    start = local(22) + timedelta(seconds=offset)
    outcome = check(local(18), local(2, day=11), (start, start + timedelta(minutes=45)))
    assert verdict(outcome, OVERNIGHT) == expected
    assert not outcome.claims_legal_accuracy


# spec: F19.ac22 — rounding an exact half-microsecond midpoint cannot widen the window.
def test_overnight_window_does_not_round_a_fractional_midpoint():
    end = local(2, day=11) + timedelta(microseconds=1)
    early = local(21)
    just_inside = early + timedelta(microseconds=1)
    assert verdict(check(local(18), end, (early, early + timedelta(minutes=45))), OVERNIGHT) == "FAIL"
    assert verdict(check(
        local(18), end, (just_inside, just_inside + timedelta(minutes=45)),
    ), OVERNIGHT) == "PASS"


# spec: F19.ac22 — split, short, and out-of-shift meals cannot satisfy the policy.
@pytest.mark.parametrize("meals", [
    ((local(21), local(21, 44, second=59)),),
    ((local(21), local(21, 25)), (local(21, 25), local(21, 45))),
    ((local(17, 59), local(18, 45)),),
])
def test_overnight_requires_a_complete_meal(meals):
    assert verdict(check(local(18), local(2, day=11), *meals), OVERNIGHT) == "FAIL"


# spec: F19.ac22 — two local folds form a single 45-minute elapsed meal.
def test_overnight_uses_elapsed_time_at_the_fall_transition():
    start = datetime(2027, 11, 6, 22, tzinfo=NY)
    end = datetime(2027, 11, 7, 6, tzinfo=NY)
    meal = (datetime(2027, 11, 7, 1, 30, tzinfo=NY), datetime(2027, 11, 7, 1, 15, tzinfo=NY, fold=1))
    assert verdict(check(start, end, meal), OVERNIGHT) == "PASS"


# spec: F19.ac23 — exactly six continuous hours pass; one more second requires another meal.
def test_continuous_work_is_checked_separately_from_the_window():
    start, end = local(13), local(1, 45, day=11)
    meal = (local(19), local(19, 45))
    assert verdict(check(start, end, meal), OVERNIGHT) == "PASS"
    misplaced = (local(19, second=1), local(19, 45, second=1))
    assert verdict(check(start, end, misplaced), OVERNIGHT) == "FAIL"
    assert verdict(check(start, end, (local(16), local(16, 45)), misplaced), OVERNIGHT) == "PASS"
    assert verdict(check(start, end + timedelta(seconds=1), meal), OVERNIGHT) == "FAIL"


# spec: F19.ac24 — the local start bounds and six-hour threshold are exact.
@pytest.mark.parametrize(("start", "elapsed", "expected"), [
    (local(12, 59, second=59), 6 * 3600 + 1, "PASS"),
    (local(13), 6 * 3600, "PASS"),
    (local(13), 6 * 3600 + 1, "FAIL"),
    (local(5, 59, second=59), 7 * 3600, "FAIL"),
    (local(6), 7 * 3600, "PASS"),
    (local(6, second=1), 7 * 3600, "PASS"),
])
def test_exact_overnight_start_bounds(start, elapsed, expected):
    assert verdict(check(start, start + timedelta(seconds=elapsed)), OVERNIGHT) == expected


# spec: F19.ac25 — 06:00 starts use a single complete meal within the available noon overlap.
@pytest.mark.parametrize(("end", "meal", "expected"), [
    (local(12, 30), (local(11), local(11, 30)), "PASS"),
    (local(12, 30), (local(12), local(12, 30)), "PASS"),
    (local(12, 30), (local(12, second=1), local(12, 30, second=1)), "FAIL"),
    (local(12, 30), (local(10, 59, second=59), local(11, 30)), "FAIL"),
    (local(14, 30), (local(13, 30), local(14)), "PASS"),
    (local(14, 30), (local(13, 30), local(14, second=1)), "FAIL"),
])
def test_noon_overlap(end, meal, expected):
    outcome = check(local(6), end, meal)
    assert verdict(outcome, NOON) == expected


# spec: F19.ac24 — an afternoon overnight meal does not also trigger the noon rule.
def test_afternoon_policy_does_not_require_a_second_noon_meal():
    result = check(local(13), local(19, 30), (local(16), local(16, 45)))
    assert not result.binding


# spec: F19.ac26 — another location and dates before activation use the existing strict midpoint.
def test_scope_and_effective_date():
    meal = (local(21), local(21, 45))
    assert verdict(check(local(18), local(2, day=11), meal, location=6), OVERNIGHT) == "FAIL"
    future = MealPeriodPolicy(TENANT, 5, date(2027, 1, 11))
    assert verdict(check(local(18), local(2, day=11), meal, policy=future), OVERNIGHT) == "FAIL"


# spec: F19.ac26 — stale legal input cannot silently skip active company meal checks.
def test_active_policy_refuses_expired_rule():
    noon = replace(RULES[1], effective_to=date(2027, 1, 10))
    with pytest.raises(ComplianceUnavailable, match="meal policy requires one active"):
        evaluate(
            _proposal(start_at=local(6), end_at=local(12, 30)),
            snapshot=_snapshot((RULES[0], noon), meal_period_policy=POLICY),
        )


def seed_tenant(conn, uid):
    conn.execute("INSERT INTO tenants (id,slug,name,status,timezone,jurisdiction) "
                 "VALUES (%s,%s,'Synthetic meal policy','active','America/New_York','NY-STATE+NYC')",
                 (uid, f"meal-{uid.hex}"))
    conn.execute("INSERT INTO stores (tenant_id,location_id) VALUES (%s,5),(%s,6)", (uid, uid))
    conn.execute("INSERT INTO employer_config (tenant_id,employer_id) VALUES (%s,'meal-test')", (uid,))
    conn.execute("INSERT INTO employees (tenant_id,employee_id,dob,hourly_rate) "
                 "VALUES (%s,1003,'1990-01-01',25)", (uid,))
    for rule in RULES:
        conn.execute("""
            INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,
              value_num,value_text,unit,consequence,effective_from,verification_status)
            VALUES (%s,%s,'NY-STATE','HARD','break_minutes','>=',%s,%s,'MINUTES',%s,'2026-01-01',%s)
        """, (uid, rule.rule_id, rule.value_num, rule.value_text, rule.consequence, rule.verification_status))


# spec: F19.ac26 / F19.ac27 — normal F10 evaluation reads the trusted tenant/store policy under RLS.
@DB_TEST
def test_live_policy_is_store_scoped_and_read_only():
    owner, foreign = uuid4(), uuid4()
    with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
        seed_tenant(conn, owner)
        seed_tenant(conn, foreign)
        conn.execute("""
            INSERT INTO store_meal_period_policies (tenant_id, location_id, effective_from, source_ref)
            VALUES (%s,5,'2026-12-04','synthetic-counsel-approval')
        """, (owner,))
        for uid, store, expected in ((owner, 5, "PASS"), (owner, 6, "FAIL"), (foreign, 5, "FAIL")):
            with conn.transaction():
                open_session_context(conn, role="app_rw", tenant_id=str(uid))
                result = evaluate(_proposal(
                    tenant_id=str(uid), location_id=store, start_at=local(18), end_at=local(2, day=11),
                    breaks=[Break(local(21), local(21, 45))],
                ), conn=conn)
                assert verdict(result, OVERNIGHT) == expected
                with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                    conn.execute("UPDATE store_meal_period_policies SET effective_from = '2024-01-01'")
                conn.execute("RESET ROLE")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
