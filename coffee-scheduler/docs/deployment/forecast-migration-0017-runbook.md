# Forecast migration 0017 operator runbook (BUG-062)

Migration `0017_cs012_forecast_contract` hardens the `forecasts` table to the F8
output contract (`docs/contracts/forecast-output.md`): eight columns become
`NOT NULL`, the ordered interval `CHECK` is added, the two tenant-composite
foreign keys are added, and the partial unique live-row index is created.

On an **empty** table this is instant. On a **populated** table every one of those
statements scans `forecasts` under an `ACCESS EXCLUSIVE` lock, so a single bad row
would otherwise abort the upgrade with a terse PostgreSQL error. This runbook lets
you find and fix blocking rows **before** the maintenance window, and explains the
bounded-lock, fail-closed behaviour the migration now has.

Scope note: 0017's interval rules mirror only its historical `lower >= 0 AND
lower <= p70 AND p70 <= upper` semantics. PostgreSQL `numeric` accepts `NaN` and
`±Infinity`, which that ordered check lets through; rejecting non-finite intervals
is a **separate** later migration (0021/0024, BUG-065/BUG-067) with its own
preflight. This runbook covers 0017 only.

## 1. Run the read-only preflight (ahead of the window)

The preflight only counts rows — it writes nothing and reads no row contents, so it
is safe to run against a live database at any time. It reports, per rule, how many
rows would block 0017.

### Ownership / role requirement (read this first)

`forecasts` has `FORCE ROW LEVEL SECURITY` plus the `soft_delete_hidden`
RESTRICTIVE policy (migration 0013). A session connected as `app_rw` or `app_ro`
sees **only its own tenant's live rows**, so its counts would omit other tenants'
and soft-deleted rows and report a falsely clean result.

This is now **enforced, not just advised**: both the operator helper and the
migration gate read their counts with `row_security = off`. A superuser/`BYPASSRLS`
owner is not subject to RLS and sees every row; any role that *is* subject to the
`forecasts` policies instead gets PostgreSQL error `42501` ("query would be affected
by row-level security policy for table \"forecasts\""). The helper re-raises that as
`PreflightUnsafeError` **with no counts attached**, so a partial RLS-scoped aggregate
never reaches an ordinary role.

Run the preflight as the **migration owner** — the superuser Alembic migrates as
(`DATABASE_URL`, e.g. `coffeeshop`) — or another `BYPASSRLS` role. This is the same
identity that runs the migration, so a clean preflight here means a clean gate at
upgrade. If you instead see `PreflightUnsafeError` / `42501`, you are connected as a
tenant-scoped role: reconnect as the owner rather than trusting the result.

### Python (matches the migration's own gate exactly)

```python
import os, psycopg
from db.forecast_preflight import preflight_findings, format_findings

url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
with psycopg.connect(url) as conn:          # connect as the owner / a BYPASSRLS role
    findings = preflight_findings(conn)
print(format_findings(findings))
```

A clean database prints `forecasts preflight clean: 0 blocking rows for migration
0017` and `findings` is empty. Otherwise each line is `rule_id: N row(s) — reason`.

### Rules and what each means

| `rule_id` | Meaning | How to correct (owner, ordinary SQL) |
| --- | --- | --- |
| `not_null:<column>` | Rows where that column (one of the eight) is `NULL`. One rule per column, so every gap shows at once. | Populate the real value, or **hard-delete** the row (`DELETE FROM forecasts WHERE …`) if it is truly obsolete. Soft-deleting does **not** help — see the note below. |
| `interval:lower_negative` | `lower < 0`. | Correct `lower` to the true non-negative bound. |
| `interval:lower_gt_p70` | `lower > p70`. | Correct the offending bound so `lower <= p70`. |
| `interval:p70_gt_upper` | `p70 > upper`. | Correct the offending bound so `p70 <= upper`. |
| `fk:taxonomy_version` | `(tenant_id, taxonomy_version)` is absent from `taxonomy_meta` for the **same tenant** (a version that exists only under another tenant still fails). | Register the taxonomy version for that tenant, or correct the row's `taxonomy_version`. |
| `fk:product_category` | `(tenant_id, product_category)` is absent from `throughput_standards` for the same tenant. | Add the category to that tenant's `throughput_standards`, or correct the row's `product_category`. |
| `dup:live_key` | Count of **excess** live rows sharing `(tenant_id, location_id, product_category, forecast_hour, model_version)`. Soft-deleted duplicates are allowed and never counted. | Keep the authoritative row; soft-delete the duplicates (`SET deleted_at = now()`). |

**Soft-delete only resolves `dup:live_key`.** Setting `deleted_at` removes a row from
the *live-uniqueness* index (the only rule whose definition says "live"), so it clears
a duplicate. It does **not** exempt a row from the `NOT NULL`, interval `CHECK`, or
foreign-key constraints: those are plain table constraints that apply to every row
regardless of `deleted_at`, so `SET NOT NULL` and the `ADD CONSTRAINT` scans still see
soft-deleted rows. A soft-deleted row with a `NULL` required column, a bad interval, or
a dangling FK will still block 0017 — correct the values or hard-delete it.

The migration **never** backfills, deletes, or quarantines data for you — correction
is always an explicit owner action, so you keep control of what the data means.

## 2. Correct, then confirm retry readiness

1. Apply the corrections above as the owner, one rule at a time.
2. Re-run the preflight from step 1. Proceed only when it reports **clean**.
   Because the migration's in-transaction gate uses the identical rules, a clean
   preflight is your confirmation that the upgrade will pass its own check.

**Snapshot and race limitations.** The preflight is a point-in-time snapshot taken
by a separate, earlier transaction than the migration. It cannot bind writers that
land *after* it: a writer can insert a blocking row (a `NULL`, a bad interval, a
dangling FK, or a new live duplicate) between your clean preflight and the upgrade.
That is expected and safe — the migration re-runs the identical gate inside its own
transaction, so such a late row makes the upgrade fail closed and roll back atomically
(see §3), not slip through. The operator preflight is for *fixing data ahead of the
window*, not a guarantee the window will be clean; to narrow the race, run it close to
the upgrade and quiesce writers during the maintenance window.

## 3. Run the migration (bounded lock, fail-closed, atomic)

```sh
cd db && alembic upgrade 0017      # or `upgrade head` to continue the chain
```

What the migration does, in Alembic's single transaction:

1. `SET LOCAL lock_timeout = '5s'` — bounds lock *acquisition*. If a long-running
   reader holds the table, the upgrade **aborts within ~5s** with `canceling
   statement due to lock timeout` instead of stalling the deployment.
2. `SET LOCAL row_security = off` — makes the gate fail closed for a mis-privileged
   runner (see the ownership section). On the normal superuser path it is a no-op.
3. Runs the same preflight as a PL/pgSQL gate. If any rule matches it raises
   `BUG-062 preflight: forecasts has rows that block migration 0017: <rule=count, …>`
   (SQLSTATE `check_violation`) **before any DDL**.
4. Applies the `NOT NULL` / `CHECK` / FK / unique-index DDL.

Because all steps share one transaction, **any** failure — lock timeout, the RLS
guard, the preflight, or a data race that dirties the table after your preflight —
rolls back with **no partial DDL, no leftover invalid index, and no lost rows**. The
revision stays at `0016`. Fix the cause (free the lock, or correct the row the error
names) and simply re-run; the retry is safe.

**`lock_timeout` is per-lock, not a total budget.** It caps how long *each individual*
lock acquisition waits. This migration takes the table's `ACCESS EXCLUSIVE` lock more
than once (the `ALTER TABLE` statements and the `CREATE UNIQUE INDEX` each acquire it),
so the total time spent waiting on locks can be a multiple of 5s. More importantly, it
does **not** bound work done *after* a lock is granted: once `ACCESS EXCLUSIVE` is held,
the `NOT NULL`/`CHECK`/FK scans and the index build run to completion with no timeout.
On a large table schedule a maintenance window accordingly; during it ordinary reads
and writes to `forecasts` are blocked until the upgrade commits or aborts. (To also cap
a runaway scan, an operator may set a session `statement_timeout` before invoking the
migration; this migration does not set one, to avoid aborting a legitimately long build.)

## 4. Verify after upgrade

```sql
-- as the owner
SELECT to_regclass('public.forecasts_live_key_uniq') IS NOT NULL AS index_ok,
       (SELECT count(*) FROM pg_constraint
        WHERE conname IN ('forecasts_interval_valid',
                          'forecasts_taxonomy_version_fkey',
                          'forecasts_product_category_fkey')) AS constraints_ok;
```

Expect `index_ok = true` and `constraints_ok = 3`. New writes that violate any rule
are now rejected at the database.

## 5. Installations already past 0017

If `SELECT version_num FROM alembic_version;` is already `0017` or higher, the
contract is installed — do **not** downgrade production to re-run it. The preflight
is still safe to run read-only for an audit, but on a table that is already at the
contract it will always report clean (the constraints forbid the rows it looks for).

## Reversibility

`alembic downgrade 0016` drops the unique index, both foreign keys, the interval
check, and the eight `NOT NULL` markers, and keeps every row. The final object
names and definitions are identical across a `0016 → 0017 → 0016 → 0017` round-trip
(enforced by `test/test_bug062_forecast_migration_0017.py` and
`test/test_migrations_roundtrip.py`).
