"""Enforce the explicit global-table access policy (BUG-023).

Global reference data is not tenant-owned and must not be writable from a
tenant-scoped application session. The table classifications are kept here as
an executable migration contract and are checked by BUG-023 tests.
"""

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

GLOBAL_ROOT_TABLES = ("tenants",)
GLOBAL_REFERENCE_TABLES = ("weather_codes",)
GLOBAL_POLICY_TABLES = ("labor_rule_templates",)
APPLICATION_ROLES = ("app_rw", "app_ro")


def _reset_select_only(table: str) -> None:
    roles = ", ".join(APPLICATION_ROLES)
    op.execute(
        f"REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM PUBLIC, {roles}"
    )
    op.execute(f"GRANT SELECT ON TABLE public.{table} TO {roles}")


def _reset_no_direct_access(table: str) -> None:
    roles = ", ".join(APPLICATION_ROLES)
    op.execute(
        f"REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM PUBLIC, {roles}"
    )


def upgrade() -> None:
    # The tenant root remains readable only through its existing self-RLS policy.
    for table in GLOBAL_ROOT_TABLES + GLOBAL_REFERENCE_TABLES:
        _reset_select_only(table)

    # Provisioning reads this reviewed global registry through SECURITY DEFINER;
    # direct reads/writes by either application role are not needed.
    for table in GLOBAL_POLICY_TABLES:
        _reset_no_direct_access(table)


def downgrade() -> None:
    # Restore the access model established by migrations 0001 and 0016:
    # SELECT-only for the root/reference tables, and no direct grants on templates.
    for table in GLOBAL_ROOT_TABLES + GLOBAL_REFERENCE_TABLES:
        _reset_select_only(table)
    for table in GLOBAL_POLICY_TABLES:
        _reset_no_direct_access(table)
