"""CS-018a — read-only F14 cover search against disposable PostgreSQL.

Exercises the production `api.cover_search.find_cover` entry point through real `app_ro`
RLS sessions, reusing the canonical open-shift eligibility evaluator. Synthetic tenants only.
"""

import os
import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_access.session import execute_statement, tenant_session

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")

ABSENT = 100  # the worker being replaced on the target shift


def _ro(tenant):
    return tenant_session(DSN, role="app_ro", tenant_id=str(tenant), repeatable_read=True)


def _seed_rules(conn, tenant, *, day_name, capacity=4, fpc_min="0", keyholder="0"):
    conn.execute("UPDATE stores SET max_staff_on_floor=%s, stations=%s WHERE tenant_id=%s",
                 (capacity, capacity, tenant))
    conn.execute("""INSERT INTO store_hours (tenant_id, location_id, day_of_week, open_time, close_time)
                    VALUES (%s,17,%s,'11:00','15:00')""", (tenant, day_name))
    conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s,'fixture')", (tenant,))
    conn.execute("""INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                        value_num, unit, effective_from, verification_status)
                    VALUES (%s,'TEST-RATE','US-FED','HARD','rate','>=',20,'USD','2020-01-01','VERIFIED')""", (tenant,))
    conn.execute("""INSERT INTO shift_rules (tenant_id, rule_id, value, unit, basis)
                    VALUES (%s,'SR-MIN-REST','11','HOURS','POLICY')""", (tenant,))
    for rule_id, value, unit in (
        ("COV-MIN-CREW", "1", "HEADCOUNT"), ("COV-FPC", fpc_min, "HEADCOUNT"),
        ("COV-PEAK-SKILL", "0", "HEADCOUNT"), ("COV-KEYHOLDER-OPEN", keyholder, "HEADCOUNT"),
        ("COV-KEYHOLDER-CLOSE", keyholder, "HEADCOUNT"), ("COV-BREAK-RELIEF", None, "FLAG"),
    ):
        conn.execute("""INSERT INTO coverage_rules (tenant_id, rule_id, value, unit, basis)
                        VALUES (%s,%s,%s,%s,'POLICY')""", (tenant, rule_id, value, unit))


def _employee(conn, tenant, emp, *, role="Barista", skill=3, home=17, cross=False, dob="1990-01-01",
              fpc=True, key_holder=True, cash=True):
    conn.execute("""INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
                        cross_location_eligible, dob, hourly_rate, is_enrolled, food_protection_cert,
                        is_key_holder, cash_authorised)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,25,false,%s,%s,%s)""",
                 (tenant, emp, role, skill, home, cross, dob, fpc, key_holder, cash))


@pytest.fixture
def market():
    """A published future barista shift held by the absent worker, with lawful policy seeded."""
    tenant, foreign = uuid4(), uuid4()
    start = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=14)
    end = start + timedelta(hours=2)
    week = start.date() - timedelta(days=start.weekday())
    day_name = start.strftime("%A")
    with psycopg.connect(DSN) as conn:
        for owner in (tenant, foreign):
            conn.execute("INSERT INTO tenants (id, slug, name, status, timezone) "
                         "VALUES (%s,%s,'Test','active','UTC')", (owner, owner.hex))
            conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 17)", (owner,))
            _employee(conn, owner, ABSENT)
        schedule = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                   VALUES (%s,17,%s,'published',1) RETURNING schedule_id""",
                                (tenant, week)).fetchone()[0]
        shift = conn.execute("""INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                                VALUES (%s,%s,17,'Barista',%s,%s) RETURNING shift_id""",
                             (tenant, schedule, start, end)).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
                     (tenant, shift, ABSENT))
        _seed_rules(conn, tenant, day_name=day_name)
    try:
        yield {"tenant": tenant, "foreign": foreign, "schedule": schedule, "shift": shift,
               "start": start, "end": end, "week": week, "day_name": day_name}
    finally:
        with psycopg.connect(DSN) as conn:
            for owner in (tenant, foreign):
                for table in ("shift_assignments", "shifts", "schedules", "employee_availability",
                              "time_off_requests", "employee_credentials", "coverage_rules", "shift_rules",
                              "labor_rules", "store_hours", "employer_config", "employees", "stores"):
                    conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (owner,))
                conn.execute("DELETE FROM tenants WHERE id = %s", (owner,))


def _find(market, **kwargs):
    from api.cover_search import find_cover
    with _ro(market["tenant"]) as conn:
        return find_cover(conn, tenant_id=str(market["tenant"]), shift_id=market["shift"],
                          absent_employee_id=ABSENT, **kwargs)


# spec: F14.ac1 — manager read path returns a positive candidate for a published future shift.
def test_positive_candidate_is_shortlisted(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
    result = _find(market)
    assert 101 in {c.employee_id for c in result.shortlist}
    assert ABSENT not in {c.employee_id for c in result.shortlist}


# spec: F14.ac2 — a shift id shared across tenants never leaks the other tenant's candidates.
def test_cross_tenant_isolation(market):
    with psycopg.connect(DSN) as conn:
        # Reuse the SAME shift_id value under the foreign tenant with a foreign candidate.
        fsched = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                 VALUES (%s,17,%s,'published',1) RETURNING schedule_id""",
                              (market["foreign"], market["week"])).fetchone()[0]
        conn.execute("""INSERT INTO shifts (tenant_id,shift_id,schedule_id,location_id,role,start_at,end_at)
                        VALUES (%s,%s,%s,17,'Barista',%s,%s)""",
                     (market["foreign"], market["shift"], fsched, market["start"], market["end"]))
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,%s)",
                     (market["foreign"], market["shift"], ABSENT))
        _employee(conn, market["foreign"], 900)
        _seed_rules(conn, market["foreign"], day_name=market["day_name"])
        _employee(conn, market["tenant"], 101)
    result = _find(market)
    ids = {c.employee_id for c in result.shortlist} | {e.employee_id for e in result.excluded}
    assert 900 not in ids
    assert 101 in {c.employee_id for c in result.shortlist}


# spec: F14.ac3 — non-published / started / missing targets are refused with a typed error.
def test_refuses_unusable_targets(market):
    from api.schedule_publish import PublicationError
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
    # Unknown shift id.
    with _ro(market["tenant"]) as conn:
        from api.cover_search import find_cover
        with pytest.raises(PublicationError):
            find_cover(conn, tenant_id=str(market["tenant"]), shift_id=uuid4(), absent_employee_id=ABSENT)
    # Draft (not published).
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE schedules SET status='draft' WHERE schedule_id=%s", (market["schedule"],))
    with pytest.raises(PublicationError):
        _find(market)
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE schedules SET status='published' WHERE schedule_id=%s", (market["schedule"],))
    # Already started.
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE shifts SET start_at=%s, end_at=%s WHERE shift_id=%s",
                     (market["start"] - timedelta(days=40), market["start"] - timedelta(days=40) + timedelta(hours=2),
                      market["shift"]))
    with pytest.raises(PublicationError):
        _find(market)


# spec: F14.ac3 — absent worker must actually hold the target shift.
def test_refuses_when_absent_worker_not_assigned(market):
    from api.cover_search import find_cover
    from api.schedule_publish import PublicationError
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
    with _ro(market["tenant"]) as conn, pytest.raises(PublicationError):
        find_cover(conn, tenant_id=str(market["tenant"]), shift_id=market["shift"], absent_employee_id=777)


# spec: F14.ac4 — results expose no private detail, only ids and bounded codes.
def test_results_disclose_no_private_detail(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        _employee(conn, market["tenant"], 102, role="Register")  # excluded: staff_eligibility
    result = _find(market)
    fields = set()
    for item in list(result.shortlist) + list(result.excluded):
        fields |= set(vars(item))
    assert not (fields & {"dob", "hourly_rate", "pay", "reason_detail", "credential_type", "issues"})
    allowed = {"staff_eligibility", "availability", "minor_work_permit", "rest_or_overlap",
               "station_unavailable", "station_occupied", "compliance", "compliance_unavailable",
               "quote_unavailable"}
    assert {e.reason for e in result.excluded} <= allowed


# spec: F14.ac5 — approved overlapping time off excludes a candidate.
def test_time_off_excludes_candidate(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        conn.execute("""INSERT INTO time_off_requests (tenant_id, employee_id, start_date, end_date,
                            status, requested_at, decided_at, decided_by)
                        VALUES (%s,101,%s,%s,'approved', now(), now(), %s)""",
                     (market["tenant"], market["start"].date(), market["end"].date(), uuid4()))
    result = _find(market)
    assert result.excluded and any(e.employee_id == 101 and e.reason == "availability" for e in result.excluded)
    assert 101 not in {c.employee_id for c in result.shortlist}


# spec: F14.ac6 — explicit availability must cover the interval; abutting window is enough.
def test_availability_window_boundary(market):
    start = market["start"]
    weekday = start.weekday()  # python Mon=0; employee_availability uses same convention as claims path
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)  # covers 12:00-14:00
        _employee(conn, market["tenant"], 102)  # gap: unavailable
        # 101 available 11:00-15:00 that weekday -> covers.
        conn.execute("""INSERT INTO employee_availability (tenant_id, employee_id, day_of_week, start_minute,
                            end_minute, is_available, effective_from)
                        VALUES (%s,101,%s,%s,%s,true,'2020-01-01')""", (market["tenant"], weekday, 11*60, 15*60))
        # 102 available only 13:00-15:00 -> leaves a gap at 12:00-13:00.
        conn.execute("""INSERT INTO employee_availability (tenant_id, employee_id, day_of_week, start_minute,
                            end_minute, is_available, effective_from)
                        VALUES (%s,102,%s,%s,%s,true,'2020-01-01')""", (market["tenant"], weekday, 13*60, 15*60))
    result = _find(market)
    assert 101 in {c.employee_id for c in result.shortlist}
    assert any(e.employee_id == 102 and e.reason == "availability" for e in result.excluded)


# spec: F14.ac7 — an overlapping / rest-violating assignment excludes a candidate.
def test_rest_or_overlap_excludes_candidate(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        other = conn.execute("""INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                                 VALUES (%s,%s,17,'Barista',%s,%s) RETURNING shift_id""",
                             (market["tenant"], market["schedule"], market["start"], market["end"])).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,101)",
                     (market["tenant"], other))
    result = _find(market)
    assert any(e.employee_id == 101 and e.reason == "rest_or_overlap" for e in result.excluded)


# spec: F14.ac8 — a minor without a valid work permit is excluded.
def test_minor_without_permit_excluded(market):
    minor_dob = (market["start"].date() - timedelta(days=365 * 16)).isoformat()
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)  # adult positive
        _employee(conn, market["tenant"], 102, dob=minor_dob)  # minor, no permit
    result = _find(market)
    assert any(e.employee_id == 102 and e.reason == "minor_work_permit" for e in result.excluded)
    assert 101 in {c.employee_id for c in result.shortlist}


# spec: F14.ac9 — wrong role/skill/location excluded, not inferred from a request field.
def test_role_mismatch_excluded(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        _employee(conn, market["tenant"], 102, role="Register")
    result = _find(market)
    assert any(e.employee_id == 102 and e.reason == "staff_eligibility" for e in result.excluded)


# spec: F14.ac10 — absent worker removed from crew before judging; capacity frees up.
def test_absent_worker_removed_before_coverage(market):
    with psycopg.connect(DSN) as conn:
        # Capacity 1: with the absent worker still counted the candidate would exceed capacity.
        conn.execute("UPDATE stores SET max_staff_on_floor=1, stations=1 WHERE tenant_id=%s", (market["tenant"],))
        _employee(conn, market["tenant"], 101)
    result = _find(market)
    assert 101 in {c.employee_id for c in result.shortlist}, result.excluded


# spec: F14.ac11 — a candidate that breaks a hard coverage rule is excluded; a covering one is kept.
def test_coverage_rule_excludes_candidate(market):
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE coverage_rules SET value='1' WHERE tenant_id=%s AND rule_id='COV-FPC'",
                     (market["tenant"],))
        _employee(conn, market["tenant"], 101, fpc=True)   # keeps FPC coverage
        _employee(conn, market["tenant"], 102, fpc=False)  # would drop FPC coverage to 0
    result = _find(market)
    assert 101 in {c.employee_id for c in result.shortlist}
    assert any(e.employee_id == 102 and e.reason in ("compliance", "compliance_unavailable")
               for e in result.excluded)


# spec: F14.ac12 — deterministic ranking independent of evaluation order.
def test_ranking_precedence(market):
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 18)", (market["tenant"],))
        _employee(conn, market["tenant"], 201, home=18, cross=True)   # cross-location -> last
        _employee(conn, market["tenant"], 202, skill=1)               # home, low skill -> middle
        _employee(conn, market["tenant"], 203, skill=3)               # home, high skill -> first
    result = _find(market)
    order = [c.employee_id for c in result.shortlist]
    assert order == [203, 202, 201], order


# spec: F14.ac13 — caps bound the evaluated set and shortlist; none-eligible yields reasons.
def test_caps_and_none_eligible(market):
    from api.cover_search import find_cover
    with psycopg.connect(DSN) as conn:
        for emp in range(101, 106):
            _employee(conn, market["tenant"], emp)
    with _ro(market["tenant"]) as conn:
        capped = find_cover(conn, tenant_id=str(market["tenant"]), shift_id=market["shift"],
                            absent_employee_id=ABSENT, limit=2, candidate_cap=3)
    assert len(capped.shortlist) <= 2
    assert capped.evaluated <= 3
    assert capped.truncated is True
    # Out-of-range input is rejected before any I/O.
    with _ro(market["tenant"]) as conn, pytest.raises((ValueError, TypeError)):
        find_cover(conn, tenant_id=str(market["tenant"]), shift_id=market["shift"],
                   absent_employee_id=ABSENT, limit=0)
    # None eligible -> empty shortlist, every candidate carries a reason.
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE employees SET role='Register' WHERE tenant_id=%s AND employee_id BETWEEN 101 AND 105",
                     (market["tenant"],))
    none = _find(market)
    assert none.shortlist == ()
    assert {e.employee_id for e in none.excluded} == set(range(101, 106))


# spec: F14.ac14 — repeatable, read-only, leaves state untouched.
def test_repeatable_and_read_only(market):
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
    first = _find(market)
    second = _find(market)
    assert [c.employee_id for c in first.shortlist] == [c.employee_id for c in second.shortlist]
    assert [(e.employee_id, e.reason) for e in first.excluded] == [(e.employee_id, e.reason) for e in second.excluded]
    # The read-only session rejects writes.
    with _ro(market["tenant"]) as conn, pytest.raises(psycopg.Error):
        execute_statement(conn, "INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) "
                                "VALUES (app_current_tenant(), %s, 101)", (market["shift"],))
    # State is untouched after searches.
    with psycopg.connect(DSN) as conn:
        assignments, = conn.execute("SELECT count(*) FROM shift_assignments WHERE tenant_id=%s",
                                    (market["tenant"],)).fetchone()
        postings, = conn.execute("SELECT count(*) FROM open_shift_postings WHERE tenant_id=%s",
                                 (market["tenant"],)).fetchone()
    assert assignments == 1 and postings == 0


def _principal(tenant, role, *, employee_id=None):
    from auth.service import Principal
    return Principal(tenant_id=str(tenant), user_id=str(uuid4()), role=role, employee_id=employee_id)


# spec: F14.ac15 — the authenticated adapter serves a manager principal.
def test_adapter_manager_positive(market, monkeypatch):
    from api import db
    monkeypatch.setattr(db, "GATEWAY_DATABASE_URL", DSN)
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
    repo = db.GatewayDatabase()
    try:
        result = repo.find_cover(_principal(market["tenant"], "manager"), market["shift"], ABSENT)
    finally:
        repo.close()
    assert 101 in {c.employee_id for c in result.shortlist}


# spec: F14.ac15 — the adapter denies staff and tenant mismatch before any I/O.
def test_adapter_denies_before_io(market, monkeypatch):
    from api import db
    from api.cover_search import check_access
    from api.schedule_publish import PublicationError
    monkeypatch.setattr(db, "GATEWAY_DATABASE_URL", DSN)
    repo = db.GatewayDatabase()
    try:
        with pytest.raises(PublicationError) as staff:
            repo.find_cover(_principal(market["tenant"], "staff", employee_id=11), market["shift"], ABSENT)
        assert staff.value.status == 403
        assert repo._pool is None  # denial happened before any connection was opened
        # Tenant mismatch is refused by the access primitive itself.
        with pytest.raises(PublicationError) as mismatch:
            check_access(_principal(market["tenant"], "manager"), str(uuid4()))
        assert mismatch.value.status == 403
    finally:
        repo.close()


# spec: F14.ac15 — the adapter rejects out-of-range bounds before any I/O (BUG-090).
def test_adapter_rejects_bad_bounds_before_io(market, monkeypatch):
    from api import db
    monkeypatch.setattr(db, "GATEWAY_DATABASE_URL", DSN)
    repo = db.GatewayDatabase()
    try:
        for bad in ({"limit": 0}, {"limit": 101}, {"candidate_cap": 0}, {"candidate_cap": 1001},
                    {"limit": True}):
            with pytest.raises((ValueError, TypeError)):
                repo.find_cover(_principal(market["tenant"], "manager"), market["shift"], ABSENT, **bad)
            assert repo._pool is None
    finally:
        repo.close()


# spec: F14.ac16 — the stored weekly maximum is enforced against the projected hours.
def test_weekly_maximum_enforced(market):
    # The target vacancy is 2 hours.
    with psycopg.connect(DSN) as conn:
        for emp in (101, 102, 103, 104):
            _employee(conn, market["tenant"], emp)
        conn.execute("UPDATE employees SET max_hours_week=1 WHERE tenant_id=%s AND employee_id=101",
                     (market["tenant"],))  # 0 + 2h > 1 -> excluded
        conn.execute("UPDATE employees SET max_hours_week=2 WHERE tenant_id=%s AND employee_id=102",
                     (market["tenant"],))  # 0 + 2h == 2 -> exact fit, eligible
        # 103 keeps NULL max_hours_week -> no stored cap -> eligible
        conn.execute("UPDATE employees SET max_hours_week=0 WHERE tenant_id=%s AND employee_id=104",
                     (market["tenant"],))  # non-positive (malformed) -> fail closed
    result = _find(market)
    shortlisted = {c.employee_id for c in result.shortlist}
    excluded = {e.employee_id: e.reason for e in result.excluded}
    assert 102 in shortlisted and 103 in shortlisted
    assert excluded.get(101) == "weekly_hours"
    assert excluded.get(104) == "weekly_hours"
    assert 101 not in shortlisted and 104 not in shortlisted


# spec: F14.ac17 — headroom counts the candidate's published hours across all stores in the week.
def test_weekly_maximum_counts_cross_store(market):
    start = market["start"]
    # Place a prior 2h published shift in another store, same tenant-local week, well clear of the
    # vacancy interval so only the weekly cap (not rest/overlap) is at issue.
    offset = -2 if start.weekday() >= 2 else 2
    other_start = datetime.combine(start.date() + timedelta(days=offset), time(8, 0), tzinfo=UTC)
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        conn.execute("UPDATE employees SET max_hours_week=3 WHERE tenant_id=%s AND employee_id=101",
                     (market["tenant"],))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 18)", (market["tenant"],))
        osched = conn.execute("""INSERT INTO schedules (tenant_id, location_id, week_start, status, version)
                                 VALUES (%s,18,%s,'published',1) RETURNING schedule_id""",
                              (market["tenant"], market["week"])).fetchone()[0]
        oshift = conn.execute("""INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                                 VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id""",
                             (market["tenant"], osched, other_start, other_start + timedelta(hours=2))).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id, shift_id, employee_id) VALUES (%s,%s,101)",
                     (market["tenant"], oshift))
    result = _find(market)
    # 2h already scheduled elsewhere + 2h vacancy = 4h > max 3h.
    assert any(e.employee_id == 101 and e.reason == "weekly_hours" for e in result.excluded)
    assert 101 not in {c.employee_id for c in result.shortlist}


# spec: F14.ac18 — the week interval length is exact elapsed time across DST transitions.
def test_week_interval_dst_length():
    from datetime import date

    from api.cover_search import _week_interval
    ny = ZoneInfo("America/New_York")
    ws, we = _week_interval(date(2025, 3, 3), ny)    # week containing spring-forward 2025-03-09
    assert (we - ws).total_seconds() == 167 * 3600
    ws, we = _week_interval(date(2025, 10, 27), ny)  # week containing fall-back 2025-11-02
    assert (we - ws).total_seconds() == 169 * 3600


# spec: F14.ac18 — a prior-week-labelled shift that spills past Monday 00:00 counts its in-week hour.
def test_weekly_maximum_prior_week_spillover(market):
    monday = datetime.combine(market["week"], time(0, 0), tzinfo=UTC)
    prior_week = market["week"] - timedelta(days=7)
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        conn.execute("UPDATE employees SET max_hours_week=2 WHERE tenant_id=%s AND employee_id=101",
                     (market["tenant"],))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 18)", (market["tenant"],))
        # Sunday 23:00 -> Monday 01:00, stored under the PRIOR week's schedule label.
        sid = conn.execute("""INSERT INTO schedules (tenant_id,location_id,week_start,status,version)
                              VALUES (%s,18,%s,'published',1) RETURNING schedule_id""",
                           (market["tenant"], prior_week)).fetchone()[0]
        sh = conn.execute("""INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                             VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id""",
                          (market["tenant"], sid, monday - timedelta(hours=1), monday + timedelta(hours=1))
                          ).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id,shift_id,employee_id) VALUES (%s,%s,101)",
                     (market["tenant"], sh))
    result = _find(market)
    # 1h spilled into the target week + the 2h vacancy = 3h > max 2h.
    assert any(e.employee_id == 101 and e.reason == "weekly_hours" for e in result.excluded)
    assert 101 not in {c.employee_id for c in result.shortlist}


# spec: F14.ac18 — a shift ending exactly at Monday 00:00 contributes nothing to the new week.
def test_weekly_maximum_exact_boundary_eligible(market):
    monday = datetime.combine(market["week"], time(0, 0), tzinfo=UTC)
    prior_week = market["week"] - timedelta(days=7)
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        conn.execute("UPDATE employees SET max_hours_week=2 WHERE tenant_id=%s AND employee_id=101",
                     (market["tenant"],))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 18)", (market["tenant"],))
        # Sunday 22:00 -> Monday 00:00 exactly: wholly in the prior week, 0h in the target week.
        sid = conn.execute("""INSERT INTO schedules (tenant_id,location_id,week_start,status,version)
                              VALUES (%s,18,%s,'published',1) RETURNING schedule_id""",
                           (market["tenant"], prior_week)).fetchone()[0]
        sh = conn.execute("""INSERT INTO shifts (tenant_id,schedule_id,location_id,role,start_at,end_at)
                             VALUES (%s,%s,18,'Barista',%s,%s) RETURNING shift_id""",
                          (market["tenant"], sid, monday - timedelta(hours=2), monday)).fetchone()[0]
        conn.execute("INSERT INTO shift_assignments (tenant_id,shift_id,employee_id) VALUES (%s,%s,101)",
                     (market["tenant"], sh))
    result = _find(market)
    # 0h in the target week + the 2h vacancy == max 2h -> eligible.
    assert 101 in {c.employee_id for c in result.shortlist}


# spec: F14.ac19 — a target spanning Sunday/Monday is refused fail-closed, not shortlisted against.
def test_weekly_maximum_cross_week_target_refused(market):
    from api.schedule_publish import PublicationError
    monday = datetime.combine(market["week"], time(0, 0), tzinfo=UTC)
    with psycopg.connect(DSN) as conn:
        _employee(conn, market["tenant"], 101)
        # Make the target vacancy span Sunday 23:00 -> Monday 01:00: outside its schedule workweek.
        conn.execute("UPDATE shifts SET start_at=%s, end_at=%s WHERE shift_id=%s",
                     (monday - timedelta(hours=1), monday + timedelta(hours=1), market["shift"]))
    with pytest.raises(PublicationError):
        _find(market)


# spec: F19.ac13 / F19.ac14 / F19.ac15 — manager-owned, replay-safe, request-supplied leave facts refused.
@pytest.mark.parametrize("protected", [False, True])
def test_employee_callout_intake_uses_persisted_assignment(market, monkeypatch, protected):
    from contextlib import contextmanager
    from unittest.mock import Mock

    from fastapi.testclient import TestClient

    from api import db
    from api.app import create_app
    from auth.service import TenantAuthService

    principal = _principal(market["tenant"], "staff", employee_id=ABSENT)
    auth = Mock(spec=TenantAuthService)
    auth.authorize_access_request.return_value = principal
    repository = db.GatewayDatabase()
    app = create_app(
        auth,
        fetch_stores=Mock(),
        fetch_employee_profile=Mock(),
        fetch_employee_schedule=Mock(),
        schedule_database=repository,
        availability_database=Mock(),
        onboarding_service=Mock(),
    )
    payload = {"shift_id": str(market["shift"]), "expected_version": 1}
    with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO tenant_users (id, tenant_id, email, password_hash, role, employee_id) "
            "VALUES (%s,%s,'callout-fixture@example.test','unused-fixture-hash','staff',%s)",
            (principal.user_id, principal.tenant_id, ABSENT),
        )

        @contextmanager
        def borrow():
            # Keep the append-only audit record inside the fixture transaction.
            with conn.transaction():
                yield conn
                conn.execute("RESET ROLE")

        monkeypatch.setattr(repository, "_pool_for_request", lambda: Mock(connection=borrow))
        with TestClient(app, headers={"Authorization": "Bearer signed"}) as client:
            for injected in ("protected_leave", "requires_self_cover"):
                assert client.post("/me/call-outs", json={**payload, injected: True}).status_code == 422
            assert client.post("/me/call-outs", json={**payload, "expected_version": 2}).status_code == 409
            assert client.post("/me/call-outs", json={**payload, "shift_id": str(uuid4())}).status_code == 404
            if protected:
                conn.execute(
                    "INSERT INTO protected_leave_facts "
                    "(tenant_id, employee_id, classification, effective_start, effective_end, source, source_version) "
                    "VALUES (%s,%s,'protected',%s,%s,'synthetic-leave-authority','v1')",
                    (market["tenant"], ABSENT, market["start"], market["end"]),
                )
            first = client.post("/me/call-outs", json=payload)
            assert first.status_code == 200, first.text
            again = client.post("/me/call-outs", json=payload)
            assert again.json() == first.json()
            result = first.json()
            assert result == {
                "id": result["id"], "shift_id": payload["shift_id"], "status": "open",
                "coverage_owner": "manager",
            }
        assert conn.execute(
            "SELECT action, after FROM audit_log WHERE tenant_id=%s AND target_id=%s",
            (market["tenant"], result["id"]),
        ).fetchall() == [("call_out.reported", {"shift_id": payload["shift_id"], "coverage_owner": "manager"})]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
