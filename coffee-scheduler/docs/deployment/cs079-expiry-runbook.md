# CS-079 open-shift reservation expiry runbook

Configure and operate automated expiration for CS-079 approval reservations.

## What it does

`scripts/expire_open_shift_reservations.py` expires **due** pending open-shift
reservations (`status='pending'` with `expires_at <= statement_timestamp()`).
Each expiry flips the claim to `expired`. The database triggers from migration
`0045` write the append-only audit row (`open_shift.expired`) and the private
employee outcome notice in the same transaction.

There is no in-process scheduler. An external operator scheduler (an n8n cron
workflow, a Kubernetes `CronJob`, or equivalent) invokes this entrypoint on a
tick. Each invocation does bounded work and exits.

## Configuration

| Setting | Source | Notes |
| --- | --- | --- |
| Operations DSN | `DATABASE_URL` (required) | A login that can `SET LOCAL ROLE app_rw`. Exit `2` if unset. |
| Tenant allowlist | `--tenant-id <uuid>` (repeatable) **or** `OPEN_SHIFT_EXPIRY_TENANTS` | Explicit UUID list. CLI wins over the environment variable. The job never discovers tenants on its own. |
| Per-tenant batch size | `--limit` (default `100`, `1..500`) | Max reservations expired per tenant per invocation. |
| Allowlist cap | `--max-tenants` (default `100`, `1..100`) | An allowlist larger than this is refused (exit `2`), never truncated. |

`OPEN_SHIFT_EXPIRY_TENANTS` accepts a comma- or whitespace-separated UUID list.

### Example invocations

```sh
# Single tenant (original form; output stays "Expired reservations: <n>").
DATABASE_URL="$OPERATIONS_DATABASE_URL" \
  python -m scripts.expire_open_shift_reservations --tenant-id "$TENANT_ID" --limit 100

# Explicit allowlist on the command line.
DATABASE_URL="$OPERATIONS_DATABASE_URL" \
  python -m scripts.expire_open_shift_reservations \
    --tenant-id "$FIRST_TENANT_ID" --tenant-id "$SECOND_TENANT_ID" --limit 100

# Allowlist from the environment (the operator scheduler sets one variable).
DATABASE_URL="$OPERATIONS_DATABASE_URL" OPEN_SHIFT_EXPIRY_TENANTS="$FIRST_TENANT_ID,$SECOND_TENANT_ID" \
  python -m scripts.expire_open_shift_reservations --limit 100
```

## Operator scheduler (n8n) integration

No exported workflow ships in this repo (`n8n/` is an empty placeholder). Wire a
cron trigger to a command/exec step that runs the invocation above:

1. **Schedule** — a cron trigger at the cadence your reservation lifetimes
   require (for example every 1–5 minutes). The job is safe to run frequently.
2. **Secrets** — inject `DATABASE_URL` for a dedicated `app_rw` login from the
   scheduler's secret store. Do not bake it into the workflow JSON.
3. **Allowlist** — set `OPEN_SHIFT_EXPIRY_TENANTS`, or template repeated
   `--tenant-id` flags, from the operator-maintained list of enabled tenants.
   Keep it narrow and explicit; adding a tenant here is the enablement switch.
4. **Bounds** — keep `--limit` and `--max-tenants` within the caps above so one
   tick cannot run unbounded. For more than 100 enabled tenants, split across
   several scheduled invocations with disjoint allowlists.
5. **Exit handling** — treat the process exit code as the step result (below).

## Behaviour guarantees

- **Bounded per invocation.** At most `limit` reservations expire per tenant per
  run, and at most `max-tenants` tenants are touched.
- **Catch-up.** A backlog larger than `limit` drains over successive ticks;
  oldest-first (`ORDER BY expires_at, id`) ordering is stable.
- **Idempotent.** A tick with nothing due is a clean no-op (`Expired
  reservations: 0`). Re-running never double-expires or re-notifies.
- **Isolation.** Each tenant runs in its own transaction. One tenant's failure
  is reported and skipped; the remaining tenants still run.
- **No foreground interference.** Rows locked by a live manager decision are
  passed over (`FOR UPDATE SKIP LOCKED`); a later claim can still expire a stale
  reservation when it takes the opening.
- **Redaction.** A malformed allowlist entry is reported by position only
  (`... at position <n>`); the raw value is never echoed, so a mistyped secret
  cannot leak into scheduler logs. This holds for both `--tenant-id` and
  `OPEN_SHIFT_EXPIRY_TENANTS`.

## Exit codes

| Code | Meaning | Scheduler action |
| --- | --- | --- |
| `0` | Every allowlisted tenant processed. | Success. |
| `1` | One or more tenants failed (database/session error). Others still ran. | Alert; the next tick retries. Check DB health and tenant scope. |
| `2` | Configuration error (missing `DATABASE_URL`, empty/malformed/oversized allowlist, out-of-range bound). | Fix configuration; the job did no work. |

`stdout` carries one `Expired reservations ...` line per tenant (for a single
tenant, the original un-suffixed form). Failures print a redacted line to
`stderr`.

## Disable / rollback

- **Disable a tenant** — remove its UUID from the allowlist. No code or schema
  change; the next tick skips it.
- **Disable the job** — pause the scheduler trigger. Reservations then remain
  `pending` past `expires_at`; the foreground claim path still refuses late
  decisions, so no stale reservation can be awarded while the sweep is paused.
- **Schema rollback** — the expiry audit/notice behaviour belongs to migration
  `0045`; follow its downgrade. This job has no state of its own to roll back.

## Verification

Focused tests:

```sh
# Orchestration, bounds, idempotency, catch-up, isolation, redaction (no DB):
python -m pytest test/test_cs079_expiry_job.py -q

# End-to-end batch against disposable PostgreSQL:
DATABASE_URL="$DISPOSABLE_DATABASE_URL" \
  python -m pytest test/test_cs079_open_shifts.py -k expiration -q
```
