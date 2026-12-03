"""Expire due open-shift reservations for an explicit, bounded tenant allowlist.

An operator scheduler (for example an n8n cron workflow) invokes this entrypoint
once per tick. It expires one bounded batch of due pending reservations for each
tenant in a narrow, operator-configured allowlist and exits. It never discovers
tenants on its own: request/environment input selects only from the explicit
allowlist, and each invocation performs bounded work.

Single tenant:
    DATABASE_URL=<operations-dsn> python -m scripts.expire_open_shift_reservations \
        --tenant-id <uuid> --limit 100

Allowlist (one batch per tenant, isolated transactions):
    DATABASE_URL=<operations-dsn> python -m scripts.expire_open_shift_reservations \
        --tenant-id <uuid-a> --tenant-id <uuid-b> --limit 100

Allowlist from the environment (operator scheduler sets one variable):
    DATABASE_URL=<operations-dsn> OPEN_SHIFT_EXPIRY_TENANTS="<uuid-a>,<uuid-b>" \
        python -m scripts.expire_open_shift_reservations --limit 100
"""

import argparse
import os
import sys
from uuid import UUID

import psycopg

from data_access.session import SessionContextError, execute_statement, tenant_session

MAX_BATCH = 500
# Hard ceiling on tenants touched per invocation. Bounds total work and forces an
# operator to split an oversized allowlist rather than run an unbounded sweep.
MAX_TENANTS = 100
ENV_ALLOWLIST = "OPEN_SHIFT_EXPIRY_TENANTS"

def expire_batch(dsn: str, tenant_id: UUID, limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError(f"Limit must be between 1 and {MAX_BATCH}.")
    with tenant_session(dsn, role="app_rw", tenant_id=tenant_id) as conn:
        # The update, audit and employee notification all commit as one transaction.
        # Skip active claim decisions rather than holding up a foreground confirmation.
        count, = execute_statement(conn, """
            WITH due AS (
                SELECT id FROM open_shift_claims
                WHERE tenant_id=app_current_tenant() AND status='pending'
                  AND expires_at <= statement_timestamp()
                ORDER BY expires_at,id
                LIMIT %s FOR UPDATE SKIP LOCKED
            ), expired AS (
                UPDATE open_shift_claims AS c SET status='expired'
                FROM due
                WHERE c.tenant_id=app_current_tenant() AND c.id=due.id AND c.status='pending'
                RETURNING c.id
            )
            SELECT count(*) FROM expired
        """, (limit,)).fetchone()
    return count


def resolve_allowlist(cli_tenants, env_value):
    """Build the explicit, de-duplicated tenant allowlist.

    CLI ``--tenant-id`` values take precedence; otherwise the comma/whitespace
    separated ``OPEN_SHIFT_EXPIRY_TENANTS`` environment value is parsed. Every
    entry must be a valid UUID. Returns the ordered unique list, or raises
    ``ValueError`` on an empty or malformed allowlist.
    """
    if cli_tenants:
        raw = [str(t) for t in cli_tenants]
    else:
        raw = [token for token in (env_value or "").replace(",", " ").split() if token]
    if not raw:
        raise ValueError(
            f"No tenant allowlist. Pass --tenant-id or set {ENV_ALLOWLIST} to an explicit UUID list."
        )
    ordered = []
    seen = set()
    for position, token in enumerate(raw, start=1):
        try:
            tenant = UUID(str(token))
        except (TypeError, ValueError):
            # Redact the raw value: a mistyped allowlist must not echo a possible
            # secret into logs. Report only the position of the offending entry.
            raise ValueError(f"Invalid tenant id in allowlist at position {position}; expected a UUID.") from None
        if tenant not in seen:
            seen.add(tenant)
            ordered.append(tenant)
    return ordered


def expire_allowlist(dsn, tenants, limit, *, out=None, err=None):
    """Expire one bounded batch per tenant in ``tenants`` and report per tenant.

    Each tenant runs in its own transaction, so one tenant's failure neither
    rolls back nor blocks the others (catch-up stays resilient). A single-tenant
    allowlist keeps the original line format for backward compatibility.
    Returns ``True`` when every tenant succeeded.
    """
    # Resolve streams at call time so stdout/stderr redirection is honoured.
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    solo = len(tenants) == 1
    ok = True
    for tenant in tenants:
        label = "" if solo else f" [{tenant}]"
        try:
            count = expire_batch(dsn, tenant, limit)
        except (psycopg.Error, SessionContextError):
            ok = False
            print(f"Reservation expiry failed{label}. Retry after checking the database and tenant scope.",
                  file=err)
            continue
        print(f"Expired reservations{label}: {count}", file=out)
    return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    # Accept the raw string and validate through the redacting resolver, so a
    # mistyped --tenant-id is never echoed by argparse's own error message.
    parser.add_argument("--tenant-id", action="append", dest="tenant_ids", metavar="UUID",
                        help="An allowlisted tenant. Repeat for several; omit to use "
                             f"{ENV_ALLOWLIST}.")
    parser.add_argument("--limit", type=int, default=100,
                        help=f"Max reservations expired per tenant per run (1..{MAX_BATCH}).")
    parser.add_argument("--max-tenants", type=int, default=MAX_TENANTS,
                        help=f"Refuse an allowlist larger than this (1..{MAX_TENANTS}).")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_BATCH:
        parser.error(f"--limit must be between 1 and {MAX_BATCH}.")
    if not 1 <= args.max_tenants <= MAX_TENANTS:
        parser.error(f"--max-tenants must be between 1 and {MAX_TENANTS}.")
    try:
        tenants = resolve_allowlist(args.tenant_ids, os.environ.get(ENV_ALLOWLIST))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if len(tenants) > args.max_tenants:
        print(f"Allowlist has {len(tenants)} tenants; --max-tenants is {args.max_tenants}. "
              "Split the run or raise the bound.", file=sys.stderr)
        return 2
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is required.", file=sys.stderr)
        return 2
    return 0 if expire_allowlist(dsn, tenants, args.limit) else 1


if __name__ == "__main__":
    sys.exit(main())
