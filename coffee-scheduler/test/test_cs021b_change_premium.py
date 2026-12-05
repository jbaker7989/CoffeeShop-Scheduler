"""Offline coverage of the NYC Fair Workweek schedule-change premium."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from compliance import engine
from compliance.premium_quotes import schedule_scoped_premium_quotes
from contracts.premium import PremiumQuote

RULE_ID = "NYC-FWW-CHANGE-PREMIUM"
START = datetime(2027, 2, 15, 14, tzinfo=UTC)
END = START + timedelta(hours=8)


@pytest.fixture(scope="module")
def workbook_rule():
    path = Path(__file__).resolve().parents[2] / "data" / "coffee_shop_labor_rules.xlsx"
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook["Labor_Rules"].values
        header = next(rows)
        row = next(dict(zip(header, row, strict=True)) for row in rows if RULE_ID in row)
    finally:
        workbook.close()
    assert row["verification_status"] == "VERIFY"
    return engine.Rule(
        rule_id=RULE_ID, jurisdiction=row["jurisdiction"], enforcement=row["enforcement"],
        applies_age_min=None, applies_age_max=None, applies_school_status=None,
        applies_day_type=None, applies_season=None,
        requires_employer_flag=row["requires_employer_flag"], metric=row["metric"],
        operator=row["operator"], value_num=row["value_num"], value_text=row["value_text"],
        unit=row["unit"], consequence=row["consequence"],
        waivable_by_consent=row["waivable_by_consent"], waiver_doc_required=False,
        priority=row["priority"], effective_from=date(2020, 1, 1), effective_to=None,
        verification_status=row["verification_status"],
    )


@pytest.fixture
def snapshot(workbook_rule):
    return engine.Snapshot(
        tenant_id="tenant-1", jurisdictions={"NYC"}, timezone="America/New_York",
        labor_days={}, wage_floor=None,
        employee=engine.Employee(1, date(1994, 1, 1), Decimal(20), False, False, False),
        rules=[workbook_rule], waivers=[], days={}, employer_flags={"fww_covered": True},
    )


def proposal(notice=timedelta(hours=12), impact="reduced", **event_fields):
    before = engine.ShiftSpan(START, END, "shift-1", 1)
    after = {
        "added": replace(before, end=END + timedelta(hours=1)),
        "no_impact": replace(before, start=START + timedelta(hours=1), end=END + timedelta(hours=1)),
        "reduced": replace(before, end=END - timedelta(hours=1)),
    }[impact]
    event = engine.ScheduleChangeEvent(
        original_shifts=(before,), changed_shifts=(after,), change_impact=impact,
        **({"posted_on": START - notice, "initiator": "employer"} | event_fields),
    )
    return engine.Proposal(
        "tenant-1", 1, 1, "Barista", after.start, after.end, [],
        shift_id="shift-1", employer_id="employer-1", schedule_change_event=event,
    )


def premiums(snapshot, change):
    return [row for row in engine.judge(snapshot, change).binding if row.result == "PREMIUM"]


# spec: F19.ac17
@pytest.mark.parametrize(("hours", "impact", "dollars"), [
    (240, "added", 10), (240, "no_impact", 10), (240, "reduced", 20),
    (72, "added", 15), (72, "no_impact", 15), (72, "reduced", 45),
    (12, "added", 15), (12, "no_impact", 15), (12, "reduced", 75),
])
def test_all_tier_cells(snapshot, hours, impact, dollars):
    (result,) = premiums(snapshot, proposal(timedelta(hours=hours), impact))
    assert result.premium_cost_usd == Decimal(dollars)


# spec: F19.ac17
def test_noncovered_employer_is_not_applicable(snapshot):
    uncovered = replace(snapshot, employer_flags={"fww_covered": False})
    assert engine.judge(uncovered, proposal()).results == ()
    assert premiums(snapshot, proposal())[0].premium_cost_usd == Decimal(75)


# spec: F19.ac17
def test_employee_initiated_change_has_no_premium(snapshot):
    assert not premiums(snapshot, proposal(initiator="employee"))


# spec: F19.ac17
def test_employee_consent_does_not_waive_pay(snapshot):
    waiver = engine.Waiver("written-consent", 1, RULE_ID, date(2027, 1, 1), None, "consent")
    old_rule = replace(snapshot.rules[0], waivable_by_consent=True, waiver_doc_required=True)
    consented = replace(snapshot, rules=[old_rule], waivers=[waiver])
    (result,) = premiums(consented, proposal())
    assert result.premium_cost_usd == Decimal(75)
    assert result.waived_by is None


# spec: F19.ac17
@pytest.mark.parametrize("carve_out", [
    {"initiator": "employee", "employee_requested_in_writing": True},
    {"shift_trade": True},
    {"triggers_overtime": True},
    *({"employer_closure_reason": reason} for reason in (
        "safety", "utility", "transit", "disaster", "emergency",
    )),
])
def test_each_carve_out_suppresses_costliest_tier(snapshot, carve_out):
    assert not premiums(snapshot, proposal(**carve_out))


# spec: F19.ac17
@pytest.mark.parametrize(("notice", "dollars"), [
    (timedelta(days=14), None),
    (timedelta(days=14, microseconds=-1), 20),
    (timedelta(days=7, microseconds=1), 20),
    (timedelta(days=7), 45),
    (timedelta(hours=24, microseconds=1), 45),
    (timedelta(hours=24), 75),
])
def test_notice_boundaries(snapshot, notice, dollars):
    assert [r.premium_cost_usd for r in premiums(snapshot, proposal(notice))] == (
        [] if dollars is None else [Decimal(dollars)]
    )


# spec: F19.ac17
def test_notice_uses_elapsed_time_across_dst(snapshot):
    zone = ZoneInfo("America/New_York")
    change = proposal()
    start = datetime(2027, 3, 14, 10, tzinfo=zone)
    # 24 civil hours across spring-forward is 23 elapsed hours.
    event = replace(
        change.schedule_change_event, posted_on=datetime(2027, 3, 13, 10, tzinfo=zone),
        original_shifts=(engine.ShiftSpan(start, start + timedelta(hours=8), "shift-1", 1),),
        changed_shifts=(engine.ShiftSpan(start, start + timedelta(hours=7), "shift-1", 1),),
    )
    change = replace(change, start_at=start, end_at=event.changed_shifts[0].end,
                     schedule_change_event=event)
    assert premiums(snapshot, change)[0].premium_cost_usd == Decimal(75)


# spec: F19.ac17
@pytest.mark.parametrize("hours", [240, 72, 12])
def test_reductions_cost_more_than_no_impact(snapshot, hours):
    notice = timedelta(hours=hours)
    reduced = premiums(snapshot, proposal(notice, "reduced"))[0]
    unchanged_hours = premiums(snapshot, proposal(notice, "no_impact"))[0]
    assert reduced.premium_cost_usd > unchanged_hours.premium_cost_usd


# spec: F19.ac17
@pytest.mark.parametrize("value_text", [
    None, "Tiered $10–$75", "{}", '{"<24h":{"reduced":75}}',
    '{"<24h":{},"<24h":{}}',
])
def test_unstructured_or_incomplete_matrix_fails_closed(snapshot, value_text):
    bad = replace(snapshot, rules=[replace(snapshot.rules[0], value_text=value_text)])
    with pytest.raises(engine.ComplianceConfigError, match="premium tiers"):
        engine.judge(bad, proposal())


# spec: F19.ac17
@pytest.mark.parametrize("cell", [None, True, -1, 1.234, float("nan")])
def test_invalid_amount_anywhere_in_matrix_fails_closed(snapshot, cell):
    matrix = json.loads(snapshot.rules[0].value_text)
    matrix["<14d"]["added"] = cell
    bad = replace(snapshot, rules=[replace(snapshot.rules[0], value_text=json.dumps(matrix))])
    with pytest.raises(engine.ComplianceConfigError, match="premium tiers"):
        engine.judge(bad, proposal())


# spec: F19.ac17
def test_handler_reads_the_matrix(snapshot):
    matrix = json.loads(snapshot.rules[0].value_text)
    matrix["<24h"]["reduced"] = 76
    custom = replace(snapshot, rules=[replace(snapshot.rules[0], value_text=json.dumps(matrix))])
    assert premiums(custom, proposal())[0].premium_cost_usd == Decimal(76)


# spec: F19.ac17
def test_missing_change_record_or_timestamp_fails_closed(snapshot):
    change = proposal()
    with pytest.raises(engine.ComplianceConfigError, match="change record"):
        engine.judge(snapshot, replace(change, schedule_change=True, schedule_change_event=None))
    with pytest.raises(engine.ComplianceConfigError, match="posted_on"):
        engine.judge(snapshot, proposal(posted_on=None))


# spec: F19.ac17
def test_greenfield_proposal_has_no_change_premium_or_quote(snapshot):
    greenfield = replace(proposal(), schedule_change_event=None)
    assert not premiums(snapshot, greenfield)
    assert not premiums(replace(snapshot, employer_flags={}), greenfield)
    assert schedule_scoped_premium_quotes(object(), schedule_changes=[(snapshot, greenfield)]) == ()
    assert schedule_scoped_premium_quotes(object()) == ()


# spec: F19.ac17
def test_quote_retries_deduplicate_and_separate_later_changes(snapshot):
    change = proposal()
    event = change.schedule_change_event
    (result,) = premiums(snapshot, change)
    repeated = premiums(snapshot, change)[0]
    assert repeated.premium_identity == result.premium_identity
    assert result.premium_identity[:3] == ("tenant-1", "employer-1", 1)
    assert result.premium_identity[4:] == (event.posted_on.isoformat(), "reduced")
    quote = PremiumQuote(RULE_ID, 7500, "change", result.premium_identity)
    assert schedule_scoped_premium_quotes(
        object(), schedule_changes=[(snapshot, change), (snapshot, change)],
    ) == (quote,)
    later = replace(change, schedule_change_event=replace(
        event, posted_on=event.posted_on + timedelta(minutes=1),
    ))
    first, second = schedule_scoped_premium_quotes(
        object(), schedule_changes=[(snapshot, change), (snapshot, later)],
    )
    assert first == quote
    assert second.identity != first.identity
    assert second.amount_cents == 7500


# spec: F19.ac17
def test_one_event_with_multiple_shifts_yields_one_quote_regardless_of_span_order(snapshot):
    change = proposal()
    event = change.schedule_change_event
    first_original, = event.original_shifts
    first_changed, = event.changed_shifts
    second = engine.ShiftSpan(START + timedelta(days=1), END + timedelta(days=1), "shift-2", 1)
    multi = replace(event, original_shifts=(first_original, second), changed_shifts=(first_changed,))
    reordered = replace(multi, original_shifts=(second, first_original))
    quotes = schedule_scoped_premium_quotes(object(), schedule_changes=[
        (snapshot, replace(change, schedule_change_event=multi)),
        (snapshot, replace(change, schedule_change_event=reordered)),
    ])
    assert len(quotes) == 1
    assert quotes[0].amount_cents == 7500


# spec: F19.ac17
@pytest.mark.parametrize(("empty_version", "impact", "dollars"), [
    ("original_shifts", "added", 15), ("changed_shifts", "reduced", 75),
])
def test_added_or_canceled_shift_can_have_one_empty_version(snapshot, empty_version, impact, dollars):
    change = proposal(impact=impact)
    event = replace(change.schedule_change_event, **{empty_version: ()})
    assert premiums(snapshot, replace(change, schedule_change_event=event))[0].premium_cost_usd == dollars


# spec: F19.ac17
def test_identical_shift_versions_do_not_make_a_change(snapshot):
    change = proposal()
    event = change.schedule_change_event
    event = replace(event, changed_shifts=event.original_shifts, change_impact="no_impact")
    assert not premiums(snapshot, replace(change, schedule_change_event=event))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
