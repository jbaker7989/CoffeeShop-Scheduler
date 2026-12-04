"""Offline HTTP tests for the employee availability contract."""

import sys
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app
from api.db import AvailabilityConflict, GatewayDatabase
from api.onboarding import OnboardingService
from api.routing import TenantRoutingConfig
from auth.service import Principal, TenantAuthService

START = "2027-01-01"
WINDOW = {"day_of_week": 0, "start_minute": 540, "end_minute": 720, "is_available": True}
PAYLOAD = {"effective_from": START, "effective_to": None, "windows": [WINDOW]}
HEADERS = {"Authorization": "Bearer signed"}


def client_for(role="staff", employee_id=7, **options):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal("tenant-a", "user", role, employee_id=employee_id)
    database = Mock(spec=GatewayDatabase)
    app = create_app(
        auth, fetch_stores=Mock(), fetch_employee_profile=Mock(), availability_database=database,
        onboarding_service=Mock(spec=OnboardingService), **options,
    )
    return TestClient(app), database


# spec: F72.ac5 — valid writes and reads derive identity from the staff principal.
def test_read_and_replace_availability():
    client, database = client_for()
    database.fetch_employee_availability.return_value = []
    assert client.get("/me/availability", headers=HEADERS).json() == {"windows": []}

    stored = WINDOW | {"effective_from": date.fromisoformat(START), "effective_to": None}
    database.replace_employee_availability.return_value = [stored]
    response = client.put("/me/availability", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 200, response.text
    assert response.json() == {"windows": [WINDOW | {"effective_from": START, "effective_to": None}]}
    tenant, employee, replacement = database.replace_employee_availability.call_args.args
    assert (tenant, employee) == ("tenant-a", 7)
    assert replacement.model_dump(mode="json") == PAYLOAD

    database.fetch_employee_availability.return_value = [stored]
    response = client.get(f"/me/availability?effective_from={START}&effective_to=2027-02-01", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["windows"][0]["start_minute"] == 540
    tenant, employee, span = database.fetch_employee_availability.call_args.args
    assert (tenant, employee, span.effective_from, span.effective_to) == (
        "tenant-a", 7, date(2027, 1, 1), date(2027, 2, 1),
    )


# spec: F72.ac4 — reject invalid types, ordering, identity fields, and overlapping windows before I/O.
@pytest.mark.parametrize("change", [
    {"windows": [WINDOW | {"end_minute": 540}]},
    {"windows": [WINDOW | {"start_minute": -1}]},
    {"windows": [WINDOW | {"end_minute": 1441}]},
    {"windows": [WINDOW | {"day_of_week": 7}]},
    {"windows": [WINDOW | {"start_minute": "540"}]},
    {"windows": [WINDOW | {"is_available": 1}]},
    {"windows": [WINDOW, WINDOW | {"start_minute": 700, "end_minute": 800, "is_available": False}]},
    {"employee_id": 8},
    {"tenant_id": "tenant-b"},
    {"effective_from": 0},
    {"effective_from": "2027-W01-1"},
    {"effective_to": START},
])
def test_invalid_replacement_returns_422(change):
    client, database = client_for()
    response = client.put("/me/availability", headers=HEADERS, json=PAYLOAD | change)
    assert response.status_code == 422, response.text
    database.replace_employee_availability.assert_not_called()


# spec: F72.ac5 — only staff with a roster link reach employee availability.
@pytest.mark.parametrize(("role", "employee_id"), [("owner", None), ("manager", 7), ("staff", None)])
def test_unlinked_or_non_employee_is_forbidden(role, employee_id):
    client, database = client_for(role, employee_id)
    assert client.get("/me/availability", headers=HEADERS).status_code == 403
    assert client.put("/me/availability", headers=HEADERS, json=PAYLOAD).status_code == 403
    assert not database.mock_calls


# spec: F72.ac5 — a tenant path mismatch is forbidden even for linked staff.
def test_staff_cannot_use_their_token_on_another_tenant_route():
    client, database = client_for(
        routing_config=TenantRoutingConfig(mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=("203.0.113.0/24",)),
        tenant_lookup=lambda slug: {"store-b": "tenant-b"}.get(slug),
    )
    headers = HEADERS | {"Host": "store-b.coffeescheduler.com"}
    assert client.get("/me/availability", headers=headers).status_code == 403
    assert client.put("/me/availability", headers=headers, json=PAYLOAD).status_code == 403
    assert not database.mock_calls


# spec: F72.ac5 — identity cannot be selected through a query argument.
def test_employee_identity_query_is_rejected():
    client, database = client_for()
    assert client.get("/me/availability?employee_id=8", headers=HEADERS).status_code == 422
    database.fetch_employee_availability.assert_not_called()


# spec: F72.ac4 — database exclusion conflicts are exposed as a client error.
def test_exclusion_violation_returns_conflict():
    client, database = client_for()
    database.replace_employee_availability.side_effect = AvailabilityConflict
    assert client.put("/me/availability", headers=HEADERS, json=PAYLOAD).status_code == 409


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
