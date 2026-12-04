"""BUG-062: read-only preflight for migration 0017 on a populated ``forecasts`` table.

Migration ``0017_cs012_forecast_contract`` hardens ``forecasts`` to the F8 output
contract: it sets eight columns ``NOT NULL``, adds the ordered interval ``CHECK``,
adds the two tenant-composite foreign keys, and creates the partial unique
live-row index. On an empty table those statements are trivial; on a *populated*
table each one scans the table under ``ACCESS EXCLUSIVE`` and raises a terse
PostgreSQL error (``column "p70" contains null values``) that does not tell an
operator how many rows, which rule, or how to fix it.

This module is the single source of truth for *every* reason a row would block
0017. The migration builds its fail-closed preflight from :func:`build_preflight_plpgsql`
so the check it runs before any DDL is exactly the check an operator runs ahead of
the maintenance window via :func:`preflight_findings`. Keeping both sides derived
from :data:`RULES` means the runbook, the migration, and the operator API can never
drift (test/SKILL.md D5).

Semantics are pinned to *historical 0017*, not the later finite-value hardening:

* The interval rules mirror the negation of 0017's ``lower >= 0 AND lower <= p70
  AND p70 <= upper``. PostgreSQL ``numeric`` ordering treats ``NaN`` as equal to
  itself and greater than every ordinary number, so ``(NaN, NaN, NaN)``,
  ``(0, NaN, NaN)`` and ``(0, 1, Infinity)`` *satisfy* that ordered CHECK and 0017
  accepts them. These rules therefore do **not** flag those rows; rejecting
  non-finite intervals is migration 0021/0024's job (BUG-065/BUG-067), called out
  separately so the two preflights stay distinct.
* A ``CHECK`` is violated only when it evaluates FALSE, so a NULL column never
  trips an interval rule — the matching ``not_null`` rule owns that row.

Ownership / RLS requirement (enforced, not just advised): ``forecasts`` has
``FORCE ROW LEVEL SECURITY`` plus the ``soft_delete_hidden`` RESTRICTIVE policy
(0013). A caller that runs this preflight through ``app_rw``/``app_ro`` would see
only its own tenant's live rows and get a falsely clean report. Both the operator
helper (:func:`preflight_findings`) and the migration gate read the counts with
``row_security`` forced ``off``, so an RLS-subject role raises ``42501`` and
fails closed instead of under-counting. Run both as the migration owner (the
superuser Alembic migrates as) or another ``BYPASSRLS`` role so every tenant's
rows, soft-deleted rows included, are counted. See
docs/deployment/forecast-migration-0017-runbook.md.
"""
from __future__ import annotations

from dataclasses import dataclass

# The eight columns 0017 sets NOT NULL, in the order the migration lists them.
NOT_NULL_COLUMNS = (
    "location_id",
    "product_category",
    "forecast_hour",
    "p70",
    "lower",
    "upper",
    "model_version",
    "taxonomy_version",
)

# The partial unique live-row index key (0017): WHERE deleted_at IS NULL.
LIVE_KEY_COLUMNS = (
    "tenant_id",
    "location_id",
    "product_category",
    "forecast_hour",
    "model_version",
)


@dataclass(frozen=True)
class Rule:
    """One reason a ``forecasts`` row blocks migration 0017.

    ``count_sql`` is a scalar subquery (no trailing semicolon) returning the number
    of offending rows; it is embedded both in the operator API's one round-trip
    report and in the migration's PL/pgSQL preflight.
    """

    rule_id: str
    description: str
    count_sql: str


def _build_rules() -> tuple[Rule, ...]:
    rules: list[Rule] = []

    # NOT NULL — one independent rule per column so operators see every gap at once,
    # rather than only the first column SET NOT NULL happens to reach.
    for column in NOT_NULL_COLUMNS:
        rules.append(
            Rule(
                rule_id=f"not_null:{column}",
                description=f"rows where {column} is NULL (0017 sets it NOT NULL)",
                count_sql=f"SELECT count(*) FROM forecasts f WHERE f.{column} IS NULL",
            )
        )

    # Interval ordering + minimum — the exact negation of 0017's ordered CHECK,
    # per inequality. `< 0`, `>` are FALSE for the NaN/Infinity rows 0017 accepts,
    # so those stay with migration 0021 (see module docstring).
    interval_rules = (
        ("interval:lower_negative", "lower < 0", "f.lower < 0"),
        ("interval:lower_gt_p70", "lower > p70", "f.lower > f.p70"),
        ("interval:p70_gt_upper", "p70 > upper", "f.p70 > f.upper"),
    )
    for rule_id, label, predicate in interval_rules:
        rules.append(
            Rule(
                rule_id=rule_id,
                description=f"rows where {label} (violates 0017 interval CHECK)",
                count_sql=f"SELECT count(*) FROM forecasts f WHERE {predicate}",
            )
        )

    # Tenant-composite foreign keys (MATCH SIMPLE): a non-NULL value is a violation
    # unless the SAME key exists for the SAME tenant. A taxonomy_version/category that
    # exists only under another tenant still fails the composite FK.
    rules.append(
        Rule(
            rule_id="fk:taxonomy_version",
            description="rows whose (tenant_id, taxonomy_version) is absent from taxonomy_meta",
            count_sql=(
                "SELECT count(*) FROM forecasts f WHERE f.taxonomy_version IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM taxonomy_meta t "
                "WHERE t.tenant_id = f.tenant_id AND t.taxonomy_version = f.taxonomy_version)"
            ),
        )
    )
    rules.append(
        Rule(
            rule_id="fk:product_category",
            description="rows whose (tenant_id, product_category) is absent from throughput_standards",
            count_sql=(
                "SELECT count(*) FROM forecasts f WHERE f.product_category IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM throughput_standards ts "
                "WHERE ts.tenant_id = f.tenant_id AND ts.product_category = f.product_category)"
            ),
        )
    )

    # Duplicate live identity — excess live rows sharing the full index key. Soft-deleted
    # rows (deleted_at IS NOT NULL) are excluded, matching the partial index's WHERE, so
    # a soft-deleted duplicate is allowed. A NULL in any key column can never collide in
    # the unique index, so such rows are excluded here too (their NULLs are the not_null
    # rules' concern). The count is the number of rows beyond the first in each group.
    non_null_key = " AND ".join(f"f.{col} IS NOT NULL" for col in LIVE_KEY_COLUMNS if col != "tenant_id")
    group_key = ", ".join(f"f.{col}" for col in LIVE_KEY_COLUMNS)
    rules.append(
        Rule(
            rule_id="dup:live_key",
            description="excess live rows sharing (tenant_id, location_id, product_category, forecast_hour, model_version)",
            count_sql=(
                "SELECT COALESCE(sum(cnt - 1), 0)::bigint FROM ("
                "SELECT count(*) AS cnt FROM forecasts f "
                f"WHERE f.deleted_at IS NULL AND {non_null_key} "
                f"GROUP BY {group_key} HAVING count(*) > 1) g"
            ),
        )
    )

    return tuple(rules)


RULES: tuple[Rule, ...] = _build_rules()


@dataclass(frozen=True)
class Finding:
    """A rule that matched at least one offending row. Carries counts only — never
    row contents — so a report is safe to paste into a ticket or log."""

    rule_id: str
    description: str
    count: int


class PreflightUnsafeError(RuntimeError):
    """The connection cannot see every row, so its counts would be a false clean.

    Raised when the preflight runs on a connection subject to row-level security on
    ``forecasts`` (an ordinary ``app_rw``/``app_ro`` role). The error carries no
    counts — a partial, RLS-scoped aggregate must never reach an ordinary role.
    """


def preflight_findings(conn) -> list[Finding]:
    """Read-only preflight: return one :class:`Finding` per rule with a non-zero count.

    ``conn`` is any psycopg connection positioned on the forecasts schema (revision
    0016 or later). No rows are written and no row data is read — only aggregate
    counts.

    Fail-closed ownership enforcement: the counts are read with ``row_security``
    forced ``off``. A superuser/``BYPASSRLS`` owner is not subject to RLS, so it sees
    every tenant's rows (soft-deleted included) and the counts are complete. Any other
    role *is* subject to the ``forecasts`` policies, and with ``row_security = off``
    PostgreSQL raises ``42501`` rather than silently returning only that role's own
    tenant's live rows — which would under-count and report a false clean (the bug
    Codex reproduced). That error is re-raised as :class:`PreflightUnsafeError` with
    no counts attached. Run the preflight as the migration owner; see
    docs/deployment/forecast-migration-0017-runbook.md.

    Connection state is preserved (BUG-083). The entire read runs inside
    ``conn.transaction(force_rollback=True)``, so on *every* path — success, the
    42501 refusal, or any other error — the transaction (or, inside a caller's
    ambient transaction, the savepoint) is rolled back. That reverts the transaction-
    scoped ``SET LOCAL row_security`` with no need to read or restore it by hand, and
    because the preflight only reads, nothing of value is discarded. A fresh
    non-autocommit connection that was IDLE is left IDLE (the helper does not open a
    lingering transaction); a caller already in a transaction keeps that transaction
    open with its prior work intact. The helper never commits or rolls back the
    caller's own work, only its own subtransaction.
    """
    import psycopg  # local import keeps the SQL builders importable without a driver

    # One round-trip: a single SELECT yields (rule_id, count) for every rule.
    union = "\nUNION ALL\n".join(
        f"SELECT {_sql_literal(rule.rule_id)} AS rule_id, ({rule.count_sql}) AS n"
        for rule in RULES
    )
    counts: dict[str, int] = {}
    try:
        with conn.transaction(force_rollback=True), conn.cursor() as cur:
            cur.execute("SET LOCAL row_security = off")
            cur.execute(union)
            for rule_id, n in cur.fetchall():
                counts[rule_id] = int(n)
    except psycopg.errors.InsufficientPrivilege as exc:
        raise PreflightUnsafeError(
            "forecasts preflight refused: this connection is subject to row-level "
            "security on forecasts, so its counts would omit other tenants' and "
            "soft-deleted rows and report a false clean. Run the preflight as the "
            "migration owner (the superuser Alembic migrates as) or another BYPASSRLS "
            "role. See docs/deployment/forecast-migration-0017-runbook.md."
        ) from exc
    return [
        Finding(rule.rule_id, rule.description, counts[rule.rule_id])
        for rule in RULES
        if counts.get(rule.rule_id, 0) > 0
    ]


def format_findings(findings: list[Finding]) -> str:
    """Human-readable one-line-per-rule summary, counts only."""
    if not findings:
        return "forecasts preflight clean: 0 blocking rows for migration 0017"
    lines = [f"  {f.rule_id}: {f.count} row(s) — {f.description}" for f in findings]
    return "forecasts preflight found blocking rows for migration 0017:\n" + "\n".join(lines)


def _sql_literal(text: str) -> str:
    """Quote a trusted internal identifier string for inline SQL. Rule ids are
    module constants, never user input; this just escapes the single quote."""
    return "'" + text.replace("'", "''") + "'"


def build_preflight_plpgsql() -> str:
    """PL/pgSQL ``DO`` block for the migration: count every rule, and RAISE a single
    actionable, per-rule message (no row data) before any DDL if any rule matches.

    The migration embeds this so its fail-closed gate is byte-identical in intent to
    :func:`preflight_findings`. The ``check_violation`` SQLSTATE matches the later
    0024 preflight so operators see a consistent failure class.
    """
    checks = "\n".join(
        f"  n := ({rule.count_sql});\n"
        f"  IF n > 0 THEN findings := findings || format('%s=%s', {_sql_literal(rule.rule_id)}, n); END IF;"
        for rule in RULES
    )
    return f"""
DO $preflight$
DECLARE
  n bigint;
  findings text[] := ARRAY[]::text[];
BEGIN
{checks}
  IF array_length(findings, 1) > 0 THEN
    RAISE EXCEPTION
      'BUG-062 preflight: forecasts has rows that block migration 0017: %. '
      'Correct the data as the table owner and retry; see '
      'docs/deployment/forecast-migration-0017-runbook.md.',
      array_to_string(findings, ', ')
      USING ERRCODE = 'check_violation';
  END IF;
END
$preflight$;
"""
