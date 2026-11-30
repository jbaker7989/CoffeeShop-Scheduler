"""Offline exercise of draft edit policy and the authenticated HTTP contract."""

import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_cs078_publish_gate import snapshot
from test_cs078_publish_gateway import ACTOR, SCHEDULE, TENANT, client

from api.schedule_publish import PublicationError
from compliance import engine

ASSIGNMENT = f"{uuid4()}:11"
BASE = f"/schedule/{SCHEDULE}/assignments"
SPAN = {"start_at": "2027-01-04T14:00:00Z", "end_at": "2027-01-04T18:00:00Z"}
ADD = {**SPAN, "employee_id": 11, "role": "Barista"}
MATCH = {"If-Match": '"1"'}
OPERATIONS = [("POST", BASE, ADD), ("PATCH", f"{BASE}/{ASSIGNMENT}", SPAN), ("DELETE", f"{BASE}/{ASSIGNMENT}", None)]


# spec: F74.ac7
def test_minor_edit_uses_the_real_judge_and_cites_the_rule():
    from datetime import date, datetime

    from api.schedule_publish import check_assignments

    week = date(2027, 1, 4)
    row = {
        **ADD,
        "shift_id": ASSIGNMENT.split(":")[0],
        "location_id": 17,
        "food_protection_cert": False,
        "start_at": datetime.fromisoformat(SPAN["start_at"]),
        "end_at": datetime.fromisoformat("2027-01-04T19:00:00Z"),
    }
    with (
        patch.object(engine, "load_scoped_snapshot", return_value=snapshot()),
        patch.object(engine, "judge", wraps=engine.judge) as judge,
    ):
        issues = check_assignments(None, TENANT, SCHEDULE, week, 17, week, [row], changed_assignment=(row["shift_id"], 11))
    proposal = judge.call_args.args[1]
    assert proposal.schedule_change and proposal.week_complete
    assert proposal.schedule_id == str(SCHEDULE) and proposal.shift_id == row["shift_id"]
    assert [(issue["group"], issue["rule_id"]) for issue in issues] == [("legality", "minor-day-cap")]


# spec: F74.ac8
# spec: F74.ac9
@pytest.mark.parametrize("role,expected", [("owner", 200), ("manager", 200), ("staff", 403), ("read_only", 403)])
@pytest.mark.parametrize("method,path,body", OPERATIONS)
def test_edit_routes_enforce_role_and_pass_version(method, path, body, role, expected):
    api, storage = client(role, employee_id=11 if role == "staff" else None)
    result = {"row_version": 2, "assignment_id": ASSIGNMENT, "warnings": []}
    storage.edit_schedule_assignment.return_value = result
    response = api.request(method, path, json=body, headers=MATCH)
    assert response.status_code == expected
    if expected == 200:
        assert response.json() == result
        assert response.headers["etag"] == '"2"'
        assert storage.edit_schedule_assignment.call_args.args == (TENANT, ACTOR, SCHEDULE, 1)
    else:
        storage.edit_schedule_assignment.assert_not_called()


# spec: F74.ac7
# spec: F74.ac10
@pytest.mark.parametrize("method,path,body", OPERATIONS)
@pytest.mark.parametrize("status,code", [(422, "legality"), (409, "stale_version")])
def test_edit_refusal_preserves_feedback(method, path, body, status, code):
    api, storage = client("manager")
    issue = {"group": "legality", "rule_id": "minor-cap", "reason": "Four hours maximum"}
    error = PublicationError(status, "Draft edit refused.", [issue] if status == 422 else None)
    error.detail["code"] = code
    storage.edit_schedule_assignment.side_effect = error
    response = api.request(method, path, json=body, headers=MATCH)
    assert response.status_code == status
    assert response.json()["detail"] == error.detail


# spec: F74.ac10
@pytest.mark.parametrize("etag,status", [(None, 428), ("*", 400), ('W/"1"', 400), ('"2147483648"', 400)])
def test_edit_rejects_missing_or_invalid_revision(etag, status):
    api, storage = client("manager")
    response = api.post(BASE, json=ADD, headers={} if etag is None else {"If-Match": etag})
    assert response.status_code == status
    storage.edit_schedule_assignment.assert_not_called()


# spec: F74.ac9
def test_coverage_distinguishes_vacated_hard_minimum_from_soft_demand_shortfall():
    from datetime import datetime
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from agents.scheduler.inputs import StoreInput, ThroughputInput
    from api.schedule_coverage import _evaluate_coverage
    from contracts.forecast import ForecastRecord, StoreOpenWindow

    zone = ZoneInfo("America/New_York")
    old_start = datetime.fromisoformat("2027-01-04T14:00:00Z")
    new_start = datetime.fromisoformat("2027-01-04T15:00:00Z")
    end = datetime.fromisoformat("2027-01-04T16:00:00Z")
    store = StoreInput(17, "Test", 3, 3, {0: StoreOpenWindow(9, 11, frozenset({0}))})
    old = {
        "employee_id": 11, "food_protection_cert": False, "skill_level": 2, "is_key_holder": False,
        "start_at": old_start, "end_at": new_start,
    }
    new = {**old, "start_at": new_start, "end_at": end}
    rules = [
        dict(rule_id=rule, location_id=None, description="", value=value, unit=unit, basis="", validity=None)
        for rule, value, unit in [
            ("COV-MIN-CREW", "1", "HEADCOUNT"), ("COV-FPC", "0", "HEADCOUNT"), ("COV-PEAK-SKILL", "0", "HEADCOUNT"),
            ("COV-BREAK-RELIEF", None, "FLAG"), ("COV-KEYHOLDER-OPEN", "0", "HEADCOUNT"),
            ("COV-KEYHOLDER-CLOSE", "0", "HEADCOUNT"), ("COV-UTIL-TARGET", "0.8", "RATIO"),
        ]
    ]
    demand = (
        ForecastRecord(17, "Coffee", old_start, Decimal(0), Decimal(0), Decimal(0), "model", "taxonomy"),
        ForecastRecord(17, "Coffee", new_start, Decimal(100), Decimal(100), Decimal(100), "model", "taxonomy"),
    )
    throughput = (ThroughputInput("Coffee", "Barista", Decimal(60), Decimal(60)),)
    hard, warnings = _evaluate_coverage(store, rules, demand, throughput, [new], [old, new], zone)
    assert [(issue["rule_id"], issue["hour"]) for issue in hard] == [("COV-MIN-CREW", "2027-01-04T09:00:00-05:00")]
    assert [(issue["rule_id"], issue["hour"]) for issue in warnings] == [("COV-UTIL-TARGET", "2027-01-04T10:00:00-05:00")]

    staffed = [{**old, "employee_id": 12}, new]
    hard, warnings = _evaluate_coverage(store, rules, demand, throughput, staffed, [old, new], zone)
    assert not hard
    assert warnings[0]["rule_id"] == "COV-UTIL-TARGET"


# spec: F74.ac9
def test_move_span_uses_elapsed_time_during_the_fall_back_fold():
    from datetime import timedelta

    from api.schedule_edit_request import AssignmentSpan

    span = AssignmentSpan(start_at="2027-11-07T01:30:00-04:00", end_at="2027-11-07T01:30:00-05:00")
    assert span.end_at - span.start_at == timedelta(hours=1)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
