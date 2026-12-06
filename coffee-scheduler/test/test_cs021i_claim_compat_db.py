"""CS-021i — claim confirmation stays compatible with a migration-0057 schema (real PgBouncer).

The CS-021i code may run against a database that is still at 0057, where the duty producer's
``record_minor_duty_assignment_provenance`` function and the canonical roster tables do not exist.
There, no canonical duty source can exist, so a permitted station-less claim must still confirm.
The same flow must confirm on 0058 too.

DESTRUCTIVE: this test COMMITS the real 0058 downgrade (to the 0057 schema) and upgrades back. It
therefore runs only against a disposable database dedicated to schema tests and only when opted in:

    DATABASE_URL=...  DATABASE_URL_POOLED=<PgBouncer transaction pool for the same database> \
    CS021I_DESTRUCTIVE_SCHEMA_TESTS=1 python3 -m pytest test/test_cs021i_claim_compat_db.py -q
"""

import os
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "test"))

import test_cs079_open_shifts as cs079  # noqa: E402

from api.open_shifts import OpenShiftPost  # noqa: E402

# The CS-079 disposable tenant/claimant fixtures, reused unchanged.
market = cs079.market
claimant_pair = cs079.claimant_pair
_seed_claim_policy = cs079._seed_claim_policy

DSN = os.environ.get("DATABASE_URL")
POOLED = os.environ.get("DATABASE_URL_POOLED") or os.environ.get("GATEWAY_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (DSN and POOLED and os.environ.get("CS021I_DESTRUCTIVE_SCHEMA_TESTS") == "1"),
    reason="requires a disposable PostgreSQL + PgBouncer pair and CS021I_DESTRUCTIVE_SCHEMA_TESTS=1",
)
MIGRATION = "db.migrations.versions.0058_cs021i_duty_producer"
PROVENANCE = "public.record_minor_duty_assignment_provenance(uuid,integer)"


def _schema(revision):
    """Commit the real 0058 downgrade/upgrade body and stamp the revision."""
    migration = import_module(MIGRATION)
    with psycopg.connect(DSN) as conn, patch.object(migration.op, "execute", conn.execute):
        (migration.downgrade if revision == "0057" else migration.upgrade)()
        conn.execute("UPDATE alembic_version SET version_num = %s", (revision,))


def _provisioned():
    with psycopg.connect(DSN) as conn:
        return conn.execute("SELECT to_regprocedure(%s) IS NOT NULL, "
                            "to_regclass('public.station_duty_roster_versions') IS NOT NULL",
                            (PROVENANCE,)).fetchone()


def _claim(market, claimant_pair):
    repo, tenant, _, manager, schedule, shift = market
    with psycopg.connect(DSN) as conn:  # an open first-come vacancy with no station
        version, = conn.execute("SELECT version FROM schedules WHERE schedule_id = %s", (schedule,)).fetchone()
        assert conn.execute("SELECT station_id FROM shifts WHERE shift_id = %s", (shift,)).fetchone() == (None,)
    opening = repo.post_open_shift(str(tenant), str(manager), shift, OpenShiftPost(expected_version=version))
    return repo.claim_open_shift(str(tenant), str(claimant_pair[0]), 11, opening["id"], uuid4(), None)


@pytest.mark.parametrize("revision", ["0057", "0058"])
# spec: F19.ac50 — a permitted adult station-less claim confirms through the pooled gateway on 0057 and 0058.
def test_pooled_station_less_claim_confirms_on_0057_and_0058(market, claimant_pair, revision):
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0058",)
    _seed_claim_policy(market)
    if revision == "0057":
        _schema("0057")
    try:
        assert _provisioned() == ((False, False) if revision == "0057" else (True, True))
        confirmed = _claim(market, claimant_pair)
        assert confirmed["status"] == "confirmed", confirmed
        assert confirmed["confirmed_version"] == 2
        _, tenant, _, _, _, shift = market
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT employee_id FROM shift_assignments WHERE tenant_id = %s AND shift_id = %s",
                                (tenant, shift)).fetchall() == [(11,)]
            if revision == "0058":  # station-less: nothing to record, and nothing recorded
                assert conn.execute("SELECT count(*) FROM minor_duty_assignment_provenance WHERE tenant_id = %s",
                                    (tenant,)).fetchone() == (0,)
    finally:
        if revision == "0057":
            _schema("0058")
    assert _provisioned() == (True, True)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
