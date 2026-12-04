"""BUG-062: migration 0017 on a populated PostgreSQL ``forecasts`` table.

Covers the read-only operator preflight (db/forecast_preflight.py) and the
fail-closed, bounded-lock behaviour of migration ``0017_cs012_forecast_contract``
against a *populated* table, per docs/plans/CS-021e-CS-021h-BUG-062-development-and-test-plan.md.

Genuine PostgreSQL only. DATABASE_URL must point at a DISPOSABLE Postgres 16 whose
owner may ``CREATE DATABASE`` — each test runs in its own scratch database cloned
from a 0016 template, so nothing here mutates a shared/head database. Never point
this at production (AGENTS.md).
"""
import os
import secrets
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.errors import CheckViolation, ForeignKeyViolation, NotNullViolation, UniqueViolation

SCHEDULER_ROOT = Path(__file__).resolve().parents[1]
if str(SCHEDULER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_ROOT))

from db.forecast_preflight import (  # noqa: E402
    NOT_NULL_COLUMNS,
    PreflightUnsafeError,
    preflight_findings,
)

DB_DIR = SCHEDULER_ROOT / "db"
TENANT = "00000000-0000-0000-0000-0000000000b6"
OTHER_TENANT = "00000000-0000-0000-0000-0000000000c2"
TAX = "TAX-BUG062-v1"
CATEGORY = "Coffee"
LOCATION = 1


def _libpq(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


def _sqlalchemy(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return url
    return url.replace("postgresql://", "postgresql+psycopg://")


def _with_dbname(url: str, dbname: str) -> str:
    base, _, _old = url.rpartition("/")
    return f"{base}/{dbname}"


@unittest.skipUnless(os.environ.get("DATABASE_URL"), "DATABASE_URL required for PostgreSQL integration")
class ForecastMigration0017Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_url = os.environ["DATABASE_URL"]
        cls.admin_libpq = _libpq(cls.base_url)
        cls.template = f"bug062_tmpl_{uuid4().hex}"
        # Build a 0016 template once; every test clones it (fast CREATE DATABASE ... TEMPLATE).
        with psycopg.connect(cls.admin_libpq, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{cls.template}"')
        try:
            cls._alembic(_sqlalchemy(_with_dbname(cls.base_url, cls.template)), "upgrade", "0016")
        except Exception:
            with psycopg.connect(cls.admin_libpq, autocommit=True) as admin:
                admin.execute(f'DROP DATABASE IF EXISTS "{cls.template}"')
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        with psycopg.connect(cls.admin_libpq, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{cls.template}"')

    def setUp(self) -> None:
        self.dbname = f"bug062_{uuid4().hex}"
        with psycopg.connect(self.admin_libpq, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{self.dbname}" TEMPLATE "{self.template}"')
        self.libpq = _with_dbname(self.admin_libpq, self.dbname)
        self.sa_url = _sqlalchemy(_with_dbname(self.base_url, self.dbname))
        self._seed_parents()

    def tearDown(self) -> None:
        with psycopg.connect(self.admin_libpq, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                (self.dbname,),
            )
            admin.execute(f'DROP DATABASE IF EXISTS "{self.dbname}"')

    # ---- helpers -------------------------------------------------------------

    @classmethod
    def _alembic(cls, sa_url: str, *args: str) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["DATABASE_URL"] = sa_url
        return subprocess.run(
            ["alembic", *args], cwd=DB_DIR, env=env, text=True, capture_output=True, timeout=120,
        )

    def alembic_ok(self, *args: str) -> None:
        done = self._alembic(self.sa_url, *args)
        self.assertEqual(done.returncode, 0, f"alembic {' '.join(args)} failed:\n{done.stdout}{done.stderr}")

    def _seed_parents(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            for tenant in (TENANT, OTHER_TENANT):
                conn.execute(
                    "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'bug062', 'active')",
                    (tenant, f"bug062-{tenant}"),
                )
                conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, %s)", (tenant, LOCATION))
                conn.execute(
                    "INSERT INTO taxonomy_meta (tenant_id, taxonomy_version) VALUES (%s, %s)", (tenant, TAX)
                )
                conn.execute(
                    "INSERT INTO throughput_standards (tenant_id, product_category) VALUES (%s, %s)",
                    (tenant, CATEGORY),
                )

    def _insert(self, conn, *, tenant=TENANT, location_id=LOCATION, product_category=CATEGORY,
                forecast_hour="2026-01-05T09:00:00-05:00", p70="42", lower="35", upper="50",
                model_version="demand-v1", taxonomy_version=TAX, deleted_at=None) -> None:
        conn.execute(
            "INSERT INTO forecasts (tenant_id, location_id, product_category, forecast_hour, p70, lower, "
            "upper, model_version, taxonomy_version, deleted_at) VALUES "
            "(%s, %s, %s, %s, %s::numeric, %s::numeric, %s::numeric, %s, %s, %s)",
            (tenant, location_id, product_category, forecast_hour, p70, lower, upper,
             model_version, taxonomy_version, deleted_at),
        )

    def findings(self) -> dict:
        with psycopg.connect(self.libpq) as conn:
            return {f.rule_id: f.count for f in preflight_findings(conn)}

    def _forecast_count(self) -> int:
        with psycopg.connect(self.libpq) as conn:
            return conn.execute("SELECT count(*) FROM forecasts").fetchone()[0]

    def _columns_nullable(self) -> bool:
        with psycopg.connect(self.libpq) as conn:
            return conn.execute(
                "SELECT bool_and(is_nullable = 'YES') FROM information_schema.columns "
                "WHERE table_name = 'forecasts' AND column_name = ANY(%s)",
                (list(NOT_NULL_COLUMNS),),
            ).fetchone()[0]

    def _current_revision(self) -> str | None:
        with psycopg.connect(self.libpq) as conn:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        return None if row is None else row[0]

    def _create_login_role(self, prefix: str) -> tuple[str, str]:
        """Mint a uniquely-named login role with a fresh, random password.

        Roles are cluster-global and therefore shared across every per-test
        scratch database, so a fixed name would let concurrent disposable tests
        drop one another's role out from under a live connection. The suffix
        makes each role unique; the password is generated per test and never
        hardcoded. The name and secret go through psycopg's ``sql.Identifier``
        and ``sql.Literal`` so they are quoted by the driver, never interpolated
        into the statement text. Returns ``(login, url_safe_password)``.
        """
        login = f"{prefix}_{uuid4().hex}"
        password = secrets.token_hex(16)  # hex is URL-safe for the libpq DSN below
        with psycopg.connect(self.libpq, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(login)))
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(login), sql.Literal(password)
                )
            )
            admin.execute(sql.SQL("GRANT app_ro TO {}").format(sql.Identifier(login)))
        return login, password

    def _drop_login_role(self, login: str) -> None:
        """Terminate the role's backends and drop it (safe cleanup for finally)."""
        with psycopg.connect(self.libpq, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s",
                (login,),
            )
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(login)))

    # ---- happy path ----------------------------------------------------------

    # spec: F8.ac3 — valid populated DB preflights clean and reaches the final 0017 schema.
    def test_valid_population_preflights_clean_and_upgrades(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T10:00:00-05:00")
            # A soft-deleted duplicate of row 1 is allowed by the partial unique index.
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00", deleted_at="2026-01-06T00:00:00+00:00")
        self.assertEqual({}, self.findings())

        before = self._forecast_count()
        self.alembic_ok("upgrade", "0017")
        self.assertEqual(before, self._forecast_count(), "no rows lost on upgrade")

        # spec: F8.ac6 — the final constraints now enforce every new write.
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            with self.assertRaises(NotNullViolation):
                self._insert(conn, p70=None, forecast_hour="2026-01-05T11:00:00-05:00")
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            with self.assertRaises(CheckViolation):
                self._insert(conn, lower="60", forecast_hour="2026-01-05T12:00:00-05:00")
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            with self.assertRaises(ForeignKeyViolation):
                self._insert(conn, taxonomy_version="nope", forecast_hour="2026-01-05T13:00:00-05:00")
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            with self.assertRaises(UniqueViolation):
                self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")

    # ---- per-rule diagnostics (dirty data) -----------------------------------

    # spec: F8.ac3 — each NOT NULL column is diagnosed independently, and the
    # migration fails before any DDL, leaving revision 0016 and data intact.
    def test_each_null_flagged_and_migration_fails_closed(self) -> None:
        overrides = {
            "location_id": dict(location_id=None),
            "product_category": dict(product_category=None),
            "forecast_hour": dict(forecast_hour=None),
            "p70": dict(p70=None),
            "lower": dict(lower=None),
            "upper": dict(upper=None),
            "model_version": dict(model_version=None),
            "taxonomy_version": dict(taxonomy_version=None),
        }
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            for i, col in enumerate(NOT_NULL_COLUMNS):
                kwargs = {"forecast_hour": f"2026-01-05T{9 + i:02d}:00:00-05:00"}
                kwargs.update(overrides[col])
                self._insert(conn, **kwargs)
        found = self.findings()
        for col in NOT_NULL_COLUMNS:
            self.assertEqual(1, found.get(f"not_null:{col}"), f"expected one null for {col}: {found}")

        before = self._forecast_count()
        done = self._alembic(self.sa_url, "upgrade", "0017")
        self.assertNotEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("BUG-062 preflight", done.stdout + done.stderr)
        self.assertEqual("0016", self._current_revision(), "revision unchanged after fail-closed preflight")
        self.assertTrue(self._columns_nullable(), "no DDL applied: columns still nullable")
        self.assertEqual(before, self._forecast_count(), "no rows lost")

    # spec: F8.ac3 — each interval inequality is flagged; the NaN/Infinity rows 0017
    # ACCEPTS (deferred to the 0021 finite-value migration) are NOT flagged here.
    def test_interval_inequalities_flagged_and_nan_deferred(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, lower="-1", forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, lower="40", p70="30", forecast_hour="2026-01-05T10:00:00-05:00")
            self._insert(conn, p70="60", upper="50", forecast_hour="2026-01-05T11:00:00-05:00")
            # Rows 0017's ordered CHECK accepts — must stay with migration 0021, not here.
            self._insert(conn, lower="NaN", p70="NaN", upper="NaN", forecast_hour="2026-01-05T12:00:00-05:00")
            self._insert(conn, lower="0", p70="NaN", upper="NaN", forecast_hour="2026-01-05T13:00:00-05:00")
            self._insert(conn, lower="0", p70="1", upper="Infinity", forecast_hour="2026-01-05T14:00:00-05:00")
        found = self.findings()
        self.assertEqual(1, found.get("interval:lower_negative"), found)
        self.assertEqual(1, found.get("interval:lower_gt_p70"), found)
        self.assertEqual(1, found.get("interval:p70_gt_upper"), found)

    # spec: F8.ac2 / F8.ac1 — each tenant-composite FK is flagged when the key exists
    # only under ANOTHER tenant.
    def test_cross_tenant_foreign_keys_flagged(self) -> None:
        # Remove this tenant's parents so its own key is absent while OTHER_TENANT keeps them.
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            conn.execute("DELETE FROM taxonomy_meta WHERE tenant_id = %s", (TENANT,))
            conn.execute("DELETE FROM throughput_standards WHERE tenant_id = %s", (TENANT,))
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
        found = self.findings()
        self.assertEqual(1, found.get("fk:taxonomy_version"), found)
        self.assertEqual(1, found.get("fk:product_category"), found)

    # spec: F8.ac6 — a true live duplicate is flagged; a soft-deleted duplicate is allowed.
    def test_live_duplicate_flagged_soft_deleted_allowed(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00", deleted_at="2026-01-06T00:00:00+00:00")
        found = self.findings()
        self.assertEqual(1, found.get("dup:live_key"), found)
        self.assertNotIn("not_null:location_id", found)

    # spec: F8.ac3 — several independent findings are reported in one preflight.
    def test_multiple_simultaneous_findings(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, p70=None, forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, taxonomy_version="ghost", forecast_hour="2026-01-05T10:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T11:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T11:00:00-05:00")
        found = self.findings()
        self.assertEqual(1, found.get("not_null:p70"), found)
        self.assertEqual(1, found.get("fk:taxonomy_version"), found)
        self.assertEqual(1, found.get("dup:live_key"), found)

    # spec: F8.ac3 — an RLS-scoped role must NOT get a clean report when another
    # tenant's rows would block the upgrade. Codex reproduced this: a tenant-B row
    # with all eight required columns NULL yields 8 findings for the owner but 0 for
    # app_ro scoped to tenant A. The preflight now fails closed for that role.
    def test_preflight_fails_closed_for_rls_scoped_role(self) -> None:
        # One tenant-B forecast with every required column NULL (the blocking rows).
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            conn.execute("INSERT INTO forecasts (tenant_id) VALUES (%s)", (OTHER_TENANT,))

        # The owner (superuser) sees tenant B's row despite RLS: eight NOT NULL findings.
        owner_found = self.findings()
        self.assertEqual(
            {f"not_null:{c}" for c in NOT_NULL_COLUMNS},
            set(owner_found),
            owner_found,
        )

        # A login member of app_ro, scoped to tenant A, is subject to the forecasts
        # policies. Before the fix it saw zero rows and returned a false clean; now the
        # preflight refuses rather than under-count.
        login, password = self._create_login_role("bug062_ro")
        try:
            ro_url = self.libpq.replace("coffeeshop:coffeeshop@", f"{login}:{password}@")
            with psycopg.connect(ro_url, autocommit=True) as ro:
                ro.execute("SET ROLE app_ro")
                ro.execute("SELECT set_config('app.tenant_id', %s, false)", (TENANT,))
                # Sanity: under RLS this role genuinely sees none of tenant B's rows,
                # which is exactly what would produce a false clean without the guard.
                self.assertEqual(
                    0, ro.execute("SELECT count(*) FROM forecasts WHERE location_id IS NULL").fetchone()[0]
                )
                with self.assertRaises(PreflightUnsafeError) as raised:
                    preflight_findings(ro)
            # The refusal leaks no counts.
            message = str(raised.exception)
            self.assertNotIn("8", message)
            self.assertIn("row-level security", message)
        finally:
            self._drop_login_role(login)

    # spec: F43.ac3 / BUG-083 — a fresh non-autocommit connection that is IDLE is left
    # IDLE: the helper must not open a transaction that survives it.
    def test_preflight_leaves_idle_connection_idle(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as seed:
            self._insert(seed, p70=None, forecast_hour="2026-01-05T09:00:00-05:00")
        with psycopg.connect(self.libpq) as conn:  # non-autocommit, no statement yet → IDLE
            self.assertEqual(
                psycopg.pq.TransactionStatus.IDLE, conn.info.transaction_status
            )
            found = {f.rule_id: f.count for f in preflight_findings(conn)}
            self.assertEqual(1, found.get("not_null:p70"), found)
            # BUG-083: the SHOW/guard no longer opens a lingering transaction.
            self.assertEqual(
                psycopg.pq.TransactionStatus.IDLE, conn.info.transaction_status
            )
            self.assertEqual("on", conn.execute("SHOW row_security").fetchone()[0])

    # spec: F43.ac3 / BUG-083 — an autocommit connection is unaffected: counts are
    # returned and the session row_security is unchanged.
    def test_preflight_on_autocommit_connection(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, p70=None, forecast_hour="2026-01-05T09:00:00-05:00")
            found = {f.rule_id: f.count for f in preflight_findings(conn)}
            self.assertEqual(1, found.get("not_null:p70"), found)
            self.assertEqual("on", conn.execute("SHOW row_security").fetchone()[0])
            self.assertEqual(
                psycopg.pq.TransactionStatus.IDLE, conn.info.transaction_status
            )

    # spec: F43.ac3 / BUG-083 — inside a caller's ambient transaction a successful
    # preflight restores the caller's prior row_security and neither commits nor rolls
    # back the caller's own work.
    def test_preflight_preserves_ambient_row_security_on_success(self) -> None:
        with psycopg.connect(self.libpq) as conn:  # non-autocommit: the caller owns the tx
            cur = conn.cursor()
            self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])  # opens the tx
            # The caller's own uncommitted work: a blocking row the preflight must see.
            self._insert(conn, p70=None, forecast_hour="2026-01-05T09:00:00-05:00")

            found = {f.rule_id: f.count for f in preflight_findings(conn)}
            self.assertEqual(1, found.get("not_null:p70"), found)  # saw the caller's row

            # BUG-083: row_security is back to the caller's value, not left off.
            self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])
            # The caller's transaction is still open and untouched.
            self.assertEqual(
                psycopg.pq.TransactionStatus.INTRANS, conn.info.transaction_status
            )
            conn.rollback()
            # The preflight never committed the caller's row.
            self.assertEqual(
                0, conn.execute("SELECT count(*) FROM forecasts").fetchone()[0]
            )

    # spec: F43.ac3 / BUG-083 — a rejected (RLS-scoped) preflight inside an ambient
    # transaction still restores prior row_security and leaves the caller's tx usable.
    def test_preflight_preserves_ambient_row_security_on_refusal(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
        login, password = self._create_login_role("bug083_ro")
        try:
            ro_url = self.libpq.replace("coffeeshop:coffeeshop@", f"{login}:{password}@")
            with psycopg.connect(ro_url) as ro:  # non-autocommit ambient tx
                cur = ro.cursor()
                cur.execute("SET ROLE app_ro")
                cur.execute("SELECT set_config('app.tenant_id', %s, false)", (TENANT,))
                self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])
                with self.assertRaises(PreflightUnsafeError):
                    preflight_findings(ro)
                # BUG-083: the refusal path restored row_security via ROLLBACK TO SAVEPOINT.
                self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])
                # The caller's transaction recovered from the 42501 and is still usable.
                self.assertEqual(1, cur.execute("SELECT 1").fetchone()[0])
        finally:
            self._drop_login_role(login)

    # spec: F43.ac3 / BUG-083 — the migration scopes its row_security change to the
    # preflight, so a later revision in the SAME alembic transaction keeps the prior
    # value, while the lock_timeout set before the savepoint survives for the DDL.
    def test_migration_preflight_setting_is_scoped_to_its_statement(self) -> None:
        import importlib.util

        path = DB_DIR / "migrations" / "versions" / "0017_cs012_forecast_contract.py"
        spec = importlib.util.spec_from_file_location("mig0017", path)
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)

        with psycopg.connect(self.libpq) as conn:  # one ambient transaction
            cur = conn.cursor()
            self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])
            cur.execute(mig.LOCK_TIMEOUT_SAVE_SQL)      # save prior + SET LOCAL '5s'
            cur.execute(mig.ROW_SECURITY_SCOPED_SQL)   # SAVEPOINT + SET LOCAL off
            self.assertEqual("off", cur.execute("SHOW row_security").fetchone()[0])
            cur.execute("SELECT 1")                     # stand-in for the preflight read
            cur.execute(mig.ROW_SECURITY_RESTORE_SQL)  # ROLLBACK TO + RELEASE
            # A later revision in this transaction would now see the prior value again.
            self.assertEqual("on", cur.execute("SHOW row_security").fetchone()[0])
            # lock_timeout was set before the savepoint, so the DDL bound still holds.
            self.assertEqual("5s", cur.execute("SHOW lock_timeout").fetchone()[0])
            conn.rollback()

    # spec: F43.ac3 / BUG-085 — run under Alembic Operations inside a caller's live
    # transaction, 0017 must leave the caller's EXACT prior lock_timeout untouched in
    # both directions, while still applying the DDL and keeping rollback safety. Before
    # the fix, upgrade left it at DEFAULT ('0') and downgrade left it at '5s'.
    def test_lock_timeout_preserved_across_upgrade_and_downgrade(self) -> None:
        import importlib.util

        import sqlalchemy as sa
        from alembic.operations import Operations
        from alembic.runtime.migration import MigrationContext

        path = DB_DIR / "migrations" / "versions" / "0017_cs012_forecast_contract.py"
        spec = importlib.util.spec_from_file_location("mig0017_bug085", path)
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)

        def columns_not_null(conn) -> bool:
            return conn.exec_driver_sql(
                "SELECT bool_and(attnotnull) FROM pg_attribute "
                "WHERE attrelid = 'forecasts'::regclass AND attname = ANY(%s)",
                (list(NOT_NULL_COLUMNS),),
            ).scalar()

        engine = sa.create_engine(self.sa_url)
        try:
            with engine.connect() as conn:
                trans = conn.begin()
                conn.exec_driver_sql("SET LOCAL lock_timeout = '2s'")  # the caller's prior value
                # A valid row so the preflight passes and the DDL can be applied.
                conn.exec_driver_sql(
                    "INSERT INTO forecasts (tenant_id, location_id, product_category, forecast_hour, "
                    "p70, lower, upper, model_version, taxonomy_version) VALUES "
                    "(%s, %s, %s, '2026-01-05T09:00:00-05:00', 42, 35, 50, 'm', %s)",
                    (TENANT, LOCATION, CATEGORY, TAX),
                )
                mig.op = Operations(MigrationContext.configure(connection=conn))

                mig.upgrade()
                # BUG-085: the caller's exact prior lock_timeout is preserved, not DEFAULT.
                self.assertEqual("2s", conn.exec_driver_sql("SHOW lock_timeout").scalar())
                self.assertTrue(columns_not_null(conn), "upgrade applied the DDL")
                # BUG-083 restoration is unchanged.
                self.assertEqual("on", conn.exec_driver_sql("SHOW row_security").scalar())

                mig.downgrade()
                # BUG-085: downgrade restores '2s' too, not '5s'.
                self.assertEqual("2s", conn.exec_driver_sql("SHOW lock_timeout").scalar())
                self.assertFalse(columns_not_null(conn), "downgrade reverted the DDL")

                trans.rollback()  # never commit the caller's work

            # Rollback safety: nothing leaked to the committed database — still at 0016.
            self.assertTrue(self._columns_nullable())
            self.assertEqual("0016", self._current_revision())
        finally:
            engine.dispose()

    # ---- operational failure -------------------------------------------------

    # spec: F43.ac3 — a long-open reader bounds the install lock: the upgrade aborts
    # within the lock timeout, leaves revision 0016 and the schema untouched, and the
    # retry succeeds once the reader releases. Safe retry, no partial DDL.
    def test_install_lock_is_bounded_and_retryable(self) -> None:
        import time

        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")

        reader = psycopg.connect(self.libpq)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM forecasts").fetchone()
        try:
            started = time.monotonic()
            blocked = self._alembic(self.sa_url, "upgrade", "0017")
            elapsed = time.monotonic() - started
            self.assertNotEqual(0, blocked.returncode, blocked.stdout + blocked.stderr)
            self.assertIn("lock timeout", (blocked.stdout + blocked.stderr).lower())
            self.assertLess(elapsed, 30, "install lock wait must remain bounded")
            self.assertEqual("0016", self._current_revision())
            self.assertTrue(self._columns_nullable(), "no DDL applied under the blocked lock")
        finally:
            reader.rollback()
            reader.close()

        self.alembic_ok("upgrade", "0017")
        self.assertFalse(self._columns_nullable())

    # spec: F43.ac3 — a dirty row inserted after a clean operator preflight is still
    # caught by the migration's own in-transaction preflight: fail-closed and atomic.
    def test_data_race_after_preflight_is_caught_in_transaction(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
        self.assertEqual({}, self.findings())  # operator preflight is clean

        # A concurrent writer dirties the table between preflight and migration.
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, p70=None, forecast_hour="2026-01-05T10:00:00-05:00")

        before = self._forecast_count()
        done = self._alembic(self.sa_url, "upgrade", "0017")
        self.assertNotEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("BUG-062 preflight", done.stdout + done.stderr)
        self.assertEqual("0016", self._current_revision())
        self.assertTrue(self._columns_nullable())
        self.assertEqual(before, self._forecast_count())

    # ---- reversibility -------------------------------------------------------

    # spec: F43.ac3 — populated 0016 → 0017 → 0016 → 0017 round-trips with row equality
    # and identical final object names; downgrade removes the 0017 objects.
    def test_populated_round_trip(self) -> None:
        with psycopg.connect(self.libpq, autocommit=True) as conn:
            self._insert(conn, forecast_hour="2026-01-05T09:00:00-05:00")
            self._insert(conn, forecast_hour="2026-01-05T10:00:00-05:00")
        before = self._forecast_count()

        self.alembic_ok("upgrade", "0017")
        self.assertFalse(self._columns_nullable())
        self.assertTrue(self._objects_present())

        self.alembic_ok("downgrade", "0016")
        self.assertTrue(self._columns_nullable())
        self.assertFalse(self._objects_present())
        self.assertEqual(before, self._forecast_count(), "downgrade keeps every row")

        self.alembic_ok("upgrade", "0017")
        self.assertFalse(self._columns_nullable())
        self.assertTrue(self._objects_present())
        self.assertEqual(before, self._forecast_count())

    def _objects_present(self) -> bool:
        with psycopg.connect(self.libpq) as conn:
            return conn.execute(
                "SELECT to_regclass('public.forecasts_live_key_uniq') IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'forecasts_interval_valid') "
                "AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'forecasts_taxonomy_version_fkey') "
                "AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'forecasts_product_category_fkey')"
            ).fetchone()[0]


if __name__ == "__main__":
    unittest.main()
