"""Actual coverage is based on separately reviewed, scoped observations."""

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_cs079_open_shifts import market as market

from data_access.session import tenant_session

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


# spec: F19.ac9 — planned duty cannot satisfy a retrospective supervision assessment.
def test_actual_review_covers_only_attested_past_intervals(market, capsys, monkeypatch, subtests):
    from compliance import actual_supervision, site_supervision, supervision_import

    _, tenant, foreign, _, _, _ = market
    start = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=3)
    day = start.date()
    middle, end = start + timedelta(hours=1), start + timedelta(hours=2)
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE tenants SET jurisdiction='NYC' WHERE id=%s", (tenant,))
        conn.execute("""
            INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,value_num,unit,
                                     effective_from,verification_status)
            VALUES (%s,'NYC-FPC-COVERAGE','NYC','HARD','supervising_certified_staff_on_site','>=',1,'HEADCOUNT',%s,'VERIFIED')
        """, (tenant, day))
        credential, = conn.execute("""
            INSERT INTO employee_credentials (tenant_id,employee_id,credential_type,valid_from,document_reference)
            VALUES (%s,11,'food_protection',%s,'reviewed-fixture') RETURNING id
        """, (tenant, day)).fetchone()

    def review(stop, revision):
        return site_supervision.ReviewedDay.model_validate({
            "day": day, "source_ref": f"observation-{revision}", "expected_revision": revision,
            "operating": [{"start": start, "end": end}],
            "duty": [{"employee_id": 11, "credential_id": credential, "intervals": [{"start": start, "end": stop}]}],
        })

    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        site_supervision.record_reviewed_day(conn, 17, review(end, 0))
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        assert actual_supervision.assess_day(conn, 17, day).to_dict()["reason"] == "review_missing"
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        future = review(end, 0).model_copy(update={"day": datetime.now(UTC).date() + timedelta(days=1)})
        with pytest.raises(ValueError, match="completed"):
            actual_supervision.record_day(conn, 17, future)
        assert actual_supervision.record_day(conn, 17, review(middle, 0)) == 1
        assert actual_supervision.record_day(conn, 17, review(middle, 0)) == 1
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        actual = actual_supervision.assess_day(conn, 17, day)
        assert actual.status == "gap"
        assert actual.gap.start == middle
        evidence = actual.to_dict()["evidence"]
        assert evidence["rule_version"] == {"from": day.isoformat(), "to": None, "minimum": 1}
        assert len(evidence["source_digest"]) == 64
        assert evidence["coverage"] == [
            {"start": start.isoformat(), "end": middle.isoformat(), "supervisors": 1},
            {"start": middle.isoformat(), "end": end.isoformat(), "supervisors": 0},
        ]
        assert str(credential) not in json.dumps(evidence)
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        assert actual_supervision.record_day(conn, 17, review(end, 1)) == 2
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        assert actual_supervision.assess_day(conn, 17, day).status == "covered"
    with tenant_session(DSN, role="app_ro", tenant_id=foreign) as conn:
        assert actual_supervision.assess_day(conn, 17, day).status == "unavailable"
    monkeypatch.setenv("SUPERVISION_DATABASE_URL", DSN)
    assert supervision_import.main([
        "--tenant-id", str(tenant), "--location-id", "17", "--assess-actual", day.isoformat(),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["kind"], result["status"], result["revision"]) == ("actual", "covered", 2)
    # spec: F19.ac10 — test both exact half-open boundaries and later offboarding.
    for archived_at, gap_start in ((start - timedelta(seconds=1), start), (start, start), (middle, middle),
                                   (end, None), (end + timedelta(days=1), None)):
        with subtests.test(archived_at=archived_at):
            with psycopg.connect(DSN) as conn:
                conn.execute("UPDATE employees SET deleted_at=%s WHERE tenant_id=%s AND employee_id=11",
                             (archived_at, tenant))
            with tenant_session(DSN, role="app_ro", tenant_id=tenant, repeatable_read=True) as conn:
                previous = conn.execute("SELECT current_setting('app.show_deleted', true)").fetchone()[0]
                assessment = actual_supervision.assess_day(conn, 17, day)
                assert assessment.status == ("covered" if gap_start is None else "gap")
                assert (assessment.gap.start if assessment.gap else None) == gap_start
                assert assessment.revision == 2
                assert conn.execute("SELECT current_setting('app.show_deleted', true)").fetchone()[0] in (
                    previous, "",  # PostgreSQL initializes the custom GUC after its first use.
                )
                assert conn.execute("SELECT employee_id FROM employees WHERE employee_id=11").fetchall() == []
    with psycopg.connect(DSN) as conn:
        conn.execute("UPDATE employees SET deleted_at=NULL WHERE tenant_id=%s AND employee_id=11", (tenant,))
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("UPDATE store_actual_supervision_reviews SET revision=3")
        with pytest.raises(ValueError, match="current revision"):
            actual_supervision.record_day(conn, 17, review(middle, 0))
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s,18)", (tenant,))
        assert conn.execute("""
            SELECT revision FROM store_actual_supervision_reviews WHERE tenant_id=%s ORDER BY revision
        """, (tenant,)).fetchall() == [(1,), (2,)]
        assert conn.execute("""
            SELECT count(*) FROM audit_log WHERE tenant_id=%s AND action='supervision.actual_reviewed'
        """, (tenant,)).fetchone() == (2,)
    with tenant_session(DSN, role="supervision_ops", tenant_id=tenant) as conn:
        actual_supervision.record_day(conn, 18, review(end, 0))
    with tenant_session(DSN, role="app_ro", tenant_id=tenant) as conn:
        conflict = actual_supervision.assess_day(conn, 17, day).to_dict()
        assert conflict["reason"] == "conflicting_observations"
        assert conflict["evidence"]["conflicting_stores"] == [{"location_id": 18, "revision": 1}]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
