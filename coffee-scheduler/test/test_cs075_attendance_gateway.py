"""Offline HTTP attendance contract and role tests."""

import sys
from datetime import date
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app
from api.attendance import AttendanceError
from auth.service import Principal, TenantAuthService

TENANT, ACTOR = str(uuid4()), str(uuid4())
SHIFT, PUNCH, REQUEST = uuid4(), uuid4(), uuid4()
CORRECTION = {
    "employee_id": 11, "punch_id": str(PUNCH), "punched_at": "2027-04-05T11:00:00-04:00", "note": "Clock was late",
}


def make_client(role, employee_id=None):
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = Principal(TENANT, ACTOR, role, employee_id=employee_id)
    storage = Mock()
    app = create_app(
        auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
        availability_database=storage, onboarding_service=Mock(),
    )
    return TestClient(app, headers={"Authorization": "Bearer signed"}), storage


# spec: F73.ac5
def test_repeated_post_preserves_punch_identity_and_retry_key():
    client, storage = make_client("staff", 11)
    payload = {"kind": "clock_in", "shift_id": str(SHIFT), "request_id": str(REQUEST)}
    storage.record_punch.return_value = {"id": str(PUNCH), "kind": "clock_in"}
    first = client.post("/me/punch", json=payload)
    second = client.post("/me/punch", json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == storage.record_punch.return_value
    for args, _kwargs in storage.record_punch.call_args_list:
        assert args[:2] == (TENANT, 11)
        assert args[2].request_id == REQUEST
        assert args[2].shift_id == SHIFT


# spec: F73.ac9
def test_employee_scope_rejects_foreign_shift_and_does_not_take_caller_identity():
    client, storage = make_client("staff", 11)
    storage.record_punch.side_effect = AttendanceError(403, "Shift is unavailable for this employee.")
    assert client.post("/me/punch", json={"kind": "clock_in", "employee_id": 12}).status_code == 422
    storage.record_punch.assert_not_called()
    assert client.post("/me/punch", json={"kind": "clock_in", "shift_id": str(SHIFT)}).status_code == 403
    storage.fetch_timesheet.return_value = {"rows": []}
    response = client.get("/me/timesheet?week=2027-04-05&employee_id=12&tenant_id=other")
    assert response.status_code == 200
    storage.fetch_timesheet.assert_called_once_with(TENANT, 11, date(2027, 4, 5), clock=False)


# spec: F73.ac9
@pytest.mark.parametrize("role,employee", [("staff", None), ("owner", 11), ("manager", 11), ("read_only", 11)])
def test_employee_gates_require_bound_staff(role, employee):
    client, storage = make_client(role, employee)
    assert client.post("/me/punch", json={"kind": "clock_in"}).status_code == 403
    assert client.get("/me/timesheet").status_code == 403
    assert storage.mock_calls == []


# spec: F73.ac7
# spec: F73.ac9
@pytest.mark.parametrize("role,status", [("owner", 200), ("manager", 200), ("staff", 403), ("read_only", 403)])
def test_board_and_correction_role_matrix(role, status):
    client, storage = make_client(role, 11 if role == "staff" else None)
    storage.fetch_attendance.return_value = {"rows": [], "day": "2027-04-05", "timezone": "America/New_York"}
    storage.correct_punch.return_value = {"id": str(uuid4()), "corrected_from": str(PUNCH)}
    assert client.get("/attendance?store=3&day=2027-04-05").status_code == status
    assert client.post(f"/attendance/{SHIFT}/correct", json=CORRECTION).status_code == status
    if status == 200:
        storage.fetch_attendance.assert_called_once_with(TENANT, 3, date(2027, 4, 5))
        args = storage.correct_punch.call_args.args
        assert args[:3] == (TENANT, ACTOR, SHIFT)
        assert args[3].punch_id == PUNCH
    else:
        assert storage.mock_calls == []


# spec: F73.ac9
def test_correction_rejects_naive_timestamp():
    client, storage = make_client("manager")
    response = client.post(f"/attendance/{SHIFT}/correct", json=CORRECTION | {"punched_at": "2027-04-05T11:00:00"})
    assert response.status_code == 422
    storage.correct_punch.assert_not_called()


# spec: F73.ac10
# spec: F73.ac13
@pytest.mark.parametrize("role,status", [
    ("owner", 200), ("manager", 200), ("staff", 403), ("read_only", 403),
])
def test_no_show_gateway_enforces_manager_role_and_uses_principal_tenant(role, status):
    client, storage = make_client(role, 11 if role == "staff" else None)
    storage.evaluate_no_shows.return_value = {"detected": 1, "resolved": 0}
    storage.fetch_cover_requests.return_value = {
        "requests": [{"id": str(REQUEST), "status": "open"}], "truncated": False, "timezone": "UTC",
    }
    evaluated = client.post("/attendance/evaluate-no-shows", json={"tenant_id": str(uuid4())})
    listed = client.get("/attendance/cover-requests", params={"tenant_id": str(uuid4())})
    assert evaluated.status_code == listed.status_code == status
    if status == 200:
        storage.evaluate_no_shows.assert_called_once_with(TENANT)
        storage.fetch_cover_requests.assert_called_once_with(TENANT)
        assert evaluated.json() == storage.evaluate_no_shows.return_value
        assert listed.json() == storage.fetch_cover_requests.return_value
    else:
        assert storage.mock_calls == []


REVISION = "c" * 64


# spec: F73.ac19
# spec: F73.ac24
@pytest.mark.parametrize("role,status", [("owner", 200), ("manager", 200), ("staff", 403), ("read_only", 403)])
def test_correction_preview_role_matrix_uses_the_principal_tenant(role, status):
    client, storage = make_client(role, 11 if role == "staff" else None)
    storage.preview_correction.return_value = {"revision": REVISION, "rows": [], "validation": None}
    response = client.post(f"/attendance/{SHIFT}/correct/preview", json=CORRECTION)
    assert response.status_code == status
    if status == 200:
        assert response.json() == storage.preview_correction.return_value
        args = storage.preview_correction.call_args.args
        assert args[:2] == (TENANT, SHIFT)
        assert (args[2].punch_id, args[2].employee_id, args[2].note) == (PUNCH, 11, "Clock was late")
    else:
        assert storage.mock_calls == []


# spec: F73.ac19
@pytest.mark.parametrize("change", [
    {"tenant_id": str(uuid4())}, {"revision": REVISION}, {"punched_at": "2027-04-05T11:00:00"},
    {"note": "   "}, {"punch_id": "not-a-uuid"},
])
def test_correction_preview_rejects_malformed_proposals_before_io(change):
    client, storage = make_client("manager")
    assert client.post(f"/attendance/{SHIFT}/correct/preview", json=CORRECTION | change).status_code == 422
    assert storage.mock_calls == []


# spec: F73.ac22
def test_approval_forwards_the_reviewed_revision_and_rejects_a_malformed_one():
    client, storage = make_client("manager")
    storage.correct_punch.return_value = {"id": str(uuid4()), "corrected_from": str(PUNCH)}
    assert client.post(f"/attendance/{SHIFT}/correct", json=CORRECTION | {"revision": REVISION}).status_code == 200
    assert storage.correct_punch.call_args.args[3].revision == REVISION
    storage.reset_mock()
    for revision in ("C" * 64, "c" * 63, "z" * 64):
        response = client.post(f"/attendance/{SHIFT}/correct", json=CORRECTION | {"revision": revision})
        assert response.status_code == 422
    assert storage.mock_calls == []


# spec: F73.ac20
# spec: F73.ac22
@pytest.mark.parametrize("status,code", [
    (409, "attendance_changed"), (422, "invalid_punch_order"), (428, "preview_required"),
])
def test_coded_attendance_errors_return_a_stable_code_and_recovery_message(status, code):
    client, storage = make_client("manager")
    storage.correct_punch.side_effect = AttendanceError(status, "Review the correction again.", code=code)
    response = client.post(f"/attendance/{SHIFT}/correct", json=CORRECTION | {"revision": REVISION})
    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "message": "Review the correction again."}
    storage.preview_correction.side_effect = AttendanceError(404, "Punch was not found for this shift.")
    response = client.post(f"/attendance/{SHIFT}/correct/preview", json=CORRECTION)
    assert response.status_code == 404
    assert response.json()["detail"] == "Punch was not found for this shift."


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
