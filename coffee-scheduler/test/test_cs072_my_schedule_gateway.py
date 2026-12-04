"""Offline HTTP contract checks for the staff schedule."""

import sys
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app
from api.db import GatewayDatabase
from api.onboarding import OnboardingService
from api.routing import TenantRoutingConfig
from auth.service import Principal, TenantAuthService

WEEK = "2027-01-04"
URL = f"/me/schedule?week_start={WEEK}"
HEADERS = {"Authorization": "Bearer signed"}


def _client(role="staff", employee_id=11, **options):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal("tenant-a", "user", role, employee_id=employee_id)
    read_schedule = Mock()
    app = create_app(auth, fetch_employee_schedule=read_schedule, fetch_stores=Mock(), fetch_employee_profile=Mock(),
                     availability_database=Mock(spec=GatewayDatabase), onboarding_service=Mock(spec=OnboardingService),
                     **options)
    return TestClient(app), read_schedule


# spec: F71.ac9 — an owner, manager, or unlinked staff principal cannot read the employee surface.
@pytest.mark.parametrize(("role", "employee_id"), [("owner", None), ("manager", 11), ("staff", None)])
def test_schedule_role_matrix(role, employee_id):
    client, read_schedule = _client(role, employee_id)
    assert client.get(URL, headers=HEADERS).status_code == 403
    read_schedule.assert_not_called()


# spec: F71.ac8 — the endpoint uses the principal and the exact week, returning the per-shift DTO.
def test_schedule_week_and_dto():
    client, read_schedule = _client()
    shift_id = "00000000-0000-0000-0000-000000000001"
    shift = {
        "shift_id": shift_id, "location_id": 17, "date": WEEK,
        "start_at": "2027-01-05T01:00:00Z", "end_at": "2027-01-05T06:00:00Z",
        "role": "barista", "station_id": "bar", "is_meal_break_covered": True,
    }
    read_schedule.return_value = {
        "timezone": "America/Los_Angeles", "shifts": [shift | {
            "shift_id": UUID(shift_id), "date": date(2027, 1, 4),
            "start_at": datetime(2027, 1, 5, 1, tzinfo=UTC), "end_at": datetime(2027, 1, 5, 6, tzinfo=UTC),
        }],
    }
    response = client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "tenant_id": "tenant-a", "employee_id": 11, "week_start": WEEK,
        "timezone": "America/Los_Angeles", "shifts": [shift],
    }
    read_schedule.assert_called_once_with("tenant-a", 11, date(2027, 1, 4))


# spec: F71.ac11 — an empty result is still a complete weekly response.
def test_schedule_empty_week():
    client, read_schedule = _client()
    read_schedule.return_value = {"timezone": "America/Los_Angeles", "shifts": []}
    assert client.get(URL, headers=HEADERS).json() == {
        "tenant_id": "tenant-a", "employee_id": 11, "week_start": WEEK,
        "timezone": "America/Los_Angeles", "shifts": [],
    }


# spec: F71.ac10 — query inputs cannot select an identity, and invalid dates fail before I/O.
@pytest.mark.parametrize("query", ["", "?week_start=0", "?week_start=2027-02-30",
                                   f"?week_start={WEEK}&employee_id=12", f"?week_start={WEEK}&tenant_id=tenant-b"])
def test_schedule_only_accepts_a_week_start(query):
    client, read_schedule = _client()
    assert client.get(f"/me/schedule{query}", headers=HEADERS).status_code == 422
    read_schedule.assert_not_called()


# spec: F71.ac10 — a tenant route mismatch cannot reach the schedule query.
def test_schedule_rejects_cross_tenant_route():
    client, read_schedule = _client(
        routing_config=TenantRoutingConfig(mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=("203.0.113.0/24",)),
        tenant_lookup=lambda slug: {"store-b": "tenant-b"}.get(slug),
    )
    assert client.get(URL, headers=HEADERS | {"Host": "store-b.coffeescheduler.com"}).status_code == 403
    read_schedule.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
