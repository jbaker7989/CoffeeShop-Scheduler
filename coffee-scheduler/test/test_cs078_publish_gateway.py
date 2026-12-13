"""Offline HTTP role and request-contract checks for publication and notices."""

import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app
from api.schedule_publish import PublicationError
from auth.service import Principal, TenantAuthService

TENANT, ACTOR = str(uuid4()), str(uuid4())
SCHEDULE, NOTICE = uuid4(), uuid4()
REVIEW = {"revision": 7, "location_id": 17, "week_start": "2027-01-04",
          "baseline_schedule_id": None, "baseline_version": None}
HEADERS = {"Authorization": "Bearer signed"}


def client(role, employee_id=None):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal(TENANT, ACTOR, role, employee_id=employee_id)
    storage = Mock()
    app = create_app(
        auth,
        fetch_employee_schedule=Mock(),
        fetch_stores=Mock(),
        fetch_employee_profile=Mock(),
        availability_database=Mock(),
        schedule_database=storage,
        onboarding_service=Mock(),
    )
    return TestClient(app, headers=HEADERS), storage


# spec: F74.ac1
# spec: F74.ac5
@pytest.mark.parametrize("role,allowed", [("owner", True), ("manager", True), ("staff", False), ("read_only", False)])
def test_publish_and_history_role_matrix(role, allowed):
    api, storage = client(role, employee_id=11 if role == "staff" else None)
    version = {"schedule_id": str(SCHEDULE), "version": 2, "diff": {"removed": [{"employee_id": 11}]}}
    storage.publish_schedule.return_value = {"changed": True, "version": 2}
    storage.fetch_schedule_versions.return_value = [version]
    storage.check_schedule_publication.return_value = {"can_publish": True, "issues": []}
    post = api.post(f"/schedule/{SCHEDULE}/publish", json=REVIEW)
    check = api.get(f"/schedule/{SCHEDULE}/publish-check")
    history = api.get(f"/schedule/{SCHEDULE}/versions")
    detail = api.get(f"/schedule/versions/2?schedule_id={SCHEDULE}")
    expected = 200 if allowed else 403
    assert all(response.status_code == expected for response in (post, check, history, detail))
    if allowed:
        assert post.json() == {"changed": True, "version": 2}
        assert check.json()["can_publish"]
        assert history.json() == {"versions": [version]}
        assert detail.json() == version
        storage.publish_schedule.assert_called_once_with(TENANT, ACTOR, SCHEDULE, REVIEW)
        storage.fetch_schedule_versions.assert_called_with(TENANT, SCHEDULE, version=2)
    else:
        assert storage.mock_calls == []


# spec: F74.ac3
def test_publish_refusal_preserves_binding_rule():
    api, storage = client("manager")
    issue = {"group": "legality", "rule_id": "minor-cap", "reason": "Four hours maximum", "employee_id": 11}
    storage.publish_schedule.side_effect = PublicationError(409, "Publication blocked", [issue])
    response = api.post(f"/schedule/{SCHEDULE}/publish", json=REVIEW)
    assert response.status_code == 409
    assert response.json()["detail"]["issues"] == [issue]


# spec: F74.ac5
@pytest.mark.parametrize("path", ["/schedule/versions/0", "/schedule/versions/2147483648", "/schedule/versions/2"])
def test_detail_validates_version_and_schedule_before_io(path):
    api, storage = client("manager")
    query = "" if path.endswith("/2") else f"?schedule_id={SCHEDULE}"
    assert api.get(f"{path}{query}").status_code == 422
    storage.fetch_schedule_versions.assert_not_called()


# spec: F74.ac4
@pytest.mark.parametrize("role,employee_id,expected", [("staff", 11, 200), ("staff", None, 403), ("manager", 11, 403)])
def test_notification_routes_derive_identity_from_session(role, employee_id, expected):
    api, storage = client(role, employee_id)
    notice = {"id": str(NOTICE), "version": 2}
    storage.fetch_employee_notifications.return_value = [notice]
    storage.mark_employee_notification_read.side_effect = lambda _tenant, employee, target: (
        notice if employee == 11 and target == NOTICE else None
    )
    response = api.get("/me/notifications?employee_id=12&tenant_id=foreign")
    assert response.status_code == expected
    response_read = api.post(f"/me/notifications/{NOTICE}/read", json={"employee_id": 12})
    assert response_read.status_code == expected
    if expected == 200:
        assert response.json() == {"notifications": [notice]}
        assert response_read.json() == notice
        storage.fetch_employee_notifications.assert_called_once_with(TENANT, 11)
        storage.mark_employee_notification_read.assert_called_once_with(TENANT, 11, UUID(str(NOTICE)))
        assert api.post(f"/me/notifications/{uuid4()}/read").status_code == 404
    else:
        assert storage.mock_calls == []


# spec: F74.ac13
@pytest.mark.parametrize("body", [None, {}, {**REVIEW, "revision": True}, {**REVIEW, "revision": "7"},
                                  {**REVIEW, "revision": 0}, {**REVIEW, "revision": 2**31},
                                  {**REVIEW, "baseline_version": 1}, {**REVIEW, "tenant_id": TENANT},
                                  {**REVIEW, "location_id": True}, {**REVIEW, "week_start": 0},
                                  {**REVIEW, "baseline_schedule_id": str(SCHEDULE), "baseline_version": 0}])
def test_publish_requires_explicit_review_before_io(body):
    api, storage = client("manager")
    assert api.post(f"/schedule/{SCHEDULE}/publish", json=body).status_code == 422
    storage.publish_schedule.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
