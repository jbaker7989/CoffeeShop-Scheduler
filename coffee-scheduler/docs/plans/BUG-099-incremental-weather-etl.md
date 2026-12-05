# BUG-099 — Incremental `--weather-only` ETL entry point

**Created:** 2026-12-05 · relates to [[CS-048]], [[CS-044]] · Feature F44 + F48 · Priority P1

## Problem
`scripts/etl_excel_to_postgres.py` is a whole-snapshot reconciler: after upserting every table it **prunes** each tenant table (`DELETE … WHERE NOT EXISTS (SELECT 1 FROM stage)`, line ~297) and then asserts **`target_count == source_count`** per table (line ~298–300). `weather_hourly`/`weather_daily` are in `BULK_TABLES` and are pruned this way.

The CS-048 n8n weekly job builds only a trailing window and then runs the ETL. Under the current code that would (a) **delete every weather row outside the window** (all prior weeks) via the prune, and (b) even without the prune, **fail the count-equality check** because the accumulated target exceeds the window source. The n8n workflow already calls `--weather-only` (see `n8n/weather_ingest.json`), but the flag does not exist yet, so the job is blocked.

## Goal
Add a `--weather-only` incremental mode that upserts the window's `weather_codes` / `weather_hourly` / `weather_daily`, **skips the prune** for those tables (prior weeks preserved), and verifies by **"every window row is present in the target"** instead of total-count equality. Full-snapshot mode is unchanged.

## Design
`read_snapshot` is monolithic (requires all five workbooks and cross-validates transactions/taxonomy), and the n8n job's `--data-dir` is a temp dir containing **only** `weather_forecast.xlsx`. So the incremental mode needs its own read + load + verify path:

1. **`read_weather_snapshot(data_dir)`** — read only `weather_forecast.xlsx`; build `weather_codes`, `weather_hourly`, `weather_daily` with the same column drops (`day_of_week`, `store_location`) and `with_tenant` as the full path; validate natural-key uniqueness for these three only (no cross-table validation). Raise `ETLValidationError` if `weather_forecast.xlsx` is missing.
2. **`load_weather_increment(database_url, tenant_slug, data_dir, dry_run)`** — connect, resolve tenant, set `tenant_id` on the two tenant-scoped tables, `copy_stage` + `upsert` the three tables, **no prune**, then verify: for each table every staged (window) natural key now exists in the target (`count(target ⋈ stage) == len(source)`); raise if any window row is missing. Returns a `LoadReport` whose `target_counts` are the **window-present** counts (not totals), so `--report-json` stays meaningful. `weather_codes` is global (no tenant scope); `weather_hourly`/`weather_daily` are tenant-scoped in the verify query.
3. **CLI** — `--weather-only` routes to `load_weather_increment`; incompatible with `--include-pii` (weather carries no PII) → error if combined. Full-snapshot path untouched.

### Why this is safe
- Skipping the prune only for an explicit incremental invocation preserves the whole-snapshot reconciliation for the default path (full loads still prune + assert equality exactly as before).
- The incremental verify still fails closed if the upsert didn't land every window row; it just doesn't assume the target equals the window.
- Only the three weather tables are staged in incremental mode, so no other tenant table can be pruned or touched.

## Tests (`coffee-scheduler/test/test_bug099_weather_incremental.py`)
Offline (no DB):
- `read_weather_snapshot` reads a tiny synthetic `weather_forecast.xlsx` and returns exactly the 3 weather tables, applying the column drops; raises when the file is absent.
- `--weather-only` + `--include-pii` is rejected by the CLI.

DB-gated (`@skipUnless(DATABASE_URL)`), reproduced against CI's migrate→ETL→seed Postgres:
- **No prior-week loss:** seed window A (via weather-only), then weather-only window B → all of A's rows still present and B present.
- **Idempotent rerun:** weather-only the same window twice → row counts unchanged, values updated not duplicated.
- **No collateral prune:** pre-seed a `transactions` (or other tenant) row, run weather-only, assert it is untouched (the headline BUG-099 guarantee).
- **Overlapping window updates in place:** re-load an overlapping window with a changed value → value updated, no duplicate key.
- **Missing window row fails closed:** if the upsert path is made to drop a row, the verify raises `ETLValidationError`.

## Rollout
- `n8n/weather_ingest.json` already invokes `--weather-only`; no change needed (the fix makes it runnable).
- Flip **BUG-099 → Fixed**; note **CS-048** n8n activation is now unblocked.
