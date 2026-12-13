"""CS-114 reviewed publication on committed fixtures and independent DB sessions."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest

from api import schedule_publish as publication
from data_access.session import open_session_context
from test import test_cs078_publish as fixtures

DSN = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="Requires disposable migrated PostgreSQL")


@pytest.fixture
def market():
    with psycopg.connect(DSN) as conn:
        fixture = fixtures.SchedulePublicationTests()
        fixture.conn = conn
        fixture.tenant = uuid4()
        fixture.actor = fixture.seed(fixture.tenant)
        fixture.schedule, fixture.shift = fixture.draft()
        fixture.other, _ = fixture.draft(employee=12)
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
            edit_assignment(editor, str(market.tenant), str(market.actor), market.schedule, 1,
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
