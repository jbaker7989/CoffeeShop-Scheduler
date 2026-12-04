"""CS-012: harden the forecasts table to the F8 output contract.

BUG-062: on a *populated* table each statement below scans ``forecasts`` under an
``ACCESS EXCLUSIVE`` lock. Two problems made this unsafe for operators:

* A blocking row (a NULL column, an out-of-order interval, a dangling tenant FK,
  a live duplicate) surfaced only as a terse PostgreSQL error from whichever
  statement happened to scan first — no counts, no rule, no fix guidance.
* The lock acquisition was unbounded, so one long-running reader could stall the
  deployment indefinitely.

The fix keeps the final schema byte-identical (same names, nullability, FK and
partial-index definitions — see docs/contracts/forecast-output.md and
test/test_migrations_roundtrip.py) and changes only *how* the upgrade is reached:

1. ``SET LOCAL lock_timeout`` bounds the metadata-lock acquisition. If a reader
   holds the table, the upgrade aborts quickly instead of stalling; because the
   whole upgrade stays in Alembic's single transaction, that abort rolls back
   with no partial DDL and no leftover invalid index, so a retry is safe.
2. A read-only preflight (the shared :mod:`db.forecast_preflight` rules, so the
   in-migration gate and the operator's ahead-of-window check can never drift)
   runs *before* any DDL and RAISEs one actionable, per-rule, counts-only message
   if the populated data would block the upgrade. The gate reads its counts with
   ``row_security = off`` so a role subject to the ``forecasts`` RLS policies fails
   closed (``42501``) instead of counting only its own tenant to a false clean —
   the same enforcement the operator helper applies.

The scans and index build still run under ``ACCESS EXCLUSIVE`` within the
transaction — an explicit bounded maintenance-window approach — so plan for a
maintenance window on a large table. Operators run the same preflight read-only
beforehand to confirm retry readiness; see docs/deployment/forecast-migration-0017-runbook.md.
This preflight mirrors historical 0017's NULL/ordering semantics only; the later
non-finite hardening is migrations 0021/0024 (BUG-065/BUG-067).
"""
import sys
from pathlib import Path

from alembic import op

# Alembic prepends db/ to the import path; add the scheduler root (as 0013 does)
# so the migration and the operator preflight share one rule catalog.
SCHEDULER_ROOT = Path(__file__).resolve().parents[3]
if str(SCHEDULER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_ROOT))

from db.forecast_preflight import build_preflight_plpgsql  # noqa: E402

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

# lock_timeout bounds *each individual lock acquisition*, not the whole migration:
# a reader holding ACCESS SHARE makes the upgrade abort within this window rather
# than stalling the deployment, and the single surrounding transaction rolls the
# abort back cleanly for a safe retry. It does NOT cap the row scans or index build
# once their lock is held (see the runbook).
#
# BUG-085: SET LOCAL lock_timeout is transaction-scoped, so run under Alembic Operations
# inside a caller's live transaction it would otherwise leak — the upgrade left it at the
# DEFAULT and the downgrade left it at '5s', clobbering a caller that had set e.g. '2s'.
# Capture the caller's exact prior value into a transaction-local placeholder GUC, apply
# the '5s' bound for the DDL's lock acquisition, then restore the exact prior value. All
# transaction-local (set_config is_local=true) so nothing commits and rollback stays safe.
LOCK_TIMEOUT_SAVE_SQL = """
SELECT set_config('bug085.prior_lock_timeout', current_setting('lock_timeout'), true);
SET LOCAL lock_timeout = '5s';
"""
LOCK_TIMEOUT_RESTORE_SQL = """
SELECT set_config('lock_timeout', current_setting('bug085.prior_lock_timeout'), true);
"""

# Fail closed on RLS, exactly as the operator helper does: with row_security off the
# preflight's counts raise 42501 for any role subject to the forecasts policies rather
# than under-counting to a false clean. Alembic migrates as the superuser, which is not
# subject to RLS, so this is a no-op on the normal path; it only hard-fails a run by a
# mis-privileged role.
#
# BUG-083: SET LOCAL is transaction-scoped, and `alembic upgrade` runs every revision in
# ONE transaction, so an unscoped change here would leak row_security=off into 0018+.
# Wrap the read-only preflight in a savepoint and ROLLBACK TO it afterwards: that reverts
# the SET LOCAL (the preflight writes nothing) so later revisions keep the prior value,
# while a preflight RAISE still aborts the whole migration transaction (fail-closed).
PREFLIGHT_RLS_SAVEPOINT = "bug062_preflight_rls"
ROW_SECURITY_SCOPED_SQL = f"""
SAVEPOINT {PREFLIGHT_RLS_SAVEPOINT};
SET LOCAL row_security = off;
"""
ROW_SECURITY_RESTORE_SQL = f"""
ROLLBACK TO SAVEPOINT {PREFLIGHT_RLS_SAVEPOINT};
RELEASE SAVEPOINT {PREFLIGHT_RLS_SAVEPOINT};
"""

# Fail closed before any expensive DDL, with per-rule counts instead of a terse
# "column contains null values". Built from the shared rule catalog.
PREFLIGHT_SQL = build_preflight_plpgsql()


UP_SQL = """
ALTER TABLE forecasts
  ALTER COLUMN location_id SET NOT NULL,
  ALTER COLUMN product_category SET NOT NULL,
  ALTER COLUMN forecast_hour SET NOT NULL,
  ALTER COLUMN p70 SET NOT NULL,
  ALTER COLUMN lower SET NOT NULL,
  ALTER COLUMN upper SET NOT NULL,
  ALTER COLUMN model_version SET NOT NULL,
  ALTER COLUMN taxonomy_version SET NOT NULL;

ALTER TABLE forecasts
  ADD CONSTRAINT forecasts_interval_valid
  CHECK (lower >= 0 AND lower <= p70 AND p70 <= upper);

ALTER TABLE forecasts
  ADD CONSTRAINT forecasts_taxonomy_version_fkey
  FOREIGN KEY (tenant_id, taxonomy_version)
  REFERENCES taxonomy_meta (tenant_id, taxonomy_version);

ALTER TABLE forecasts
  ADD CONSTRAINT forecasts_product_category_fkey
  FOREIGN KEY (tenant_id, product_category)
  REFERENCES throughput_standards (tenant_id, product_category);

CREATE UNIQUE INDEX forecasts_live_key_uniq
  ON forecasts (tenant_id, location_id, product_category, forecast_hour, model_version)
  WHERE deleted_at IS NULL;
"""

DOWN_SQL = """
DROP INDEX IF EXISTS forecasts_live_key_uniq;
ALTER TABLE forecasts DROP CONSTRAINT IF EXISTS forecasts_product_category_fkey;
ALTER TABLE forecasts DROP CONSTRAINT IF EXISTS forecasts_taxonomy_version_fkey;
ALTER TABLE forecasts DROP CONSTRAINT IF EXISTS forecasts_interval_valid;
ALTER TABLE forecasts
  ALTER COLUMN location_id DROP NOT NULL,
  ALTER COLUMN product_category DROP NOT NULL,
  ALTER COLUMN forecast_hour DROP NOT NULL,
  ALTER COLUMN p70 DROP NOT NULL,
  ALTER COLUMN lower DROP NOT NULL,
  ALTER COLUMN upper DROP NOT NULL,
  ALTER COLUMN model_version DROP NOT NULL,
  ALTER COLUMN taxonomy_version DROP NOT NULL;
"""


def upgrade() -> None:
    # Capture the caller's lock_timeout and bound the lock, diagnose blocking rows, then
    # apply the DDL — all in Alembic's single transaction, so any failure rolls back with
    # no partial DDL.
    op.execute(LOCK_TIMEOUT_SAVE_SQL)
    # Scope row_security=off to the read-only preflight only (BUG-083): the savepoint
    # rollback reverts it so revisions 0018+ in this same transaction keep the prior
    # value. lock_timeout was set before the savepoint, so it survives for the DDL below.
    op.execute(ROW_SECURITY_SCOPED_SQL)
    op.execute(PREFLIGHT_SQL)
    op.execute(ROW_SECURITY_RESTORE_SQL)
    op.execute(UP_SQL)
    # BUG-085: restore the caller's EXACT prior lock_timeout (not DEFAULT), so a live
    # caller transaction and any later revisions keep the value they had.
    op.execute(LOCK_TIMEOUT_RESTORE_SQL)


def downgrade() -> None:
    # Same bounded lock on the reversal; dropping the objects also takes ACCESS EXCLUSIVE.
    op.execute(LOCK_TIMEOUT_SAVE_SQL)
    op.execute(DOWN_SQL)
    # BUG-085: restore the caller's exact prior lock_timeout rather than leaving it at 5s.
    op.execute(LOCK_TIMEOUT_RESTORE_SQL)
