"""CS-079 posting through the production repository on disposable PostgreSQL."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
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


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
