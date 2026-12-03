"""CS-021d's exact-interval engine contract, independent of the workbook promotion."""

import sys
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_cs021_compliance_verification import TENANT, _proposal, _rule, _snapshot

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compliance.engine import ComplianceUnavailable, Waiver, evaluate
from compliance.supervision import Interval, Supervision, SupervisorPresence


def _fixture():
    proposal = _proposal()
    start, end = proposal.start_at, proposal.end_at
    handoff = start + timedelta(hours=3)
    left = SupervisorPresence(1003, Interval(start, handoff))
    right = SupervisorPresence(1004, Interval(handoff, end))
    evidence = Supervision(TENANT, proposal.location_id, Interval(start, end), (Interval(start, end),), (left, right))
    rule = _rule(
        rule_id="NYC-FPC-COVERAGE", jurisdiction="NYC", metric="supervising_certified_staff_on_site",
        operator=">=", unit="HEADCOUNT", value_num=Decimal(1),
    )
    return proposal, rule, evidence


# spec: F19.ac9 — a continuous handoff passes and a one-second gap fails.
def test_exact_handoff_and_gap():
    proposal, rule, evidence = _fixture()
    assert evaluate(proposal, snapshot=_snapshot([rule]), supervision=evidence).results[0].result == "PASS"
    left, right = evidence.presence
    delayed = replace(right, interval=replace(right.interval, start=right.interval.start + timedelta(seconds=1)))
    result = evaluate(
        proposal, snapshot=_snapshot([rule]), supervision=replace(evidence, presence=(left, delayed)),
    ).hard_failures[0]
    assert result.rule_id == "NYC-FPC-COVERAGE"
    assert f"[{left.interval.end.isoformat()}, {delayed.interval.start.isoformat()})" in result.reason


# spec: F19.ac9 — coverage counts distinct supervisors, including where intervals overlap.
def test_duplicate_presence_cannot_fulfill_two_person_requirement():
    proposal, rule, evidence = _fixture()
    full = SupervisorPresence(1003, evidence.operating[0])
    rule = replace(rule, value_num=Decimal(2))
    absent = replace(evidence, presence=(full, full))
    assert evaluate(proposal, snapshot=_snapshot([rule]), supervision=absent).hard_failures
    present = replace(evidence, presence=(full, replace(full, employee_id=1004)))
    assert not evaluate(proposal, snapshot=_snapshot([rule]), supervision=present).hard_failures


# spec: F19.ac9 — legacy crew data, a foreign tenant and a foreign location cannot pass.
def test_evidence_is_required_even_with_legacy_certified_crew():
    proposal, rule, evidence = _fixture()
    wrong_tenant = replace(evidence, tenant_id="00000000-0000-0000-0000-000000000002")
    wrong_location = replace(evidence, location_id=proposal.location_id + 1)
    start = evidence.window.start - timedelta(days=1)
    stale = replace(evidence, window=Interval(start, start + timedelta(hours=1)), operating=(), presence=())
    for unavailable in (None, wrong_tenant, wrong_location, stale):
        with pytest.raises(ComplianceUnavailable, match="NYC-FPC-COVERAGE"):
            evaluate(proposal, snapshot=_snapshot([rule]), supervision=unavailable)


# spec: F19.ac9 — closed periods inside the planning window need no presence.
def test_split_operating_hours_and_empty_operating_period():
    proposal, rule, evidence = _fixture()
    start, end = evidence.operating[0].start, evidence.operating[0].end
    windows = (Interval(start, start + timedelta(hours=2)), Interval(end - timedelta(hours=2), end))
    staffed = tuple(SupervisorPresence(1003, window) for window in windows)
    for scoped in (replace(evidence, operating=windows, presence=staffed),
                   replace(evidence, operating=(), presence=())):
        assert not evaluate(proposal, snapshot=_snapshot([rule]), supervision=scoped).hard_failures


# spec: F19.ac9 — individual consent cannot stand in for required on-site supervision.
def test_consent_cannot_waive_missing_supervision():
    proposal, rule, evidence = _fixture()
    waiver = Waiver("signed", proposal.employee_id, rule.rule_id, date(2026, 1, 1), None, "fixture")
    result = evaluate(
        proposal,
        snapshot=_snapshot([replace(rule, waivable_by_consent=True)], waivers=(waiver,)),
        supervision=replace(evidence, presence=()),
    )
    assert result.hard_failures[0].rule_id == rule.rule_id


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
