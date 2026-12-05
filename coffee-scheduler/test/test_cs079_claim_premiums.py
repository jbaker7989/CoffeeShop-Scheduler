"""Workday premium reconciliation for CS-079 claims."""

import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_cs079_open_shifts import DSN, _seed_claim_policy
from test_cs079_open_shifts import claimant_pair as claimant_pair
from test_cs079_open_shifts import market as market

from api import db
from api.app import create_app
from api.onboarding import OnboardingService
from api.open_shifts import OpenShiftPost
from auth.service import Principal, TenantAuthService
from compliance import engine

ZONE = ZoneInfo("America/New_York")
WEEK = date(2026, 11, 30)


def _at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE)


def _span(day, start, end):
    return engine.ShiftSpan(_at(day, start), _at(day, end))


@pytest.fixture
def policy():
    spread = engine.Rule(
        rule_id="TEST-SPREAD", jurisdiction="US-FED", enforcement="PAY_ONLY",
        applies_age_min=None, applies_age_max=None, applies_school_status=None,
        applies_day_type=None, applies_season=None, requires_employer_flag=None,
        metric="span_hours", operator="TRIGGER_WHEN_GT", value_num=Decimal("10"),
        value_text=None, unit="HOURS", consequence="Add 1 hr pay at basic minimum wage",
        waivable_by_consent=False, waiver_doc_required=False, priority=1,
        effective_from=date(2020, 1, 1), effective_to=None, verification_status="VERIFIED",
    )
    floor = replace(
        spread, rule_id="TEST-RATE", enforcement="HARD", metric="rate",
        operator=">=", value_num=Decimal("20"), unit="USD", consequence=None,
    )
    return engine.Snapshot(
        tenant_id="test-tenant", timezone=ZONE.key, jurisdictions=("US-FED",),
        employer_flags={}, employee=engine.Employee(11, date(1990, 1, 1), Decimal("25"), False, None, False),
        rules=(spread, floor), waivers=(), days={}, labor_days={}, wage_floor=floor.value_num,
    )


def _quote(snapshot, *prior, start=None, end=None):
    proposal = engine.Proposal(
        tenant_id=snapshot.tenant_id, location_id=17, employee_id=11, role="Barista",
        start_at=start or _at(2, 20), end_at=end or _at(2, 21), breaks=[], week_start=WEEK,
        week_shifts=list(prior), week_complete=True, schedule_change=True,
    )
    return engine.incremental_claim_premiums(snapshot, proposal, engine.evaluate(proposal, snapshot=snapshot))


# spec: F75.ac1 — the same local workday can incur a new obligation across UTC dates.
def test_quote_prices_a_new_same_workday_spread(policy):
    assert _quote(policy, _span(2, 10, 11)) == (("TEST-SPREAD", "20.00"),)


# spec: F75.ac1 — one obligation per supported workday even if it was already over the threshold.
def test_quote_deducts_only_the_same_workday_obligation(policy):
    assert _quote(policy, _span(2, 8, 9), _span(2, 17, 19)) == ()
    assert _quote(policy, _span(1, 8, 19), _span(2, 10, 11)) == (("TEST-SPREAD", "20.00"),)


# spec: F75.ac1 — the exact F10 charge boundary applies to the pre-change span as well.
def test_quote_does_not_deduct_for_a_baseline_at_the_threshold(policy):
    assert _quote(policy, _span(2, 9, 10), _span(2, 18, 19)) == (("TEST-SPREAD", "20.00"),)
    assert _quote(policy, _span(2, 11, 12)) == ()


# spec: F75.ac1 — unrelated assignments cannot suppress a newly incurred spread premium.
def test_quote_prices_new_workday_even_with_another_day_already_over_threshold(policy):
    assert _quote(policy, _span(1, 8, 19), start=_at(2, 8), end=_at(2, 19)) == (("TEST-SPREAD", "20.00"),)


# spec: F75.ac1 — two effective versions cannot produce a confirmed price for the same workday.
def test_quote_refuses_overlapping_spread_versions(policy):
    spread, floor = policy.rules
    conflicting = replace(spread, effective_from=WEEK, value_num=Decimal("12"))
    with pytest.raises(engine.ComplianceUnavailable, match="workday premium policy is ambiguous"):
        _quote(replace(policy, rules=(spread, conflicting, floor)), _span(2, 10, 11))


# spec: F75.ac1 — overlapping prior assignments are invalid workday baselines.
def test_quote_refuses_overlapping_workday_assignments(policy):
    with pytest.raises(engine.ComplianceUnavailable, match="Overlapping published shifts"):
        _quote(policy, _span(2, 8, 11), _span(2, 9, 12))


# spec: F75.ac1 — ambiguous assignment of an overnight span to a workday refuses pricing.
def test_quote_refuses_overnight_span_inputs(policy):
    overnight = engine.ShiftSpan(_at(1, 23), _at(2, 7))
    with pytest.raises(engine.ComplianceUnavailable, match="multiple workdays"):
        _quote(policy, overnight)
    with pytest.raises(engine.ComplianceUnavailable, match="multiple workdays"):
        _quote(policy, start=_at(2, 23), end=_at(3, 1))


# spec: F75.ac1 — next-day coverage cannot disappear because the proposed shift starts earlier.
def test_quote_refuses_overnight_shift_crossing_policy_activation(policy):
    spread, floor = policy.rules
    tomorrow = replace(spread, effective_from=date(2026, 12, 3))
    with pytest.raises(engine.ComplianceUnavailable, match="multiple workdays"):
        _quote(replace(policy, rules=(tomorrow, floor)), start=_at(2, 23), end=_at(3, 1))


# spec: F75.ac1 — only the modeled rate and one-hour obligation can yield a signed price.
@pytest.mark.parametrize("change", ["unsupported_amount", "nonbinding_rate"])
def test_quote_refuses_unmodeled_spread_price_inputs(policy, change):
    spread, floor = policy.rules
    if change == "unsupported_amount":
        spread = replace(spread, consequence="Add 2 hr pay at basic minimum wage")
    else:
        floor = replace(floor, enforcement="ADVISORY")
    with pytest.raises(engine.ComplianceUnavailable, match="spread premium terms|verified workday wage floor"):
        _quote(replace(policy, rules=(spread, floor)), _span(2, 10, 11))


# spec: F75.ac1 — the snapshot wage floor must agree with the applicable verified rules.
def test_quote_refuses_a_wage_floor_driven_by_an_expired_rule(policy):
    spread, floor = policy.rules
    expired = replace(floor, rule_id="OLD-RATE", value_num=Decimal("24"), effective_to=WEEK)
    with pytest.raises(engine.ComplianceUnavailable, match="verified workday wage floor"):
        _quote(replace(policy, rules=(spread, floor, expired), wage_floor=expired.value_num), _span(2, 10, 11))


# spec: F75.ac1 — published hours cannot make an unverified spread rule eligible for pricing.
def test_quote_refuses_unverified_spread_rule(policy):
    spread, floor = policy.rules
    with pytest.raises(engine.ComplianceUnavailable, match="verified rules"):
        _quote(replace(policy, rules=(replace(spread, verification_status="VERIFY"), floor)), _span(2, 10, 11))


# spec: F75.ac1 — quote only the extra workday cost with published hours from another store.
# spec: F75.ac3 — submit with the quoted price or approve a zero-price reservation in the normal gateway.
@pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")
@pytest.mark.parametrize("already_owed", [False, True], ids=["first-come-price", "approval-zero-price"])
def test_cross_store_workday_quote_confirms(market, claimant_pair, monkeypatch, already_owed):
    repo, tenant, _, manager, _, shift = market
    week = _seed_claim_policy(market)
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-workday-premium-signing-fixture")
    with psycopg.connect(DSN) as conn:
        start, = conn.execute("SELECT start_at FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        conn.execute("UPDATE shift_rules SET value='1' WHERE tenant_id=%s AND rule_id='SR-MIN-REST'", (tenant,))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,18)", (tenant,))
        other_schedule, = conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s,18,%s,'published') RETURNING schedule_id
        """, (tenant, week)).fetchone()
        for hours_before in (12, 2) if already_owed else (12,):
            prior_start = start - timedelta(hours=hours_before)
            prior, = conn.execute("""
                INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id
            """, (tenant, other_schedule, prior_start, prior_start + timedelta(hours=1))).fetchone()
            conn.execute("""
                INSERT INTO shift_assignments (tenant_id,shift_id,employee_id) VALUES (%s,%s,11)
            """, (tenant, prior))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                value_num, unit, effective_from, verification_status, consequence)
            VALUES (%s,'TEST-SPREAD','US-FED','PAY_ONLY','span_hours','TRIGGER_WHEN_GT',
                    10,'HOURS','2020-01-01','VERIFIED','Add 1 hr pay at basic minimum wage')
        """, (tenant,))
        # A VERIFIED spread rule must be priced against explicit employer/workday authority, not a
        # guessed civil midnight. Provide it: stores 17 and 18 belong to one employer on a midnight
        # (00:00) workday, so the cross-store span combines and the amounts below are unchanged.
        zone, = conn.execute("SELECT timezone FROM tenants WHERE id = %s", (tenant,)).fetchone()
        for location in (17, 18):
            conn.execute("""
                INSERT INTO employer_workday_authority
                    (tenant_id, employer_id, location_id, zone, day_start, effective_from, source_ref)
                VALUES (%s, 'fixture', %s, %s, '00:00', '2020-01-01', 'synthetic-cs021e-verified-fixture')
            """, (tenant, location, zone))

    mode = "approval" if already_owed else "first_come"
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode=mode))
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "manager": Principal(str(tenant), str(manager), "manager"),
        "employee": Principal(str(tenant), str(claimant_pair[0]), "staff", employee_id=11),
    }.__getitem__
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    staff = {"Authorization": "Bearer employee"}
    path = f"/me/open-shifts/{opening['id']}"
    payload = {"request_id": str(uuid4())}
    with TestClient(app) as client:
        response = client.get(f"{path}/preview", headers=staff)
        assert response.status_code == 200, response.text
        preview = response.json()
        if already_owed:
            assert preview["premiums"] == []
            assert preview["quote"] is None
        else:
            assert preview["premiums"] == [["TEST-SPREAD", "20.00"]]
            assert preview["quote"]
            rejected = client.post(f"{path}/claim", json=payload, headers=staff)
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["detail"]["code"] == "new_quote_required"
            payload["quote"] = preview["quote"]
        response = client.post(f"{path}/claim", json=payload, headers=staff)
        assert response.status_code == 200, response.text
        claim = response.json()
        if already_owed:
            assert claim["status"] == "pending"
            response = client.post(
                f"/schedule/open-shift-claims/{claim['id']}/decision", json={"approve": True},
                headers={"Authorization": "Bearer manager"},
            )
            assert response.status_code == 200, response.text
            claim = response.json()
        assert claim["status"] == "confirmed"


def _spread_market(market, claimant, mode):
    """Seed the cross-store verified-spread scenario (store 17 claim + a 12h-earlier store-18 shift,
    same employer, midnight authority) and return (opening, app, staff_headers, prior_shift_id)."""
    repo, tenant, _, manager, _, shift = market
    week = _seed_claim_policy(market)
    with psycopg.connect(DSN) as conn:
        start, = conn.execute("SELECT start_at FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        conn.execute("UPDATE shift_rules SET value='1' WHERE tenant_id=%s AND rule_id='SR-MIN-REST'", (tenant,))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,18)", (tenant,))
        other, = conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s,18,%s,'published') RETURNING schedule_id
        """, (tenant, week)).fetchone()
        prior_start = start - timedelta(hours=12)
        prior, = conn.execute("""
            INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
            VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id
        """, (tenant, other, prior_start, prior_start + timedelta(hours=1))).fetchone()
        conn.execute("INSERT INTO shift_assignments (tenant_id,shift_id,employee_id) VALUES (%s,%s,11)", (tenant, prior))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                value_num, unit, effective_from, verification_status, consequence)
            VALUES (%s,'TEST-SPREAD','US-FED','PAY_ONLY','span_hours','TRIGGER_WHEN_GT',
                    10,'HOURS','2020-01-01','VERIFIED','Add 1 hr pay at basic minimum wage')
        """, (tenant,))
        zone, = conn.execute("SELECT timezone FROM tenants WHERE id = %s", (tenant,)).fetchone()
        for location in (17, 18):
            conn.execute("""
                INSERT INTO employer_workday_authority
                    (tenant_id, employer_id, location_id, zone, day_start, effective_from, source_ref)
                VALUES (%s, 'fixture', %s, %s, '00:00', '2020-01-01', 'synthetic-cs021e-stale-fixture')
            """, (tenant, location, zone))
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode=mode))
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "manager": Principal(str(tenant), str(manager), "manager"),
        "employee": Principal(str(tenant), str(claimant), "staff", employee_id=11),
    }.__getitem__
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    return opening, app, {"Authorization": "Bearer employee"}, prior


# spec: F75.ac1 — a stale rate re-dating (same id and value, same $20 premium) rejects the claim.
@pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")
def test_stale_rate_change_rejects_claim(market, claimant_pair, monkeypatch):
    _, tenant, *_ = market
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-workday-premium-signing-fixture")
    opening, app, staff, _ = _spread_market(market, claimant_pair[0], "first_come")
    path = f"/me/open-shifts/{opening['id']}"
    with TestClient(app) as client:
        preview = client.get(f"{path}/preview", headers=staff).json()
        assert preview["premiums"] == [["TEST-SPREAD", "20.00"]], preview
        # Re-date the applicable rate to a later still-in-force date; the $20 premium is unchanged.
        with psycopg.connect(DSN) as conn:
            conn.execute(
                "UPDATE labor_rules SET effective_from='2026-11-01' WHERE tenant_id=%s AND rule_id='TEST-RATE'",
                (tenant,),
            )
        response = client.post(
            f"{path}/claim", json={"request_id": str(uuid4()), "quote": preview["quote"]}, headers=staff,
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "new_quote_required"


# spec: F75.ac1 — a stale same-price assignment change rejects at manager approval.
@pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")
def test_stale_assignment_change_rejects_approval(market, claimant_pair, monkeypatch):
    repo, tenant, _, manager, *_ = market
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-workday-premium-signing-fixture")
    opening, app, staff, prior = _spread_market(market, claimant_pair[0], "approval")
    path = f"/me/open-shifts/{opening['id']}"
    with TestClient(app) as client:
        preview = client.get(f"{path}/preview", headers=staff).json()
        assert preview["premiums"] == [["TEST-SPREAD", "20.00"]], preview
        claim = client.post(
            f"{path}/claim", json={"request_id": str(uuid4()), "quote": preview["quote"]}, headers=staff,
        )
        assert claim.status_code == 200, claim.text
        # Move the same-employer prior shift by an hour: still over ten hours, still $20, but the
        # scoped assignment state changed, so the stored acknowledgement is stale at approval.
        with psycopg.connect(DSN) as conn:
            conn.execute("""
                UPDATE shifts SET start_at = start_at - interval '1 hour', end_at = end_at - interval '1 hour'
                WHERE tenant_id=%s AND shift_id=%s
            """, (tenant, prior))
        decision = client.post(
            f"/schedule/open-shift-claims/{claim.json()['id']}/decision", json={"approve": True},
            headers={"Authorization": "Bearer manager"},
        )
        assert decision.status_code == 409, decision.text
        assert decision.json()["detail"]["code"] == "new_quote_required"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
