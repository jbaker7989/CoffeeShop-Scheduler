"""Regression coverage for BUG-023's global-table tenant and write policy."""

import importlib.util
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY_MIGRATION_PATH = ROOT / "db/migrations/versions/0056_bug023_global_reference_policy.py"
INITIAL_MIGRATION_PATH = ROOT / "db/migrations/versions/0001_initial_schema.py"
ETL_PATH = ROOT.parent / "scripts/etl_excel_to_postgres.py"
SCHEMA_DOC = ROOT / "docs/schema.md"
ARCHITECTURE_DOC = ROOT / "docs/architecture/saas-multi-tenancy.md"
DATABASE_URL = os.environ.get("DATABASE_URL")


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"cannot load migration contract at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GlobalReferencePolicyContractTests(unittest.TestCase):
    # spec: F60.ac1 — global references are a named set separate from tenant-owned domain tables.
    def test_global_reference_set_is_explicit_and_disjoint(self):
        policy = load_module(POLICY_MIGRATION_PATH, "bug023_policy_migration")
        initial = load_module(INITIAL_MIGRATION_PATH, "initial_schema_contract")

        self.assertEqual(set(policy.GLOBAL_REFERENCE_TABLES), {"weather_codes"})
        self.assertEqual(set(policy.GLOBAL_ROOT_TABLES), {"tenants"})
        self.assertEqual(set(policy.GLOBAL_POLICY_TABLES), {"labor_rule_templates"})
        self.assertTrue(
            set(policy.GLOBAL_REFERENCE_TABLES).isdisjoint(initial.DOMAIN_TABLES)
        )
        self.assertTrue(
            set(policy.GLOBAL_ROOT_TABLES).isdisjoint(policy.GLOBAL_REFERENCE_TABLES)
        )

    # spec: F60.ac5 — per-tenant ETL prune logic excludes every registered reference table.
    def test_tenant_etl_never_prunes_global_reference_tables(self):
        policy = load_module(POLICY_MIGRATION_PATH, "bug023_etl_policy")
        etl = load_module(ETL_PATH, "bug023_etl")
        snapshot_tables = {table: [] for table in policy.GLOBAL_REFERENCE_TABLES}
        snapshot_tables["employees"] = []

        self.assertEqual(etl.tables_to_prune(snapshot_tables), ["employees"])

    # spec: F60.ac1/ac5 — the canonical docs state scope, RLS, readers, and writers.
    def test_schema_and_architecture_document_global_table_ownership(self):
        schema = SCHEMA_DOC.read_text()
        architecture = ARCHITECTURE_DOC.read_text()
        for table in ("tenants", "weather_codes", "labor_rule_templates", "employee_pii"):
            with self.subTest(table=table):
                self.assertIn(f"`{table}`", schema)
                self.assertIn(f"`{table}`", architecture)
        self.assertIn("sole shared global reference table", schema)
        self.assertIn("SELECT` only", schema)
        self.assertIn("no direct grants to application roles", schema)
        self.assertIn("migration/ETL owner", schema)


@unittest.skipUnless(DATABASE_URL, "DATABASE_URL is not set")
class GlobalReferencePolicyDatabaseTests(unittest.TestCase):
    """Check effective database privileges after the migration chain is applied."""

    def setUp(self):
        import psycopg

        self.psycopg = psycopg
        self.connection = psycopg.connect(DATABASE_URL)

    def tearDown(self):
        if hasattr(self, "connection"):
            self.connection.close()

    def _privileges(self, role: str, table: str):
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT has_table_privilege(%s, %s, 'SELECT'),
                       has_table_privilege(%s, %s, 'INSERT'),
                       has_table_privilege(%s, %s, 'UPDATE'),
                       has_table_privilege(%s, %s, 'DELETE'),
                       has_table_privilege(%s, %s, 'TRUNCATE')
                """,
                (role, table, role, table, role, table, role, table, role, table),
            )
            return cursor.fetchone()

    # spec: F60.ac5 — application roles are read-only on the shared reference catalog.
    def test_app_roles_have_select_only_on_weather_codes(self):
        for role in ("app_rw", "app_ro"):
            with self.subTest(role=role):
                self.assertEqual(
                    self._privileges(role, "public.weather_codes"),
                    (True, False, False, False, False),
                )

    # spec: F60.ac5 — policy templates are not directly visible to application roles.
    def test_app_roles_have_no_direct_labor_template_privileges(self):
        for role in ("app_rw", "app_ro"):
            with self.subTest(role=role):
                self.assertEqual(
                    self._privileges(role, "public.labor_rule_templates"),
                    (False, False, False, False, False),
                )

    # spec: F60.ac5 — root reads stay SELECT-only and guarded by its existing RLS policy.
    def test_tenants_root_remains_select_only_and_rls_protected(self):
        for role in ("app_rw", "app_ro"):
            with self.subTest(role=role):
                self.assertEqual(
                    self._privileges(role, "public.tenants"),
                    (True, False, False, False, False),
                )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT relrowsecurity, relforcerowsecurity
                FROM pg_class
                WHERE oid = 'public.tenants'::regclass
                """
            )
            self.assertEqual(cursor.fetchone(), (True, False))

    # spec: F60.ac1/ac5 — catalog inventory distinguishes tenant tables, references, and global registries.
    def test_catalog_matches_named_global_and_tenant_table_categories(self):
        policy = load_module(POLICY_MIGRATION_PATH, "bug023_catalog_policy")
        initial = load_module(INITIAL_MIGRATION_PATH, "bug023_catalog_initial_schema")
        with self.connection.cursor() as cursor:
            for table in initial.DOMAIN_TABLES:
                with self.subTest(tenant_table=table):
                    cursor.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_attribute
                            WHERE attrelid = to_regclass(%s) AND attname = 'tenant_id'
                              AND attnum > 0 AND NOT attisdropped
                        ), relrowsecurity, relforcerowsecurity
                        FROM pg_class WHERE oid = to_regclass(%s)
                        """,
                        (f"public.{table}", f"public.{table}"),
                    )
                    self.assertEqual(
                        cursor.fetchone(), (True, True, True),
                        f"tenant-owned table {table} needs tenant_id and ENABLE/FORCE RLS",
                    )

            for table in policy.GLOBAL_REFERENCE_TABLES:
                with self.subTest(global_reference=table):
                    cursor.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_attribute
                            WHERE attrelid = to_regclass(%s) AND attname = 'tenant_id'
                              AND attnum > 0 AND NOT attisdropped
                        ), relrowsecurity
                        FROM pg_class WHERE oid = to_regclass(%s)
                        """,
                        (f"public.{table}", f"public.{table}"),
                    )
                    self.assertEqual(cursor.fetchone(), (False, False))

            for table in policy.GLOBAL_POLICY_TABLES:
                with self.subTest(global_policy=table):
                    cursor.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_attribute
                            WHERE attrelid = to_regclass(%s) AND attname = 'tenant_id'
                              AND attnum > 0 AND NOT attisdropped
                        ), relrowsecurity
                        FROM pg_class WHERE oid = to_regclass(%s)
                        """,
                        (f"public.{table}", f"public.{table}"),
                    )
                    self.assertEqual(cursor.fetchone(), (False, False))

    # spec: F60.ac5 — actual writes fail; savepoints ensure an accidental grant cannot persist probe data.
    def test_app_roles_cannot_insert_update_delete_or_truncate_weather_codes(self):
        statements = (
            "INSERT INTO public.weather_codes (weather_code, description, bucket) "
            "VALUES (-2147483648, 'BUG-023 rollback probe', 'probe')",
            "UPDATE public.weather_codes SET description = description WHERE false",
            "DELETE FROM public.weather_codes WHERE false",
            "TRUNCATE public.weather_codes",
        )
        for role in ("app_rw", "app_ro"):
            for statement in statements:
                with self.subTest(role=role, statement=statement.split()[0]):
                    with self.connection.transaction():
                        with self.connection.cursor() as cursor:
                            cursor.execute(f"SET LOCAL ROLE {role}")
                            try:
                                with self.connection.transaction():
                                    cursor.execute(statement)
                                    raise AssertionError(
                                        f"{role} unexpectedly executed {statement.split()[0]}"
                                    )
                            except self.psycopg.errors.InsufficientPrivilege:
                                pass


if __name__ == "__main__":
    unittest.main()
