"""CS-114 reviewed publication on committed fixtures and independent DB sessions."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
import test_cs078_publish as fixtures

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import schedule_publish as publication
from data_access.session import open_session_context

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="Requires disposable migrated PostgreSQL")


@pytest.fixture
def market():
    with psycopg.connect(DSN) as conn:
        fixture = fixtures.SchedulePublicationTests()
        fixture.conn = conn
        fixture.tenant = uuid4()
        fixture.actor = fixture.seed(fixture.tenant)
        fixture.editor = conn.execute("""
            INSERT INTO tenant_users (tenant_id, email, password_hash, role)
            VALUES (%s, 'editor@example.test', 'fixture', 'manager') RETURNING id
        """, (fixture.tenant,)).fetchone()[0]
        fixture.schedule, fixture.shift = fixture.draft()
        fixture.other, _ = fixture.draft(employee=12)
        conn.execute("UPDATE stores SET stations=3, max_staff_on_floor=3 WHERE tenant_id=%s", (fixture.tenant,))
        conn.execute("""
            INSERT INTO store_hours (tenant_id, location_id, day_of_week, open_time, close_time)
            VALUES (%s, 17, 'Monday', '09:00', '13:00')
        """, (fixture.tenant,))
        conn.execute("""
            INSERT INTO coverage_rules (tenant_id, rule_id, value, unit)
            SELECT %s, rule_id, value, unit FROM (VALUES
                ('COV-MIN-CREW', '0', 'HEADCOUNT'),
                ('COV-KEYHOLDER-OPEN', '0', 'HEADCOUNT'), ('COV-KEYHOLDER-CLOSE', '0', 'HEADCOUNT'),
                ('COV-FPC', '0', 'HEADCOUNT'), ('COV-PEAK-SKILL', '0', 'HEADCOUNT'),
                ('COV-BREAK-RELIEF', NULL, 'FLAG'), ('COV-UTIL-TARGET', '0.8', 'RATIO')
            ) AS fixture(rule_id, value, unit)
        """, (fixture.tenant,))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 18)", (fixture.tenant,))
        conn.execute("UPDATE schedules SET location_id=18 WHERE schedule_id=%s", (fixture.other,))
        conn.execute("UPDATE shifts SET location_id=18 WHERE schedule_id=%s", (fixture.other,))
        conn.commit()
        yield fixture
        conn.execute("DELETE FROM tenants WHERE id=%s", (fixture.tenant,))


def review(market, schedule=None):
    with psycopg.connect(DSN) as conn:
        open_session_context(conn, role="app_ro", tenant_id=market.tenant)
        return publication.preflight(conn, str(market.tenant), schedule or market.schedule)["review"]


def publish(market, reviewed, schedule=None):
    with psycopg.connect(DSN) as conn:
        open_session_context(conn, role="app_rw", tenant_id=market.tenant)
        return publication.publish(conn, str(market.tenant), str(market.actor), schedule or market.schedule, reviewed)


# spec: F74.ac12
def test_preflight_identifies_review(market):
    assert review(market) == {
        "revision": 1, "location_id": 17, "week_start": "2027-01-04",
        "baseline_schedule_id": None, "baseline_version": None,
    }


# spec: F74.ac14
def test_edit_committed_while_publication_waits_requires_review(market):
    from api.schedule_edit import edit_assignment

    reviewed = review(market)
    barrier = Barrier(2)
    original_lock = publication.lock_store_week

    def wait_for_editor(*args):
        barrier.wait(timeout=10)
        original_lock(*args)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(DSN) as editor:
            open_session_context(editor, role="app_rw", tenant_id=market.tenant)
            target = publication._target(editor, market.schedule)
            original_lock(editor, str(market.tenant), target)
            edit_assignment(editor, str(market.tenant), str(market.editor), market.schedule, 1,
                            operation="remove", assignment=(market.shift, 11))
            with patch.object(publication, "lock_store_week", side_effect=wait_for_editor):
                future = pool.submit(publish, market, reviewed)
                barrier.wait(timeout=10)
                editor.commit()
                with pytest.raises(publication.PublicationError) as caught:
                    future.result(timeout=15)
        assert caught.value.detail["code"] == "stale_review"
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schedule_versions WHERE tenant_id=%s", (market.tenant,)).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM schedule_notifications WHERE tenant_id=%s", (market.tenant,)).fetchone() == (0,)
    assert publish(market, review(market))["changed"]


# spec: F74.ac15
def test_baseline_changed_after_preflight_conflicts(market):
    reviewed = review(market)
    replacement, _ = market.draft(employee=12)
    market.conn.commit()
    publish(market, review(market, replacement), replacement)
    with pytest.raises(publication.PublicationError) as caught:
        publish(market, reviewed)
    assert caught.value.detail["code"] == "stale_review"
    assert publish(market, review(market))["version"] == 2


# spec: F74.ac15
def test_baseline_is_rechecked_after_waiting_for_publication_lock(market):
    reviewed = review(market)
    replacement, _ = market.draft(employee=12)
    market.conn.commit()
    replacement_review = review(market, replacement)
    barrier = Barrier(2)
    original_lock = publication.lock_store_week

    with ThreadPoolExecutor(max_workers=1) as pool, psycopg.connect(DSN) as holder:
        open_session_context(holder, role="app_rw", tenant_id=market.tenant)
        original_lock(holder, str(market.tenant), publication._target(holder, market.schedule))

        def wait_for_holder(conn, *args):
            if conn is not holder:
                barrier.wait(timeout=10)
            original_lock(conn, *args)

        with patch.object(publication, "lock_store_week", side_effect=wait_for_holder):
            future = pool.submit(publish, market, reviewed)
            barrier.wait(timeout=10)
            publication.publish(holder, str(market.tenant), str(market.editor), replacement, replacement_review)
            holder.commit()
            with pytest.raises(publication.PublicationError) as caught:
                future.result(timeout=15)
    assert caught.value.detail["code"] == "stale_review"


# spec: F74.ac17
def test_lost_response_retry_and_superseded_retry_preserve_result(market):
    reviewed = review(market)
    first = publish(market, reviewed)
    retry = publish(market, reviewed)
    assert not retry["changed"]
    assert (first["version"], first["published_at"]) == (retry["version"], retry["published_at"])
    replacement, _ = market.draft(employee=12)
    market.conn.commit()
    publish(market, review(market, replacement), replacement)
    assert publish(market, reviewed)["version"] == first["version"]
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schedule_versions WHERE schedule_id=%s", (market.schedule,)).fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM schedule_notifications WHERE schedule_id=%s", (market.schedule,)).fetchone() == (1,)
    with pytest.raises(publication.PublicationError):
        publish(market, {**reviewed, "revision": 2})


# spec: F74.ac17
def test_superseded_unpublished_draft_is_not_a_successful_retry(market):
    reviewed = review(market)
    market.conn.execute("UPDATE schedules SET status='superseded' WHERE schedule_id=%s", (market.schedule,))
    market.conn.commit()
    with pytest.raises(publication.PublicationError) as caught:
        publish(market, reviewed)
    assert caught.value.status == 409


# spec: F74.ac17
def test_retry_returns_original_result_after_open_shift_publication(market):
    reviewed = review(market)
    first = publish(market, reviewed)
    # Open-shift confirmation writes another immutable version on the SAME schedule.
    with psycopg.connect(DSN) as conn:
        open_session_context(conn, role="app_rw", tenant_id=market.tenant)
        target = publication._target(conn, market.schedule)
        publication.lock_store_week(conn, str(market.tenant), target)
        snapshot = publication._snapshot(publication._assignments(conn, market.schedule))
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        publication.write_publication(conn, target, str(market.editor), now, 2, snapshot, snapshot)
    retry = publish(market, reviewed)
    assert (retry["version"], retry["published_at"], retry["published_by"]) == (
        first["version"], first["published_at"], first["published_by"],
    )
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schedule_versions WHERE schedule_id=%s", (market.schedule,)).fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM schedule_notifications WHERE schedule_id=%s", (market.schedule,)).fetchone() == (2,)


# spec: F74.ac18
def test_concurrent_stores_publish_independent_baselines(market):
    reviews = [review(market), review(market, market.other)]
    barrier = Barrier(2)
    original_lock = publication.lock_store_week

    def simultaneous(*args):
        barrier.wait(timeout=10)
        original_lock(*args)

    with patch.object(publication, "lock_store_week", side_effect=simultaneous), ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(publish, market, checked, schedule)
                   for checked, schedule in zip(reviews, (market.schedule, market.other), strict=True)]
        results = [future.result(timeout=20) for future in futures]
    assert [(result["location_id"], result["version"]) for result in results] == [(17, 1), (18, 1)]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
