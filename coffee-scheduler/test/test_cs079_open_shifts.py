"""CS-079 posting through the production repository on disposable PostgreSQL."""

import os
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from time import monotonic
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import db
from api.app import create_app
from api.onboarding import OnboardingService
from api.open_shifts import OpenShiftPost
from api.schedule_publish import PublicationError
from auth.service import Principal, TenantAuthService

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")


@pytest.fixture
def market(monkeypatch):
    monkeypatch.setattr(db, "GATEWAY_DATABASE_URL", os.environ.get("DATABASE_URL_POOLED") or DSN)
    with psycopg.connect(DSN) as conn:
        tenant, foreign = uuid4(), uuid4()
        start = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=14)
        week = start.date() - timedelta(days=start.weekday())
        for owner in (tenant, foreign):
            conn.execute(
                "INSERT INTO tenants (id, slug, name, status, timezone) VALUES (%s,%s,'Test','active','UTC')",
                (owner, owner.hex),
            )
            conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 17)", (owner,))
            conn.execute("INSERT INTO employees (tenant_id, employee_id) VALUES (%s, 11)", (owner,))
        manager = conn.execute(
            """INSERT INTO tenant_users (tenant_id, email, password_hash, role)
               VALUES (%s,'manager@example.test','fixture','manager') RETURNING id""",
            (tenant,),
        ).fetchone()[0]
        schedule = conn.execute(
            """INSERT INTO schedules (tenant_id, location_id, week_start, status)
               VALUES (%s,17,%s,'published') RETURNING schedule_id""",
            (tenant, week),
        ).fetchone()[0]
        shift = conn.execute(
            """INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
               VALUES (%s,%s,17,'Barista',%s,%s) RETURNING shift_id""",
            (tenant, schedule, start, start + timedelta(hours=2)),
        ).fetchone()[0]
    repository = db.GatewayDatabase()
    try:
        yield repository, tenant, foreign, manager, schedule, shift
    finally:
        repository.close()
        # Tenant rows are disposable fixtures. Tear down children in dependency order.
        with psycopg.connect(DSN) as conn:
            conn.execute("DELETE FROM employer_workday_authority WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM store_actual_supervision_reviews WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM store_supervision_duty WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM store_supervision_operating_days WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM employee_credentials WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM open_shift_outcome_notifications WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM open_shift_claims WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM schedule_notifications WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM schedule_versions WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM open_shift_postings WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM shift_assignments WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM shifts WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM schedules WHERE tenant_id = %s", (tenant,))
            # The immutable audit record is retained in this disposable database.
            conn.execute("DELETE FROM tenant_users WHERE tenant_id = %s", (tenant,))
            conn.execute("DELETE FROM tenants WHERE id IN (%s,%s)", (tenant, foreign))


# spec: F75.ac5 — independent connections post at most one vacancy and write one audit event.
def test_concurrent_posts_are_idempotent(market):
    repo, tenant, _, manager, _, shift = market
    ready = Barrier(2)

    def post():
        ready.wait(timeout=5)
        return repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [pool.submit(post) for _ in range(2)]
        opening = first.result(timeout=12)
        assert second.result(timeout=12) == opening
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT count(*) FROM audit_log WHERE tenant_id = %s AND action = 'open_shift.posted'", (tenant,),
        ).fetchone() == (1,)

    with pytest.raises(PublicationError, match="already posted"):
        repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode="approval"))


# spec: F75.ac6 — foreign scope and stale schedule revisions are invisible to employee reads.
def test_posting_visibility_requires_current_vacancy(market):
    repo, tenant, foreign, manager, schedule, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    assert [row["id"] for row in repo.fetch_open_shifts(str(tenant), 11)] == [opening["id"]]
    assert repo.fetch_open_shifts(str(foreign), 11) == []
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE schedules SET version = 2 WHERE tenant_id = %s AND schedule_id = %s", (tenant, schedule))
    assert repo.fetch_open_shifts(str(tenant), 11) == []
    with pytest.raises(PublicationError, match="version"):
        repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))


# spec: F75.ac5 — a shift with an existing assignment is never posted as a vacancy.
def test_assigned_shift_is_refused(market):
    repo, tenant, _, manager, _, shift = market
    with psycopg.connect(DSN) as conn:
        conn.execute(
            "INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,11)", (tenant, shift),
        )
    with pytest.raises(PublicationError, match="vacancy"):
        repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))


# spec: F75.ac6 — authenticate and authorize at both normal HTTP entry points.
def test_http_posts_and_reads_with_production_repository(market):
    repo, tenant, foreign, manager, _, shift = market
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "manager": Principal(str(tenant), str(manager), "manager"),
        "employee": Principal(str(tenant), str(uuid4()), "staff", employee_id=11),
        "foreign": Principal(str(foreign), str(uuid4()), "staff", employee_id=11),
        "unlinked": Principal(str(tenant), str(uuid4()), "staff"),
    }.__getitem__
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    with TestClient(app) as client:
        vacancy = f"/schedule/shifts/{shift}/open-posting"
        headers = {"Authorization": "Bearer manager"}
        assert client.post(vacancy, json={"expected_version": 1}).status_code == 401
        assert client.post(vacancy, json={"expected_version": True}, headers=headers).status_code == 422
        assert client.post(
            vacancy, json={"expected_version": 1}, headers={"Authorization": "Bearer employee"},
        ).status_code == 403
        response = client.post(vacancy, json={"expected_version": 1}, headers=headers)
        assert response.status_code == 200, response.text
        opening = response.json()
        employee = client.get("/me/open-shifts", headers={"Authorization": "Bearer employee"})
        assert employee.status_code == 200, employee.text
        assert [row["id"] for row in employee.json()["open_shifts"]] == [opening["id"]]
        assert "posted_by" not in employee.json()["open_shifts"][0]
        foreign = client.get("/me/open-shifts", headers={"Authorization": "Bearer foreign"})
        assert foreign.json() == {"open_shifts": []}
        assert client.get("/me/open-shifts", headers={"Authorization": "Bearer unlinked"}).status_code == 403


# spec: F75.ac5 — a replay after the posting actor loses authority is denied.
def test_disabled_manager_cannot_replay_post(market):
    repo, tenant, _, manager, _, shift = market
    payload = OpenShiftPost(expected_version=1)
    repo.post_open_shift(str(tenant), str(manager), shift, payload)
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE tenant_users SET is_active = false WHERE tenant_id = %s AND id = %s", (tenant, manager))
    with pytest.raises(PublicationError) as error:
        repo.post_open_shift(str(tenant), str(manager), shift, payload)
    assert error.value.status == 403


# spec: F75.ac6 — the staff database role has no direct marketplace grants.
def test_employee_role_cannot_read_posting_metadata_or_write(market):
    repo, tenant, _, manager, _, shift = market
    repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    with psycopg.connect(DSN) as conn:
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL ROLE app_employee")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
            conn.execute("SELECT set_config('app.employee_id', '11', true)")
            for statement in ("SELECT posted_by FROM open_shift_postings", "DELETE FROM open_shift_postings"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                    conn.execute(statement)


# spec: F75.ac7 — create the unassigned slot through the normal manager gateway and replay safely.
def test_manager_creates_a_new_vacancy_through_http(market):
    repo, tenant, _, manager, schedule, shift = market
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal(str(tenant), str(manager), "manager")
    with psycopg.connect(DSN) as conn:
        start, end = conn.execute(
            "SELECT start_at, end_at FROM shifts WHERE tenant_id = %s AND shift_id = %s", (tenant, shift),
        ).fetchone()
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    url = f"/schedule/{schedule}/open-shifts"
    headers = {"Authorization": "Bearer manager"}
    payload = {"expected_version": 1, "request_id": str(uuid4()), "role": "Barista",
               "start_at": start.isoformat(), "end_at": end.isoformat()}
    with TestClient(app) as client:
        created = client.post(url, json=payload, headers=headers)
        assert created.status_code == 200, created.text
        assert created.json()["shift_id"] != str(shift)
        assert client.post(url, json=payload, headers=headers).json() == created.json()
        assert client.post(url, json=payload | {"role": "Register"}, headers=headers).status_code == 409
        wrong = payload | {"request_id": str(uuid4()), "expected_version": 2}
        assert client.post(url, json=wrong, headers=headers).status_code == 409
        assert client.post(
            url, json=payload | {"request_id": str(uuid4()), "station_id": "missing"}, headers=headers,
        ).status_code == 422
        with psycopg.connect(DSN) as conn:
            conn.execute(
                "UPDATE schedules SET version = 2 WHERE tenant_id = %s AND schedule_id = %s", (tenant, schedule),
            )
        replay_on_new_version = client.post(url, json=payload | {"expected_version": 2}, headers=headers)
        assert replay_on_new_version.status_code == 409, replay_on_new_version.text
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT count(*) FROM shifts WHERE tenant_id = %s AND schedule_id = %s", (tenant, schedule),
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT count(*) FROM shift_assignments WHERE tenant_id = %s", (tenant,),
        ).fetchone() == (0,)


@pytest.fixture
def claimant_pair(market):
    _, tenant, _, _, _, _ = market
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO employees (tenant_id, employee_id) VALUES (%s, 12)", (tenant,))
        people = [
            conn.execute("""
                INSERT INTO tenant_users (tenant_id, email, password_hash, role, employee_id)
                VALUES (%s, %s, 'fixture', 'staff', %s) RETURNING id
            """, (tenant, f"staff-{employee}@example.test", employee)).fetchone()[0]
            for employee in (11, 12)
        ]
    return people


# spec: F75.ac9 — configure a bounded lifetime without extending previous reservations.
@pytest.mark.parametrize(("mode", "seconds"), [
    ("default", None), ("configured", "1"), ("configured", "43"), ("capped", "604800"),
    ("invalid", "604801"), ("invalid", "0"), ("invalid", ""), ("invalid", "1.5"),
])
def test_approval_reservation_lifetime(market, claimant_pair, monkeypatch, mode, seconds):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    actor = str(claimant_pair[0])
    request = uuid4()
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    if seconds is None:
        monkeypatch.delenv("OPEN_SHIFT_RESERVATION_SECONDS", raising=False)
    else:
        monkeypatch.setenv("OPEN_SHIFT_RESERVATION_SECONDS", seconds)
    with psycopg.connect(DSN) as conn:
        if mode == "capped":
            start, = conn.execute("SELECT date_trunc('minute',clock_timestamp()) + interval '2 minutes 10 seconds'").fetchone()
            day = start.astimezone(UTC).date()
            conn.execute("UPDATE schedules SET week_start=%s WHERE schedule_id=%s",
                         (day - timedelta(days=day.weekday()), schedule))
            conn.execute("UPDATE shifts SET start_at=%s,end_at=%s WHERE shift_id=%s",
                         (start, start + timedelta(seconds=1), shift))
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode="approval"))
    if mode == "invalid":
        with pytest.raises(PublicationError) as error:
            repo.claim_open_shift(str(tenant), actor, 11, opening["id"], request, None)
        assert error.value.detail["code"] == "reservation_unavailable"
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT count(*) FROM open_shift_claims WHERE tenant_id=%s", (tenant,)).fetchone() == (0,)
        return

    with psycopg.connect(DSN) as conn:
        before, = conn.execute("SELECT clock_timestamp()").fetchone()
        claim = repo.claim_open_shift(str(tenant), actor, 11, opening["id"], request, None)
        after, = conn.execute("SELECT clock_timestamp()").fetchone()
    if mode == "capped":
        assert claim["expires_at"] == start
    else:
        duration = timedelta(seconds=int(seconds or "900"))
        assert before + duration <= claim["expires_at"] <= after + duration
    monkeypatch.setenv("OPEN_SHIFT_RESERVATION_SECONDS", "1800")
    assert repo.claim_open_shift(str(tenant), actor, 11, opening["id"], request, None) == claim


# spec: F75.ac2
# spec: F75.ac4
def test_claim_race_versions_schedule_once(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    ready = Barrier(2)

    def submit(actor, employee):
        ready.wait(timeout=5)
        return repo.claim_open_shift(str(tenant), str(actor), employee, opening["id"], uuid4(), None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, actor, employee) for employee, actor in zip((11, 12), claimant_pair, strict=True)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result(timeout=12))
            except PublicationError as exc:
                outcomes.append(exc)
    awards = [outcome for outcome in outcomes if isinstance(outcome, dict)]
    assert len(awards) == 1
    assert awards[0]["status"] == "confirmed"
    loser, = [outcome for outcome in outcomes if isinstance(outcome, PublicationError)]
    assert loser.detail["code"] == "already_taken"
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM shift_assignments WHERE tenant_id = %s", (tenant,)).fetchone() == (1,)
        assert conn.execute(
            "SELECT count(*), max(version) FROM schedule_versions WHERE tenant_id = %s AND schedule_id = %s",
            (tenant, schedule),
        ).fetchone() == (1, 2)


# spec: F75.ac3
def test_approval_rejects_revoked_employee_and_preserves_live_revision(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    request_id = uuid4()
    claim = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], request_id, None)
    assert claim["status"] == "pending"
    assert repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], request_id, None) == claim
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT version FROM schedules WHERE schedule_id = %s", (schedule,)).fetchone() == (1,)
        conn.execute("UPDATE tenant_users SET is_active = false WHERE id = %s", (claimant_pair[0],))
    with pytest.raises(PublicationError) as error:
        repo.decide_open_shift(str(tenant), str(manager), claim["id"], True)
    assert error.value.status == 403
    assert repo.decide_open_shift(str(tenant), str(manager), claim["id"], False)["status"] == "rejected"


# spec: F75.ac1 — the production gate rejects missing employee facts before writing a claim.
def test_claim_without_eligibility_data_fails_closed(market, claimant_pair):
    repo, tenant, _, manager, _, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    with pytest.raises(PublicationError) as error:
        repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    assert error.value.status in (409, 422)
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM shift_assignments WHERE tenant_id = %s", (tenant,)).fetchone() == (0,)


# spec: F19.ac9
def test_site_preflight_blocks_missing_and_uncovered_operating_hours(market):
    repo, tenant, _, manager, schedule, shift = market
    with psycopg.connect(DSN) as conn:
        week, = conn.execute(
            "UPDATE schedules SET status = 'draft' WHERE schedule_id = %s RETURNING week_start", (schedule,),
        ).fetchone()
        start, end = conn.execute("SELECT start_at, end_at FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        conn.execute("UPDATE tenants SET jurisdiction = 'NYC' WHERE id = %s", (tenant,))
        conn.execute("""
            INSERT INTO labor_rules
                (tenant_id, rule_id, jurisdiction, enforcement, metric, operator, value_num, unit,
                 effective_from, verification_status)
            VALUES (%s, 'NYC-FPC-COVERAGE', 'NYC', 'HARD', 'supervising_certified_staff_on_site',
                    '>=', 1, 'HEADCOUNT', %s, 'VERIFIED')
        """, (tenant, week))

    absent = repo.check_schedule_publication(str(tenant), schedule)
    assert not absent["can_publish"]
    assert any(issue["group"] == "supervision_incomplete" for issue in absent["issues"])
    with psycopg.connect(DSN) as conn:
        for day in (week + timedelta(days=i) for i in range(7)):
            conn.execute("""
                INSERT INTO store_supervision_operating_days (tenant_id, location_id, local_day, operating, source_ref)
                VALUES (%s, 17, %s, '{}'::tstzmultirange, 'synthetic review')
            """, (tenant, day))
    assert repo.check_schedule_publication(str(tenant), schedule)["can_publish"]
    with psycopg.connect(DSN) as conn:
        conn.execute("""
            UPDATE store_supervision_operating_days
            SET operating = tstzmultirange(tstzrange(%s, %s, '[)'))
            WHERE tenant_id = %s AND local_day = %s
        """, (start, end, tenant, start.date()))
    uncovered = repo.check_schedule_publication(str(tenant), schedule)
    assert not uncovered["can_publish"]
    assert any(issue["group"] == "supervision_gap" for issue in uncovered["issues"])
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,11)", (tenant, shift))
        conn.execute("""
            UPDATE employees SET dob='1990-01-01', hourly_rate=25, is_enrolled=false, food_protection_cert=true
            WHERE tenant_id=%s AND employee_id=11
        """, (tenant,))
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                value_num, unit, effective_from, verification_status)
            VALUES (%s,'TEST-RATE','US-FED','HARD','rate','>=',20,'USD','2020-01-01','VERIFIED')
        """, (tenant,))
    legacy_flag = repo.check_schedule_publication(str(tenant), schedule)
    assert any(issue["group"] == "supervision_gap" for issue in legacy_flag["issues"])
    with psycopg.connect(DSN) as conn:
        credential, = conn.execute("""
            INSERT INTO employee_credentials (tenant_id, employee_id, credential_type, valid_from)
            VALUES (%s,11,'food_protection','0001-01-01') RETURNING id
        """, (tenant,)).fetchone()
        conn.execute("""
            INSERT INTO store_supervision_duty (tenant_id, location_id, local_day, employee_id,
                                               credential_id, on_duty, source_ref)
            VALUES (%s,17,%s,11,%s,tstzmultirange(tstzrange(%s,%s,'[)')),'synthetic reviewed duty')
        """, (tenant, start.date(), credential, start, end))
    # Migration 0036 creates an undated credential for each old roster flag.
    backfilled = repo.check_schedule_publication(str(tenant), schedule)
    assert any(issue["group"] == "supervision_gap" for issue in backfilled["issues"])
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE employee_credentials SET valid_from='2020-01-01', document_reference=%s WHERE id=%s",
                     ("reviewed-credential-fixture", credential))
    complete = repo.check_schedule_publication(str(tenant), schedule)
    assert complete["can_publish"], complete["issues"]
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE labor_rules SET operator='<=' WHERE tenant_id=%s AND rule_id='NYC-FPC-COVERAGE'",
                     (tenant,))
    malformed = repo.check_schedule_publication(str(tenant), schedule)
    assert any(issue["group"] == "supervision_incomplete" for issue in malformed["issues"])
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE labor_rules SET operator='>=' WHERE tenant_id=%s AND rule_id='NYC-FPC-COVERAGE'",
                     (tenant,))
        conn.execute("UPDATE employee_credentials SET valid_to=%s WHERE id=%s", (start.date(), credential))
    expired = repo.check_schedule_publication(str(tenant), schedule)
    assert any(issue["group"] == "supervision_gap" for issue in expired["issues"])
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE employee_credentials SET valid_to=NULL WHERE id=%s", (credential,))
    published = repo.publish_schedule(str(tenant), str(manager), schedule)
    with psycopg.connect(DSN) as conn:
        evidence, = conn.execute("""
            SELECT after FROM audit_log WHERE tenant_id=%s AND target_id=%s
              AND action='supervision.planned_validation'
        """, (tenant, schedule)).fetchone()
    assert evidence["schedule_version"] == published["version"]
    assert evidence["rule_id"] == "NYC-FPC-COVERAGE"
    assert evidence["rule_versions"] == [{"from": week.isoformat(), "to": None, "minimum": 1}]
    assert [day["day"] for day in evidence["days"]] == [(week + timedelta(days=i)).isoformat() for i in range(7)]
    assert all(day["revision"] == 1 for day in evidence["days"])


def _seed_claim_policy(market):
    repo, tenant, _, manager, schedule, shift = market
    with psycopg.connect(DSN) as conn:
        day, = conn.execute("SELECT start_at::date FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        week, = conn.execute("SELECT week_start FROM schedules WHERE schedule_id = %s", (schedule,)).fetchone()
        conn.execute("""
            UPDATE employees SET role='Barista', skill_level=3, dob='1990-01-01', hourly_rate=25,
                                 home_location_id=17, is_enrolled=false
            WHERE tenant_id=%s AND employee_id=11
        """, (tenant,))
        conn.execute("UPDATE stores SET max_staff_on_floor=4, stations=4 WHERE tenant_id=%s", (tenant,))
        conn.execute("""
            INSERT INTO store_hours (tenant_id, location_id, day_of_week, open_time, close_time)
            VALUES (%s,17,%s,'12:00','14:00')
        """, (tenant, day.strftime("%A")))
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                value_num, unit, effective_from, verification_status)
            VALUES (%s,'TEST-RATE','US-FED','HARD','rate','>=',20,'USD','2020-01-01','VERIFIED')
        """, (tenant,))
        conn.execute("""
            INSERT INTO shift_rules (tenant_id, rule_id, value, unit, basis)
            VALUES (%s,'SR-MIN-REST','11','HOURS','POLICY')
        """, (tenant,))
        for rule_id, value, unit in (
            ("COV-MIN-CREW", "1", "HEADCOUNT"), ("COV-FPC", "0", "HEADCOUNT"), ("COV-PEAK-SKILL", "0", "HEADCOUNT"),
            ("COV-KEYHOLDER-OPEN", "0", "HEADCOUNT"), ("COV-KEYHOLDER-CLOSE", "0", "HEADCOUNT"),
            ("COV-BREAK-RELIEF", None, "FLAG"),
        ):
            conn.execute("""
                INSERT INTO coverage_rules (tenant_id, rule_id, value, unit, basis)
                VALUES (%s,%s,%s,%s,'POLICY')
            """, (tenant, rule_id, value, unit))
    return week


# spec: F75.ac1 — preview and approval use the same scoped scheduling policy.
# spec: F75.ac3 — a successful submission remains pending until approved.
# spec: F75.ac4 — confirmation versions the schedule and notifies the employee.
def test_real_approval_policy_publishes_the_assignment(market, claimant_pair):
    repo, tenant, _, manager, schedule, shift = market
    week = _seed_claim_policy(market)
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode="approval"))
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
    management = {"Authorization": "Bearer manager"}
    with TestClient(app) as client:
        path = f"/me/open-shifts/{opening['id']}"
        preview = client.get(f"{path}/preview", headers=staff)
        assert preview.status_code == 200, preview.text
        assert preview.json()["premiums"] == [] and preview.json()["quote"] is None
        pending = client.post(f"{path}/claim", json={"request_id": str(uuid4())}, headers=staff)
        assert pending.status_code == 200, pending.text
        claim_id = pending.json()["id"]
        assert repo.fetch_open_shifts(str(tenant), 12) == []
        personal = client.get("/me/open-shift-claims", headers=staff)
        assert personal.status_code == 200 and personal.json()["claims"][0]["id"] == claim_id
        assert personal.json()["claims"][0]["week_start"] == week.isoformat()
        assert not repo.fetch_own_open_shift_claims(str(tenant), str(claimant_pair[1]), 12)
        queue = client.get("/schedule/open-shift-claims", headers=management)
        assert queue.json()["claims"][0]["id"] == claim_id
        decision = f"/schedule/open-shift-claims/{claim_id}/decision"
        assert client.post(decision, json={"approve": True}, headers=staff).status_code == 403
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE employees SET role='Register' WHERE tenant_id=%s AND employee_id=11", (tenant,))
        denied = client.post(decision, json={"approve": True}, headers=management)
        assert denied.status_code == 422 and denied.json()["detail"]["code"] == "staff_eligibility"
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT version FROM schedules WHERE schedule_id=%s", (schedule,)).fetchone() == (1,)
            conn.execute("UPDATE employees SET role='Barista' WHERE tenant_id=%s AND employee_id=11", (tenant,))
        confirmed = client.post(decision, json={"approve": True}, headers=management)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["confirmed_version"] == 2
        assert client.post(decision, json={"approve": True}, headers=management).json() == confirmed.json()
        assert client.get("/schedule/open-shift-claims", headers=management).json()["claims"] == []
        notices = client.get("/me/notifications", headers=staff).json()["notifications"]
        notice, = [item for item in notices if item["schedule_id"] == str(schedule)]
        assert notice["version"] == 2 and notice["read_at"] is None
        read_path = f"/me/notifications/{notice['id']}/read"
        assert client.post(read_path, headers=staff).status_code == 200
        assert client.get("/me/notifications", headers=staff).json()["notifications"][0]["read_at"]
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT employee_id FROM shift_assignments WHERE shift_id=%s", (shift,)).fetchall() == [(11,)]
        assert conn.execute(
            "SELECT count(*) FROM schedule_notifications WHERE schedule_id=%s AND version=2", (schedule,),
        ).fetchone() == (1,)


# spec: F75.ac3 — a client cannot extend a server-issued premium quote or skip acknowledgement.
def test_signed_premium_quote(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, _, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [("TEST-PREMIUM", "15.00")])
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-test-key" * 4)
    args = str(tenant), str(claimant_pair[0]), 11, opening["id"]
    quote = repo.preview_open_shift(*args)["quote"]
    deadline, sig = quote.split(".")
    for invalid in (None, f"{int(deadline)-1}.{sig}"):
        with pytest.raises(PublicationError) as error:
            repo.claim_open_shift(*args, uuid4(), invalid)
        assert error.value.detail["code"] == "new_quote_required"
    assert repo.claim_open_shift(*args, uuid4(), quote)["status"] == "confirmed"


# spec: F75.ac2
# spec: F75.ac4 — a failure after publication writes rolls back all business effects.
def test_claim_commit_failure_is_atomic(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    persist = open_shift_claims.write_publication

    def fail_after_write(*args):
        persist(*args)
        raise RuntimeError("synthetic post-publication failure")

    args = str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None
    with monkeypatch.context() as patches:
        patches.setattr(open_shift_claims, "write_publication", fail_after_write)
        with pytest.raises(RuntimeError, match="synthetic post-publication"):
            repo.claim_open_shift(*args)
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM open_shift_claims WHERE posting_id=%s", (opening["id"],)).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM shift_assignments WHERE shift_id=%s", (shift,)).fetchone() == (0,)
        assert conn.execute("SELECT version FROM schedules WHERE schedule_id=%s", (schedule,)).fetchone() == (1,)
    assert repo.claim_open_shift(*args)["status"] == "confirmed"


# spec: F75.ac2 — a serialization failure retries the entire mutation once.
def test_claim_retries_serialization_failure(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, _, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    persist = open_shift_claims.write_publication

    def fail_once(*args):
        persist(*args)
        if wrapped.call_count == 1:
            raise psycopg.errors.SerializationFailure("synthetic retry")

    wrapped = Mock(side_effect=fail_once)
    monkeypatch.setattr(open_shift_claims, "write_publication", wrapped)
    award = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    assert award["status"] == "confirmed" and award["confirmed_version"] == 2
    assert wrapped.call_count == 2


# spec: F75.ac3 — a signed premium quote cannot advertise an expiry past the shift-start cutoff.
def test_premium_quote_expiry_capped_at_shift_start(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [("TEST-PREMIUM", "15.00")])
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-test-key" * 4)
    with psycopg.connect(DSN) as conn:
        start, = conn.execute(
            "SELECT date_trunc('second',clock_timestamp()) + interval '90 seconds'",
        ).fetchone()
        day = start.astimezone(UTC).date()
        conn.execute("UPDATE schedules SET week_start=%s WHERE schedule_id=%s",
                     (day - timedelta(days=day.weekday()), schedule))
        conn.execute("UPDATE shifts SET start_at=%s,end_at=%s WHERE shift_id=%s",
                     (start, start + timedelta(hours=2), shift))
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    preview = repo.preview_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"])
    assert preview["quote"]
    deadline = int(preview["quote"].split(".")[0])
    # The displayed expiry and the signed deadline agree, and neither outlasts the shift start.
    assert preview["expires_at"] == deadline
    assert deadline == int(start.timestamp())


# spec: F75.ac3 — repricing a pending claim cannot advertise an expiry past the reservation cutoff.
def test_repriced_quote_expiry_capped_at_reservation(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, _, shift = market
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [("TEST-PREMIUM", "15.00")])
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-test-key" * 4)
    monkeypatch.setenv("OPEN_SHIFT_RESERVATION_SECONDS", "120")
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    args = str(tenant), str(claimant_pair[0]), 11, opening["id"]
    quote = repo.preview_open_shift(*args)["quote"]
    claim = repo.claim_open_shift(*args, uuid4(), quote)
    assert claim["status"] == "pending"
    reserved = claim["expires_at"]
    repriced = repo.review_open_shift_quote(str(tenant), str(claimant_pair[0]), 11, claim["id"], None)
    assert repriced["quote"]
    deadline = int(repriced["quote"].split(".")[0])
    # The re-quote expires no later than the reservation it belongs to (sooner than the 300s window).
    assert repriced["expires_at"] == deadline
    assert deadline == int(reserved.timestamp())


# spec: F75.ac3 — expiry releases the reservation without allowing late decisions.
def test_expired_reservation_cannot_transition_and_releases_opening(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, _, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    first = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE open_shift_claims SET expires_at=clock_timestamp() WHERE id=%s", (first["id"],))
    for approve in (True, False):
        with pytest.raises(PublicationError) as result:
            repo.decide_open_shift(str(tenant), str(manager), first["id"], approve)
        assert result.value.detail["code"] == "expired"
    assert repo.fetch_own_open_shift_claims(str(tenant), str(claimant_pair[0]), 11)[0]["status"] == "expired"
    second = repo.claim_open_shift(str(tenant), str(claimant_pair[1]), 12, opening["id"], uuid4(), None)
    assert second["id"] != first["id"] and second["status"] == "pending"
    expired_notice, = repo.fetch_own_open_shift_notices(str(tenant), str(claimant_pair[0]), 11)
    assert expired_notice["id"] == first["id"] and expired_notice["outcome"] == "expired"


# spec: F75.ac3 — an approval held past the shift-start cutoff fails while the reservation is still live.
def test_approval_past_shift_start_cutoff_is_blocked(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, _, shift = market
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    # A week-long reservation guarantees that expiry is not the cause of the refusal.
    monkeypatch.setenv("OPEN_SHIFT_RESERVATION_SECONDS", "604800")
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    claim = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    assert claim["status"] == "pending" and claim["expires_at"] > datetime.now(UTC) + timedelta(days=6)
    with psycopg.connect(DSN) as conn:
        # The shift start moves into the past; the reservation itself remains far in the future.
        past, = conn.execute("SELECT clock_timestamp() - interval '1 minute'").fetchone()
        conn.execute("UPDATE shifts SET start_at=%s, end_at=%s WHERE shift_id=%s",
                     (past, past + timedelta(hours=2), shift))
    with pytest.raises(PublicationError) as error:
        repo.decide_open_shift(str(tenant), str(manager), claim["id"], True)
    assert error.value.status == 409
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT status FROM open_shift_claims WHERE id=%s", (claim["id"],)).fetchone() == ("pending",)
        assert conn.execute("SELECT count(*) FROM shift_assignments WHERE shift_id=%s", (shift,)).fetchone() == (0,)


# spec: F75.ac3 — preview re-reads the clock after eligibility so a quote is never signed
# once the database-time shift cutoff is crossed during eligibility evaluation.
def test_preview_crossing_shift_start_cutoff_is_refused(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, _, manager, schedule, shift = market
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-test-key" * 4)
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    with psycopg.connect(DSN) as conn:
        # Shrink the cutoff to a few seconds out, on a matching workweek, so eligibility can cross it.
        start, = conn.execute("SELECT clock_timestamp() + interval '2 seconds'").fetchone()
        day = start.astimezone(UTC).date()
        conn.execute("UPDATE schedules SET week_start=%s WHERE schedule_id=%s",
                     (day - timedelta(days=day.weekday()), schedule))
        conn.execute("UPDATE shifts SET start_at=%s, end_at=%s WHERE shift_id=%s",
                     (start, start + timedelta(hours=2), shift))

    def crossing_eligible(conn, tenant_id, target, existing, row, now, entitlements=None):
        # Advance the real database clock past the shift-start cutoff while "evaluating".
        current, = conn.execute("SELECT clock_timestamp()").fetchone()
        gap = (target["start_at"] - current).total_seconds()
        if gap > 0:
            conn.execute("SELECT pg_sleep(%s)", (gap + 0.25,))
        return [("TEST-PREMIUM", "15.00")]

    monkeypatch.setattr(open_shift_claims, "eligible", crossing_eligible)
    # The pre-eligibility clock is still before the cutoff; the fresh post-eligibility clock is not.
    with pytest.raises(PublicationError) as error:
        repo.preview_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"])
    assert error.value.status == 409


# spec: F75.ac1 — quote the incremental weekly overtime when a worker already has published hours.
def test_weekly_premium_preview_prices_only_increment_from_another_store(market, claimant_pair, monkeypatch):
    repo, tenant, _, manager, _, shift = market
    week = _seed_claim_policy(market)
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-key-for-the-cs079-premium-fixture")
    with psycopg.connect(DSN) as conn:
        start, = conn.execute("SELECT start_at FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        existing = start + timedelta(days=1 if start.date() == week else -1)
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,18)", (tenant,))
        schedule, = conn.execute("""
            INSERT INTO schedules (tenant_id, location_id, week_start, status)
            VALUES (%s,18,%s,'published') RETURNING schedule_id
        """, (tenant, week)).fetchone()
        existing_id, = conn.execute("""
            INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
            VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id
        """, (tenant, schedule, existing, existing + timedelta(hours=2))).fetchone()
        conn.execute("""
            INSERT INTO shift_assignments (tenant_id,shift_id,employee_id)
            VALUES (%s,%s,11)
        """, (tenant, existing_id))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                value_num, unit, effective_from, verification_status, consequence)
            VALUES (%s,'TEST-OT','US-FED','PAY_ONLY','hours_per_week','TRIGGER_WHEN_GT',
                    1,'MULTIPLIER','2020-01-01','VERIFIED','Pay 1.5x')
        """, (tenant,))
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1))
    employee = str(claimant_pair[0])
    preview = repo.preview_open_shift(str(tenant), employee, 11, opening["id"])
    assert preview["premiums"] == [("TEST-OT", "25.00")]
    assert preview["quote"]
    claim = repo.claim_open_shift(str(tenant), employee, 11, opening["id"], uuid4(), preview["quote"])
    assert claim["status"] == "confirmed"


# spec: F19.ac9 — a reviewed, tenant-scoped import feeds the same exact requirements to the solver.
def test_reviewed_operating_input_reaches_scoped_solver(market):
    from types import SimpleNamespace

    from agents.scheduler.inputs import MissingInputError, _load_supervision
    from compliance import site_supervision
    from data_access.session import tenant_session

    repo, tenant, foreign, _, schedule, shift = market
    with psycopg.connect(DSN) as conn:
        start, end = conn.execute("SELECT start_at, end_at FROM shifts WHERE shift_id = %s", (shift,)).fetchone()
        day = start.date()
        conn.execute("UPDATE tenants SET jurisdiction='NYC' WHERE id=%s", (tenant,))
        conn.execute("UPDATE schedules SET status='draft' WHERE schedule_id=%s", (schedule,))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
               value_num, unit, effective_from, verification_status)
            VALUES (%s,'NYC-FPC-COVERAGE','NYC','HARD','supervising_certified_staff_on_site','>=',
                    1,'HEADCOUNT',%s,'VERIFIED')
        """, (tenant, day))
        credential, = conn.execute("""
            INSERT INTO employee_credentials (tenant_id, employee_id, credential_type, valid_from, document_reference)
            VALUES (%s,11,'food_protection',%s,'reviewed-credential-fixture') RETURNING id
        """, (tenant, day)).fetchone()

    locations = (SimpleNamespace(location_id=17),)
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        with pytest.raises(MissingInputError, match="NYC-FPC-COVERAGE"):
            _load_supervision(conn, locations, (day, day))
    batch = {"day": day.isoformat(), "operating": [{"start": start.isoformat(), "end": end.isoformat()}],
             "duty": [{"employee_id": 11, "credential_id": str(credential),
                       "intervals": [{"start": start.isoformat(), "end": end.isoformat()}]}],
             "source_ref": "test-review-1", "expected_revision": 0}
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        assert site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(batch)) == 1
        assert site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(batch)) == 1
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        requirements, _zone = _load_supervision(conn, locations, (day, day))
        assert requirements[0].duty[0].employee_id == 11
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(batch))
    with tenant_session(DSN, role="supervision_ops", tenant_id=foreign) as conn:
        assert conn.execute("SELECT location_id FROM store_supervision_operating_days").fetchall() == []
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(batch))
    with psycopg.connect(DSN) as conn:
        assert conn.execute("""
            SELECT count(*) FROM audit_log WHERE tenant_id=%s AND action='supervision.reviewed'
        """, (tenant,)).fetchone() == (1,)
    assert any(issue["group"] == "supervision_gap" for issue in repo.check_schedule_publication(str(tenant), schedule)["issues"])
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,18)", (tenant,))
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        competing = site_supervision.ReviewedDay.model_validate(batch | {"source_ref": "test-other-store"})
        assert site_supervision.record_reviewed_day(conn, 18, competing) == 1
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        conflicted, _zone = _load_supervision(conn, locations, (day, day))
        assert conflicted[0].duty == ()
    correction = batch | {"operating": [], "duty": [], "source_ref": "test-review-2", "expected_revision": 1}
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        assert site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(correction)) == 2
        with pytest.raises(ValueError, match="current revision"):
            site_supervision.record_reviewed_day(conn, 17, site_supervision.ReviewedDay.model_validate(batch))
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        corrected, _zone = _load_supervision(conn, locations, (day, day))
        assert corrected[0].operating == corrected[0].duty == ()


# spec: F75.ac8 — a manager posts real checkpoint origins once and a stale crew is refused.
def test_manager_posts_distinct_solver_origins_from_matching_published_crew(market):
    from hashlib import sha256

    from psycopg.types.json import Jsonb

    repo, tenant, foreign, manager, schedule, shift = market
    run = uuid4()
    origins = [sha256(f"test-{position}".encode()).hexdigest() for position in (1, 2)]
    with psycopg.connect(DSN) as conn:
        start, = conn.execute("SELECT start_at FROM shifts WHERE shift_id=%s", (shift,)).fetchone()
        candidates = [
            {"origin": origin, "location_id": 17, "day": start.date().isoformat(),
             "role": "Barista", "start_hour": "12", "end_hour": "14", "station_id": None}
            for origin in origins
        ]
        solved = {"run_id": str(run), "status": "draft", "schedule": {"shifts": [], "vacancies": candidates}}
        checkpoint = {"version": 1, "workflow": "schedule-draft", "stage": "done", "state": {"result": solved}}
        conn.execute("""
            INSERT INTO schedule_draft_runs (tenant_id,id,issuer,subject,request_hash,stage,lease_until)
            VALUES (%s,%s,'scheduler','fixture',%s,'done',statement_timestamp())
        """, (tenant, run, "0" * 64))
        conn.execute("""
            INSERT INTO langgraph_checkpoints (tenant_id,agent_id,checkpoint) VALUES (%s,%s,%s)
        """, (tenant, run, Jsonb(checkpoint)))
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "manager": Principal(str(tenant), str(manager), "manager"),
        "foreign": Principal(str(foreign), str(uuid4()), "manager"),
    }.__getitem__
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    url = f"/schedule/{schedule}/solver-open-shifts"
    payload = {"run_id": str(run), "origin": origins[0], "expected_version": 1}
    manager_headers = {"Authorization": "Bearer manager"}
    with TestClient(app) as client:
        assert client.post(url, json=payload, headers={"Authorization": "Bearer foreign"}).status_code == 404
        posted = client.post(url, json=payload, headers=manager_headers)
        assert posted.status_code == 200, posted.text
        assert client.post(url, json=payload, headers=manager_headers).json() == posted.json()
        distinct = client.post(url, json=payload | {"origin": origins[1]}, headers=manager_headers)
        assert distinct.status_code == 200
        assert distinct.json()["shift_id"] != posted.json()["shift_id"]
        with psycopg.connect(DSN) as conn:
            conn.execute("INSERT INTO shift_assignments (tenant_id,shift_id,employee_id) VALUES (%s,%s,11)",
                         (tenant, shift))
        assert client.post(url, json=payload, headers=manager_headers).status_code == 409
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM open_shift_postings WHERE tenant_id=%s", (tenant,)).fetchone() == (2,)

# spec: F75.ac2 — concurrent claims by one person cannot double-book overlapping stores.
def test_overlapping_claims_by_one_employee_serialize_across_stores(market, claimant_pair):
    repo, tenant, _, manager, _, shift = market
    week = _seed_claim_policy(market)
    with psycopg.connect(DSN) as conn:
        start, end = conn.execute("SELECT start_at,end_at FROM shifts WHERE shift_id=%s", (shift,)).fetchone()
        conn.execute("UPDATE employees SET cross_location_eligible=true WHERE tenant_id=%s AND employee_id=11",
                     (tenant,))
        conn.execute("""
            INSERT INTO stores (tenant_id,location_id,max_staff_on_floor,stations)
            VALUES (%s,18,4,4)
        """, (tenant,))
        conn.execute("""
            INSERT INTO store_hours (tenant_id,location_id,day_of_week,open_time,close_time)
            SELECT tenant_id,18,day_of_week,open_time,close_time
            FROM store_hours WHERE tenant_id=%s AND location_id=17
        """, (tenant,))
        other_schedule, = conn.execute("""
            INSERT INTO schedules (tenant_id,location_id,week_start,status)
            VALUES (%s,18,%s,'published') RETURNING schedule_id
        """, (tenant, week)).fetchone()
        other_shift, = conn.execute("""
            INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
            VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id
        """, (tenant, other_schedule, start, end)).fetchone()
    openings = [repo.post_open_shift(str(tenant), str(manager), candidate, OpenShiftPost(expected_version=1))
                for candidate in (shift, other_shift)]
    start_together = Barrier(2)

    def claim(opening):
        start_together.wait(timeout=5)
        try:
            result = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
            return result["status"]
        except PublicationError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as workers:
        calls = [workers.submit(claim, opening) for opening in openings]
        assert sorted(call.result(timeout=12) for call in calls) == ["confirmed", "rest_or_overlap"]
    with psycopg.connect(DSN) as conn:
        assert conn.execute("""
            SELECT count(*) FROM shift_assignments WHERE tenant_id=%s AND employee_id=11
        """, (tenant,)).fetchone() == (1,)


# spec: F75.ac3 — repricing a pending claim preserves the reservation and needs the claimant's acknowledgement.
def test_pending_claim_can_accept_new_quote_without_releasing_reservation(market, claimant_pair, monkeypatch):
    repo, tenant, _, manager, _, shift = market
    _seed_claim_policy(market)
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", "synthetic-key-for-the-cs079-premium-fixture")
    with psycopg.connect(DSN) as conn:
        conn.execute("""
            INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,
                value_num,unit,effective_from,verification_status,consequence)
            VALUES (%s,'TEST-OT','US-FED','PAY_ONLY','hours_per_week','TRIGGER_WHEN_GT',
                1,'MULTIPLIER','2020-01-01','VERIFIED','Pay 1.5x')
        """, (tenant,))
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=1, mode="approval"))
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "manager": Principal(str(tenant), str(manager), "manager"),
        "employee": Principal(str(tenant), str(claimant_pair[0]), "staff", employee_id=11),
        "other": Principal(str(tenant), str(claimant_pair[1]), "staff", employee_id=12),
    }.__getitem__
    app = create_app(
        auth, schedule_database=repo, fetch_stores=Mock(), fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
        onboarding_service=Mock(spec=OnboardingService),
    )
    staff = {"Authorization": "Bearer employee"}
    management = {"Authorization": "Bearer manager"}
    with TestClient(app) as client:
        path = f"/me/open-shifts/{opening['id']}"
        price = client.get(f"{path}/preview", headers=staff).json()
        original = {"request_id": str(uuid4()), "quote": price["quote"]}
        claim = client.post(f"{path}/claim", headers=staff, json=original).json()
        decision = f"/schedule/open-shift-claims/{claim['id']}/decision"
        refresh = f"/me/open-shift-claims/{claim['id']}/quote"
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE employees SET hourly_rate=30 WHERE tenant_id=%s AND employee_id=11", (tenant,))
        assert client.post(decision, headers=management, json={"approve": True}).json()["detail"]["code"] == "new_quote_required"
        assert client.get(refresh, headers={"Authorization": "Bearer other"}).status_code == 404
        assert client.patch(refresh, headers=staff, json={"quote": original["quote"]}).status_code == 409
        quoted = client.get(refresh, headers=staff)
        assert quoted.status_code == 200, quoted.text
        assert quoted.json()["premiums"] == [["TEST-OT", "15.00"]]
        update = client.patch(refresh, headers=staff, json={"quote": quoted.json()["quote"]})
        assert update.status_code == 200, update.text
        assert update.json() == claim
        assert client.patch(refresh, headers=staff, json={"quote": quoted.json()["quote"]}).json() == claim
        assert client.post(f"{path}/claim", headers=staff, json=original).json() == claim
        confirmed = client.post(decision, headers=management, json={"approve": True})
        assert confirmed.json()["status"] == "confirmed"
        assert client.get(refresh, headers=staff).status_code == 409
    with psycopg.connect(DSN) as conn:
        event, = conn.execute("""
            SELECT actor_id FROM audit_log WHERE tenant_id=%s AND target_id=%s
              AND action='open_shift.quote_acknowledged'
        """, (tenant, claim["id"])).fetchone()
    assert event == claimant_pair[0]


# spec: F75.ac3 — a rejection creates one durable, private inbox item.
def test_rejected_claim_creates_one_employee_notification(market, claimant_pair, monkeypatch):
    from api import open_shift_claims

    repo, tenant, foreign, manager, _, shift = market
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    claim = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    for _ in range(2):
        assert repo.decide_open_shift(str(tenant), str(manager), claim["id"], False)["status"] == "rejected"
    with repo._publication_session("app_rw", str(tenant)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("INSERT INTO open_shift_outcome_notifications (tenant_id,claim_id,outcome) VALUES (%s,%s,'rejected')",
                         (tenant, claim["id"]))
    with psycopg.connect(DSN) as conn:
        foreign_actor, = conn.execute("""
            INSERT INTO tenant_users (tenant_id,email,password_hash,role,employee_id)
            VALUES (%s,'staff-fixture@example.test','fixture','staff',11) RETURNING id
        """, (foreign,)).fetchone()
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.side_effect = {
        "employee": Principal(str(tenant), str(claimant_pair[0]), "staff", employee_id=11),
        "peer": Principal(str(tenant), str(claimant_pair[1]), "staff", employee_id=12),
        "foreign": Principal(str(foreign), str(foreign_actor), "staff", employee_id=11),
    }.__getitem__
    fresh = db.GatewayDatabase()
    try:
        app = create_app(
            auth, schedule_database=fresh, fetch_stores=Mock(), fetch_employee_profile=Mock(),
            fetch_employee_schedule=Mock(), availability_database=Mock(spec=db.GatewayDatabase),
            onboarding_service=Mock(spec=OnboardingService),
        )
        staff = {"Authorization": "Bearer employee"}
        with TestClient(app) as client:
            inbox = "/me/open-shift-notifications"
            fetched = client.get(inbox, headers=staff)
            assert fetched.status_code == 200, fetched.text
            notice, = fetched.json()["notifications"]
            assert notice["id"] == str(claim["id"]) and notice["outcome"] == "rejected" and notice["read_at"] is None
            read = f"{inbox}/{notice['id']}/read"
            peer = {"Authorization": "Bearer peer"}
            assert client.get(inbox, headers=peer).json()["notifications"] == []
            assert client.post(read, headers=peer).status_code == 404
            assert client.post(read, headers={"Authorization": "Bearer foreign"}).status_code == 404
            acknowledged = client.post(read, headers=staff).json()
            assert acknowledged["read_at"]
            assert client.post(read, headers=staff).json() == acknowledged
    finally:
        fresh.close()


# spec: F19.ac9 — preview is coherent while publication rechecks a newly committed supervision revision.
def test_preflight_uses_one_snapshot_across_supervision_correction(market, monkeypatch):
    from api import schedule_publish
    from compliance.site_supervision import ReviewedDay, record_reviewed_day
    from data_access.session import tenant_session

    repo, tenant, _, manager, schedule, shift = market
    with psycopg.connect(DSN) as conn:
        week, = conn.execute("""
            UPDATE schedules SET status='draft' WHERE schedule_id=%s RETURNING week_start
        """, (schedule,)).fetchone()
        start, end = conn.execute("SELECT start_at,end_at FROM shifts WHERE shift_id=%s", (shift,)).fetchone()
        conn.execute("UPDATE tenants SET jurisdiction='NYC' WHERE id=%s", (tenant,))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,value_num,unit,
                                     effective_from,verification_status)
            VALUES (%s,'NYC-FPC-COVERAGE','NYC','HARD','supervising_certified_staff_on_site','>=',1,'HEADCOUNT',%s,'VERIFIED')
        """, (tenant, week))
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        for offset in range(7):
            record_reviewed_day(conn, 17, ReviewedDay(
                day=week + timedelta(days=offset), operating=[], duty=[],
                source_ref=f"closed-fixture-{offset}", expected_revision=0,
            ))
    peeked = Event()
    corrected = Event()
    assignments = schedule_publish._assignments

    def pause_preview(conn, key):
        rows = assignments(conn, key)
        if not peeked.is_set():
            peeked.set()
            assert corrected.wait(timeout=5)
        return rows

    monkeypatch.setattr(schedule_publish, "_assignments", pause_preview)
    with ThreadPoolExecutor(max_workers=1) as workers:
        historical = workers.submit(repo.check_schedule_publication, str(tenant), schedule)
        assert peeked.wait(timeout=5)
        try:
            with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
                record_reviewed_day(conn, 17, ReviewedDay(
                    day=start.date(), operating=[{"start": start, "end": end}], duty=[],
                    source_ref="opened-fixture", expected_revision=1,
                ))
        finally:
            corrected.set()
        assert historical.result(timeout=6)["can_publish"]
    assert not repo.check_schedule_publication(str(tenant), schedule)["can_publish"]
    with pytest.raises(PublicationError) as refused:
        repo.publish_schedule(str(tenant), str(manager), schedule)
    assert any(issue["group"] == "supervision_gap" for issue in refused.value.detail["issues"])
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schedule_versions WHERE schedule_id=%s", (schedule,)).fetchone() == (0,)

    # Hold a new correction open and prove the publisher actually waits on its lock.
    publisher_backend = Future()
    lock = schedule_publish.lock_store_week

    def observe_lock(conn, scoped_tenant, target):
        publisher_backend.set_result(conn.execute("SELECT pg_backend_pid()").fetchone()[0])
        return lock(conn, scoped_tenant, target)

    monkeypatch.setattr(schedule_publish, "lock_store_week", observe_lock)
    with ThreadPoolExecutor(max_workers=1) as workers:
        with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
            updater, = conn.execute("SELECT pg_backend_pid()").fetchone()
            assert record_reviewed_day(conn, 17, ReviewedDay(
                day=start.date(), operating=[], duty=[], source_ref="corrected-closure", expected_revision=2,
            )) == 3
            publish = workers.submit(repo.publish_schedule, str(tenant), str(manager), schedule)
            publisher = publisher_backend.result(timeout=5)
            with psycopg.connect(DSN, autocommit=True) as observer:
                deadline = monotonic() + 5
                while True:
                    blockers, = observer.execute("SELECT pg_blocking_pids(%s)", (publisher,)).fetchone()
                    if updater in blockers:
                        break
                    assert monotonic() < deadline and not publish.done()
                    Event().wait(0.02)
        assert publish.result(timeout=6)["status"] == "published"
    with psycopg.connect(DSN) as conn:
        evidence, = conn.execute("""
            SELECT after FROM audit_log WHERE target_id=%s AND action='supervision.planned_validation'
        """, (schedule,)).fetchone()
    corrected_day, = [item for item in evidence["days"] if item["day"] == start.date().isoformat()]
    assert corrected_day["revision"] == 3


# spec: F75.ac3 — expiration commits a notice independently of a new applicant and skips a locked claim.
# spec: F75.ac10 — a multi-tenant tick processes one bounded batch for each configured tenant.
def test_expiration_job_is_bounded_scoped_and_idempotent(market, claimant_pair, monkeypatch, capsys):
    from api import open_shift_claims
    from scripts import expire_open_shift_reservations

    repo, tenant, foreign, manager, schedule, shift = market
    opening = repo.post_open_shift(str(tenant), str(manager), shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    monkeypatch.setattr(open_shift_claims, "eligible", lambda *_: [])
    claim = repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)
    with psycopg.connect(DSN) as conn:
        another_shift, = conn.execute("""
            INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
            SELECT tenant_id,%s,location_id,role,start_at,end_at FROM shifts WHERE shift_id=%s
            RETURNING shift_id
        """, (schedule, shift)).fetchone()
    another = repo.post_open_shift(str(tenant), str(manager), another_shift,
                                   OpenShiftPost(expected_version=1, mode="approval"))
    following = repo.claim_open_shift(str(tenant), str(claimant_pair[1]), 12, another["id"], uuid4(), None)
    monkeypatch.setenv("DATABASE_URL", os.environ.get("DATABASE_URL_POOLED") or DSN)

    def sweep(scope):
        assert expire_open_shift_reservations.main(["--tenant-id", str(scope), "--limit", "1"]) == 0
        return capsys.readouterr().out.strip()

    assert sweep(tenant) == "Expired reservations: 0"
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE open_shift_claims SET expires_at=clock_timestamp()-interval '1 minute' WHERE id=%s",
                     (claim["id"],))
        conn.execute("UPDATE open_shift_claims SET expires_at=clock_timestamp() WHERE id=%s", (following["id"],))
    assert sweep(foreign) == "Expired reservations: 0"
    monkeypatch.setenv("OPEN_SHIFT_EXPIRY_TENANTS", f"{foreign},{tenant},{foreign}")
    assert expire_open_shift_reservations.main(["--limit", "1"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Expired reservations [{foreign}]: 0", f"Expired reservations [{tenant}]: 1",
    ]
    with psycopg.connect(DSN) as conn, conn.transaction():
        assert conn.execute("SELECT status FROM open_shift_claims WHERE id=%s FOR UPDATE",
                            (following["id"],)).fetchone() == ("pending",)
        assert sweep(tenant) == "Expired reservations: 0"
    assert sweep(tenant) == "Expired reservations: 1"
    assert sweep(tenant) == "Expired reservations: 0"
    notice, = repo.fetch_own_open_shift_notices(str(tenant), str(claimant_pair[0]), 11)
    assert notice["id"] == claim["id"] and notice["outcome"] == "expired"
    with psycopg.connect(DSN) as conn:
        assert conn.execute("""
            SELECT count(*) FROM audit_log WHERE tenant_id=%s AND target_id=%s AND action='open_shift.expired'
        """, (tenant, claim["id"])).fetchone() == (1,)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
