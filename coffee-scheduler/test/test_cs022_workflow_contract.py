"""CS-022 on-demand workflow contract (F26.ac10).

Static checks on `.github/workflows/coverage-law.yml`: the manual coverage-law
workflow must invoke the real gate on the canonical seed after migration and
seeding, let the gate's nonzero exit fail the job, and stay manual-only (not a
merge gate) while CS-021 approval is pending. These assert the workflow's shape
without executing it; 022-T04 pairs them with a local run of the same commands.
"""
import sys
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - exercised only where PyYAML is absent
    yaml = None

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "coverage-law.yml"
MAVEN_ID = "00000000-0000-0000-0000-000000000001"
CANONICAL_GATE_CMD = (
    f"python -m compliance.coverage_law_gate --tenant-id {MAVEN_ID} --tenant-slug maven-demo"
)


@unittest.skipUnless(yaml is not None, "PyYAML is not installed (CS-022 workflow contract)")
class WorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.doc = yaml.safe_load(cls.text)
        # YAML 1.1 (PyYAML) folds the bare key `on` to the boolean True.
        cls.triggers = cls.doc.get("on", cls.doc.get(True))
        (cls.job,) = cls.doc["jobs"].values()
        cls.steps = cls.job["steps"]

    def _step_index(self, needle):
        for i, step in enumerate(self.steps):
            if needle in step.get("run", ""):
                return i
        self.fail(f"no workflow step runs {needle!r}")

    # spec: F26.ac10 — the on-demand workflow exists and is wired as a single job.
    def test_workflow_present_and_single_job(self):
        self.assertTrue(WORKFLOW.is_file(), f"missing workflow file {WORKFLOW}")
        self.assertEqual(len(self.doc["jobs"]), 1)

    # spec: F26.ac10 — manual-only; the trigger set is exactly workflow_dispatch so it
    # cannot become a required PR/push/scheduled gate yet.
    def test_manual_trigger_only(self):
        keys = set(self.triggers) if isinstance(self.triggers, dict) else {self.triggers}
        self.assertEqual(keys, {"workflow_dispatch"})

    # spec: F26.ac10 — read-only repository permission.
    def test_read_only_permissions(self):
        self.assertEqual(self.doc.get("permissions", {}).get("contents"), "read")

    # spec: F26.ac10 — a disposable PostgreSQL 16 service backs the canonical run.
    def test_disposable_postgres_service(self):
        service = self.job["services"]["postgres"]
        self.assertEqual(service["image"], "postgres:16")

    # spec: F26.ac10 — migrate, import the canonical maven-demo seed, then seed templates.
    def test_migrate_then_seed_before_gate(self):
        migrate = self._step_index("alembic")
        etl = self._step_index("etl_excel_to_postgres.py")
        templates = self._step_index("seed_rule_templates.py")
        gate = self._step_index("compliance.coverage_law_gate")
        self.assertIn("--tenant-slug maven-demo", self.steps[etl]["run"])
        self.assertLess(migrate, etl)
        self.assertLess(etl, templates)
        self.assertLess(templates, gate)

    # spec: F26.ac10 — focused F26 contracts run before the canonical gate step.
    def test_contracts_run_before_canonical_gate(self):
        contracts = self._step_index("test_cs022")
        gate = self._step_index("compliance.coverage_law_gate")
        self.assertLess(contracts, gate)

    # spec: F26.ac10 — the gate is the real CLI on the canonical tenant, nonzero exit fails the job.
    def test_real_gate_exit_not_suppressed(self):
        gate = self.steps[self._step_index("compliance.coverage_law_gate")]
        # Token-exact equality with the single canonical invocation: a trailing
        # success command (`; true`, `&& echo ok`, `|| true`) or any extra token
        # would change this list and fail, so the nonzero exit cannot be masked.
        self.assertEqual(gate["run"].split(), CANONICAL_GATE_CMD.split())
        # continue-on-error / if can mask or skip a nonzero exit, and a string
        # expression would bypass a bool-only check, so require the keys absent
        # entirely on both the gate step and the job.
        for key in ("continue-on-error", "if"):
            self.assertNotIn(key, gate, f"gate step must not set {key}")
            self.assertNotIn(key, self.job, f"job must not set {key}")


if __name__ == "__main__":
    sys.exit(unittest.main())
