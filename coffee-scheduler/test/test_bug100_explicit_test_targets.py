"""BUG-100 regression: labor-compliance database cases need an explicit, disposable target.

The offline cases run `test_labor_compliance.PostgresIsolation` with a fake `psycopg` whose
`connect` records every call, so they prove skip-before-connect and fail-visibly behaviour
without touching any service, including the local Compose ports.

The integration cases need an explicitly configured disposable database that is migrated to head
and seeded the way CI seeds it. Never point them at the shared demo database:

    DATABASE_URL=postgresql://...disposable... \
        python3 coffee-scheduler/test/test_bug100_explicit_test_targets.py
"""

import importlib.util
import io
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

TEST_DIR = Path(__file__).resolve().parent
TARGET_VARS = ("DATABASE_URL", "PGBOUNCER_DATABASE_URL", "PGBOUNCER_URL")
LEAK_MARKER = "Bug100LeakMarker"
DIRECT_CASES = ("test_persist_writes_rule_eval_log_under_rls", "test_wrong_tenant_is_not_a_legal_shift")
POOLER_CASE = "test_pgbouncer_session_state_clears_after_commit_and_rollback"
DB_CASES = (*DIRECT_CASES, POOLER_CASE)


def load_labor_compliance(env):
    """Import a fresh copy of the module under `env`, so later runs prove runtime resolution."""
    spec = importlib.util.spec_from_file_location(
        f"bug100_labor_compliance_{len(env)}_{id(env)}", TEST_DIR / "test_labor_compliance.py",
    )
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, env):
        spec.loader.exec_module(module)
    return module


def fake_psycopg(error_message=None):
    """A stand-in driver: records connect targets and refuses every connection."""
    module = types.ModuleType("psycopg")
    module.Error = type("Error", (Exception,), {})
    module.OperationalError = type("OperationalError", (module.Error,), {})
    module.calls = []

    def connect(conninfo="", *args, **kwargs):
        module.calls.append(conninfo)
        raise module.OperationalError(error_message or "connection refused")

    module.connect = connect
    return module


def run_cases(module, env, driver, names=DB_CASES, cls_name="PostgresIsolation"):
    cls = getattr(module, cls_name)
    suite = unittest.TestSuite(cls(name) for name in names)
    clean = {key: value for key, value in os.environ.items() if key not in TARGET_VARS}
    clean.update(env)
    stream = io.StringIO()
    # Swap only the driver key: restoring all of sys.modules would drop C extensions (numpy) that
    # an offline case imports mid-run, and they cannot be imported twice in one process.
    saved = sys.modules.get("psycopg")
    sys.modules["psycopg"] = driver
    try:
        with mock.patch.dict(os.environ, clean, clear=True):
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    finally:
        if saved is None:
            sys.modules.pop("psycopg", None)
        else:
            sys.modules["psycopg"] = saved
    return result, stream.getvalue()


def outcome(result, name):
    for case, reason in result.skipped:
        if case._testMethodName == name:
            return "skip", reason
    for kind, bucket in (("error", result.errors), ("failure", result.failures)):
        for case, trace in bucket:
            if case._testMethodName == name:
                return kind, trace
    return "pass", ""


CONFIGURED_AT_IMPORT = {
    "DATABASE_URL": "postgresql://import:import@import-host.invalid/import",
    "PGBOUNCER_DATABASE_URL": "postgresql://import:import@import-host.invalid:6432/import",
}


class AbsentTargetsSkipBeforeConnect(unittest.TestCase):
    # spec: F10.ac11 / BUG-100.1 — unset or blank targets skip all three database cases with the
    # variable name, and the driver records zero connects (independent of local port state).
    def test_unset_and_blank_targets_skip_without_connecting(self):
        module = load_labor_compliance(CONFIGURED_AT_IMPORT)
        for env in ({}, {name: "" for name in TARGET_VARS}, {name: "   " for name in TARGET_VARS}):
            with self.subTest(env=env):
                driver = fake_psycopg()
                result, _ = run_cases(module, env, driver)
                self.assertEqual(driver.calls, [])
                self.assertEqual(result.errors + result.failures, [])
                for name in DIRECT_CASES:
                    kind, reason = outcome(result, name)
                    self.assertEqual(kind, "skip", name)
                    self.assertIn("DATABASE_URL", reason)
                kind, reason = outcome(result, POOLER_CASE)
                self.assertEqual(kind, "skip")
                self.assertIn("PGBOUNCER_DATABASE_URL", reason)
                self.assertIn("PGBOUNCER_URL", reason)

    # spec: F10.ac11 / BUG-100.1 — the offline specification cases still run with no target and
    # never reach the driver.
    def test_offline_cases_run_with_both_targets_absent(self):
        module = load_labor_compliance(CONFIGURED_AT_IMPORT)
        names = unittest.TestLoader().getTestCaseNames(module.LaborComplianceSpecifications)
        driver = fake_psycopg()
        result, _ = run_cases(module, {}, driver, names=names, cls_name="LaborComplianceSpecifications")
        self.assertEqual(driver.calls, [])
        self.assertEqual(result.errors + result.failures + result.skipped, [])
        self.assertEqual(result.testsRun, len(names))

    # spec: F10.ac11 / BUG-100.1 — the direct and pooler gates are independent.
    def test_each_gate_only_follows_its_own_variable(self):
        module = load_labor_compliance({})
        driver = fake_psycopg()
        result, _ = run_cases(module, {"PGBOUNCER_URL": "postgresql://p@pool.invalid/p"}, driver)
        for name in DIRECT_CASES:
            self.assertEqual(outcome(result, name)[0], "skip", name)
        self.assertNotEqual(outcome(result, POOLER_CASE)[0], "skip")
        self.assertEqual(driver.calls, ["postgresql://p@pool.invalid/p"])

        driver = fake_psycopg()
        result, _ = run_cases(module, {"DATABASE_URL": "postgresql://d@direct.invalid/d"}, driver)
        self.assertEqual(outcome(result, POOLER_CASE)[0], "skip")
        for name in DIRECT_CASES:
            self.assertNotEqual(outcome(result, name)[0], "skip", name)
        self.assertTrue(driver.calls)
        self.assertEqual(set(driver.calls), {"postgresql://d@direct.invalid/d"})


class PoolerAliases(unittest.TestCase):
    # spec: F10.ac11 / BUG-100.2 — either pooler alias selects the target; the primary wins, and a
    # blank primary falls through to the secondary.
    def test_alias_resolution_and_precedence(self):
        module = load_labor_compliance(CONFIGURED_AT_IMPORT)
        primary, secondary = "postgresql://a@primary.invalid/a", "postgresql://b@secondary.invalid/b"
        cases = (
            ({"PGBOUNCER_DATABASE_URL": primary}, primary),
            ({"PGBOUNCER_URL": secondary}, secondary),
            ({"PGBOUNCER_DATABASE_URL": primary, "PGBOUNCER_URL": secondary}, primary),
            ({"PGBOUNCER_DATABASE_URL": " ", "PGBOUNCER_URL": secondary}, secondary),
        )
        for env, expected in cases:
            with self.subTest(env=env):
                driver = fake_psycopg()
                result, _ = run_cases(module, env, driver, names=(POOLER_CASE,))
                self.assertEqual(driver.calls, [expected])
                self.assertEqual(outcome(result, POOLER_CASE)[0], "error")


class ConfiguredTargetsFailVisibly(unittest.TestCase):
    # spec: F10.ac11 / BUG-100.3 — an explicit but unreachable target fails each selected case
    # (never a skip), and the report omits the password even when the driver echoes it.
    def test_unreachable_explicit_target_fails_without_leaking_the_password(self):
        module = load_labor_compliance({})
        direct = f"postgresql://bug100:{LEAK_MARKER}@127.0.0.1:1/bug100"
        pooled = f"postgresql://bug100:{LEAK_MARKER}@127.0.0.1:2/bug100"
        driver = fake_psycopg(error_message=f"connection to {direct} failed: password {LEAK_MARKER} rejected")
        result, report = run_cases(module, {"DATABASE_URL": direct, "PGBOUNCER_URL": pooled}, driver)
        for name in DB_CASES:
            kind, trace = outcome(result, name)
            self.assertIn(kind, ("error", "failure"), name)
            self.assertNotIn(LEAK_MARKER, trace, name)
        self.assertNotIn(LEAK_MARKER, report)

    # spec: F10.ac11 / BUG-100.3 — pytest prints each traceback frame's arguments, so the real
    # driver's refusal must not surface the password through a helper's parameters either.
    @unittest.skipUnless(importlib.util.find_spec("pytest") and importlib.util.find_spec("psycopg"),
                         "pytest and psycopg are required to render a real pytest failure report")
    def test_pytest_failure_report_omits_the_password(self):
        # Port 1 on loopback is closed, so the driver is refused without contacting any service.
        env = {key: value for key, value in os.environ.items() if key not in TARGET_VARS}
        env.update(
            DATABASE_URL=f"postgresql://bug100:{LEAK_MARKER}@127.0.0.1:1/bug100",
            PGBOUNCER_URL=f"postgresql://bug100:{LEAK_MARKER}@127.0.0.1:1/bug100",
        )
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=long",
             f"{TEST_DIR / 'test_labor_compliance.py'}::PostgresIsolation"],
            cwd=TEST_DIR.parent, env=env, capture_output=True, text=True, timeout=120, check=False,
        )
        report = completed.stdout + completed.stderr
        self.assertNotEqual(completed.returncode, 0, report[-2000:])
        self.assertIn("3 failed", report)
        self.assertNotIn(LEAK_MARKER, report)


def _direct_target():
    value = os.environ.get("DATABASE_URL", "")
    return value if value.strip() else None


def _fixture_counts(schedule_id, shift_id):
    # Resolve the target here rather than taking it as an argument: pytest prints frame arguments.
    import psycopg

    with psycopg.connect(_direct_target()) as fresh:
        return fresh.execute(
            """SELECT (SELECT count(*) FROM schedules WHERE schedule_id = %(s)s),
                      (SELECT count(*) FROM shifts WHERE shift_id = %(h)s OR schedule_id = %(s)s),
                      (SELECT count(*) FROM rule_eval_log WHERE shift_id = %(h)s OR schedule_id = %(s)s)""",
            {"s": schedule_id, "h": shift_id},
        ).fetchone()


@unittest.skipUnless(_direct_target(), "DATABASE_URL (disposable, migrated and seeded) not configured")
class PersistenceFixturesStayInsideTheTestTransaction(unittest.TestCase):
    """Wrap the module's `evaluate` to observe the persistence case from a second connection."""

    def run_persistence_case(self, after_evaluate):
        module = load_labor_compliance({})
        real = module.evaluate
        seen = {}

        def spy(item, **kwargs):
            evaluation = real(item, **kwargs)
            seen["ids"] = (item.schedule_id, item.shift_id)
            seen["during"] = _fixture_counts(*seen["ids"])
            after_evaluate(item, kwargs)
            return evaluation

        case = module.PostgresIsolation("test_persist_writes_rule_eval_log_under_rls")
        with mock.patch.object(module, "evaluate", spy):
            result = unittest.TextTestRunner(stream=io.StringIO()).run(unittest.TestSuite([case]))
        self.assertIn("ids", seen, "the persistence case never reached evaluate")
        return result, seen, _fixture_counts(*seen["ids"])

    # spec: F10.ac10 / BUG-100.4 — on success, fixture and log rows are never visible to another
    # connection, and a fresh connection afterwards finds zero rows for the generated IDs.
    def test_successful_run_leaves_no_visible_rows(self):
        result, seen, after = self.run_persistence_case(lambda item, kwargs: None)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(seen["during"], (0, 0, 0))
        self.assertEqual(after, (0, 0, 0))

    # spec: F10.ac10 / BUG-100.4 — a failure raised after rule-evaluation rows exist rolls them
    # back with the fixtures.
    def test_failure_after_rule_eval_writes_leaves_no_rows(self):
        def fail_after_write(item, kwargs):
            conn = kwargs.get("conn")
            self.assertIsNotNone(conn, "persistence must use the caller-owned transaction")
            written = conn.execute(
                "SELECT count(*) FROM rule_eval_log WHERE tenant_id = %s AND shift_id = %s",
                (item.tenant_id, item.shift_id),
            ).fetchone()[0]
            self.assertGreater(written, 0)
            raise AssertionError("BUG-100.4 injected failure after rule_eval_log writes")

        result, seen, after = self.run_persistence_case(fail_after_write)
        self.assertEqual(len(result.failures), 1, result.errors)
        self.assertIn("BUG-100.4 injected failure", result.failures[0][1])
        self.assertEqual(after, (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
