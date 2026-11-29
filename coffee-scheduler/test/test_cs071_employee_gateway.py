"""Offline gateway contract for the employee identity and role boundary."""

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app, require_employee
from api.onboarding import OnboardingService
from auth.service import Principal, TenantAuthService
from data_access.session import SessionContextError, open_session_context

LOGIN = {
    "tenant_slug": "maven-demo",
    "email": "owner@maven.example",
    "password": "correct horse battery staple",
}


# spec: F71.ac6 — the employee dependency denies non-staff and unlinked staff.
@pytest.mark.parametrize(
    ("role", "employee_id", "expected"),
    [("owner", None, 403), ("manager", 42, 403), ("staff", None, 403), ("staff", 42, 200)],
)
def test_employee_dependency(role, employee_id, expected):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal("tenant", "user", role, employee_id=employee_id)
    read_profile = Mock(return_value={"first_name": "Synthetic", "last_name": "Employee", "home_location_id": 17})
    app = create_app(
        auth, fetch_stores=Mock(), fetch_employee_profile=read_profile, onboarding_service=Mock(spec=OnboardingService),
    )

    @app.get("/employee-probe")
    def employee_probe(principal: Principal = Depends(require_employee())):
        return {"employee_id": principal.employee_id}

    client = TestClient(app)
    headers = {"Authorization": "Bearer signed"}
    response = client.get("/employee-probe", headers=headers)
    assert response.status_code == expected
    if role == "staff":
        response = client.get("/me", headers=headers)
        assert response.status_code == expected
        if expected == 200:
            assert response.json()["employee_id"] == 42
            read_profile.assert_called_once_with("tenant", 42)
        else:
            read_profile.assert_not_called()
        assert client.get("/stores", headers=headers).status_code == 403
        assert client.get("/schedule?location_id=1", headers=headers).status_code == 403


# spec: F71.ac6 — mint and rotate employee claims from canonical membership.
def test_staff_login_refresh_and_me_reconcile_employee_identity():
    auth = TenantAuthService.for_contract_fixture(role="staff", employee_id=42)
    read_profile = Mock(return_value={"first_name": "Synthetic", "last_name": "Employee", "home_location_id": 17})
    app = create_app(auth, fetch_stores=Mock(), fetch_employee_profile=read_profile)
    client = TestClient(app)
    response = client.post("/auth/login", json=LOGIN)
    assert response.status_code == 200, response.text
    issued = response.json()
    token = issued["access_token"]
    assert auth._tokens.validate_access_token(token)["employee_id"] == 42
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/me", headers=headers)
    assert me.status_code == 200, me.text
    assert (me.json()["role"], me.json()["employee_id"], me.json()["first_name"]) == ("staff", 42, "Synthetic")
    read_profile.assert_called_once_with(me.json()["tenant_id"], 42)

    previous = auth._repo.get_tenant_user_by_email(LOGIN["tenant_slug"], LOGIN["email"])
    auth._repo.add_user(replace(previous, employee_id=43))
    assert client.get("/me", headers=headers).status_code == 401
    read_profile.assert_called_once()
    refreshed = client.post("/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    assert auth._tokens.validate_access_token(refreshed.json()["access_token"])["employee_id"] == 43

    legacy_token = auth._tokens.issue_access_token(
        sub=previous.id, user_id=previous.id, tenant_id=previous.tenant_id, role="staff",
    )
    assert client.get("/me", headers={"Authorization": f"Bearer {legacy_token}"}).status_code == 403
    read_profile.assert_called_once()


# spec: F71.ac6 — unlinked and inactive employee logins cannot mint credentials.
@pytest.mark.parametrize(("employee_id", "active"), [(None, True), (42, False)])
def test_disabled_or_unlinked_staff_login(employee_id, active):
    auth = TenantAuthService.for_contract_fixture(role="staff", employee_id=employee_id, user_is_active=active)
    app = create_app(auth, fetch_stores=Mock(), fetch_employee_profile=Mock())
    response = TestClient(app).post("/auth/login", json=LOGIN)
    assert response.status_code == 401


# spec: F71.ac3 — incomplete or malformed employee scopes fail before touching a connection.
@pytest.mark.parametrize("employee_id", [None, True, "42", 2**31])
def test_session_rejects_invalid_employee_id(employee_id):
    conn = Mock(autocommit=False)
    with pytest.raises(SessionContextError, match="employee_id"):
        open_session_context(
            conn, role="app_employee", tenant_id="00000000-0000-0000-0000-000000000001", employee_id=employee_id,
        )
    conn.execute.assert_not_called()


# spec: F71.ac3 — the employee GUC is transaction-local and only set by the employee role.
@pytest.mark.parametrize(("role", "employee_id"), [("app_employee", 42), ("app_rw", None)])
def test_session_sets_only_the_authorized_context(role, employee_id):
    tenant = "00000000-0000-0000-0000-000000000001"
    conn = Mock(autocommit=False)
    conn.execute.return_value.fetchone.return_value = (role,)
    open_session_context(conn, role=role, tenant_id=tenant, employee_id=employee_id)
    expected = [
        call(f"SET LOCAL ROLE {role}"),
        call("SELECT current_user"),
        call("SELECT set_config('app.tenant_id', %s, true)", (tenant,)),
    ]
    if role == "app_employee":
        expected.append(call("SELECT set_config('app.employee_id', %s, true)", ("42",)))
    assert conn.execute.call_args_list == expected


# spec: F71.ac3 — a manager session cannot accept an employee scope.
def test_manager_session_rejects_employee_id():
    conn = Mock(autocommit=False)
    with pytest.raises(SessionContextError, match="employee_id"):
        open_session_context(
            conn, role="app_rw", tenant_id="00000000-0000-0000-0000-000000000001", employee_id=42,
        )
    conn.execute.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
