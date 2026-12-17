"""BUG-114: the spec-traceability gate covers sibling coffee_shop/test/*.test.mts files.

Each test builds a disposable git repository with the real nested layout (coffee-scheduler/ beside
coffee_shop/) and runs a copy of the gate, so path scoping is exercised exactly as in CI.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CI_DIR = Path(__file__).resolve().parents[1] / "scripts/ci"
# Fixture tags are assembled at runtime so the real gate, which scans this file, never reads them as tags.
TAG = "spec" + ":"
FEATURES = (
    "### F6. CI gates\n"
    "- **Status:** ✅ Done\n"
    "- **AC1** — python covered.\n"
    "- **AC7** — frontend covered.\n"
)


class FrontendTraceabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        self.project = self.repo / "coffee-scheduler"
        shutil.copytree(CI_DIR, self.project / "scripts/ci")
        (self.project / "test").mkdir()
        (self.project / "FEATURES.md").write_text(FEATURES, encoding="utf-8")
        self.write("coffee-scheduler/test/test_python.py", f"# {TAG} F6.ac1\n")
        self.frontend = self.repo / "coffee_shop/test"
        self.frontend.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "-c", "commit.gpgsign=false", "commit", "-qm", message)

    def init(self):
        self.git("init", "-q")
        self.commit("base")
        self.git("tag", "base")

    def gate(self, *args):
        return subprocess.run(
            [sys.executable, self.project / "scripts/ci/check_spec_traceability.py", *args],
            cwd=self.project, capture_output=True, text=True,
        )

    # spec: F6.ac7 — a Done AC tagged only by a frontend test counts as covered.
    def test_frontend_tag_counts_toward_done_coverage(self):
        self.write("coffee_shop/test/filters.test.mts", f"// {TAG} F6.ac7 — frontend\ntest('x', () => {{}});\n")
        self.init()
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("uncovered AC", run.stderr)

    # spec: F6.ac7 — a frontend tag naming an undefined AC is dangling.
    def test_dangling_frontend_tag_fails(self):
        self.write("coffee_shop/test/filters.test.mts", f"// {TAG} F6.ac7\n// {TAG} F99.ac4\n")
        self.init()
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 1)
        self.assertIn("dangling spec tag: f99.ac4", run.stderr)

    # spec: F6.ac7 — a changed frontend test without a tag is rejected (committed and working tree).
    def test_changed_untagged_frontend_test_fails(self):
        self.write("coffee_shop/test/covered.test.mts", f"// {TAG} F6.ac7\n")
        self.init()
        self.write("coffee_shop/test/new view.test.mts", "test('untagged', () => {});\n")
        self.git("add", "-A")
        run = self.gate()
        self.assertEqual(run.returncode, 1)
        self.assertIn("untagged test file: ../coffee_shop/test/new view.test.mts", run.stderr)
        self.commit("add untagged")
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 1)
        self.assertIn("untagged test file: ../coffee_shop/test/new view.test.mts", run.stderr)
        self.write("coffee_shop/test/new view.test.mts", f"// {TAG} F6.ac7\ntest('tagged', () => {{}});\n")
        self.commit("tag it")
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 0, run.stderr)

    # spec: F6.ac7 — only coffee_shop/test/*.test.mts counts; helpers, nested, app and other siblings do not.
    def test_unrelated_sibling_files_are_excluded(self):
        self.write("coffee_shop/test/filters.test.mts", f"// {TAG} F6.ac7\n")
        self.init()
        for directory in ("coffee_shop/test/nested", "coffee_shop/app", "other_app/test"):
            self.write(f"{directory}/dangling.test.mts", f"// {TAG} F77.ac1\n")
            self.write(f"{directory}/untagged.test.mts", "test('untagged', () => {});\n")
        self.write("coffee_shop/test/helpers.mts", f"// {TAG} F77.ac1\n")
        self.write("coffee_shop/test/untagged-helper.mts", "export const x = 1;\n")
        self.commit("unrelated siblings")
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 0, run.stderr)

    # spec: F6.ac7 — a tag in an excluded frontend file does not cover a Done AC.
    def test_excluded_frontend_tag_does_not_cover(self):
        self.write("coffee_shop/test/helpers.mts", f"// {TAG} F6.ac7\n")
        self.init()
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 1)
        self.assertIn("uncovered AC: f6.ac7 (F6 is Done) has no test", run.stderr)

    # spec: F6.ac7 — Python collection, rules and messages are unchanged.
    def test_python_behavior_unchanged(self):
        self.write("coffee_shop/test/filters.test.mts", f"// {TAG} F6.ac7\n")
        self.init()
        self.write("coffee-scheduler/test/test_new.py", "x = 1\n")
        self.write("coffee-scheduler/test/test_dangling.py", f"# {TAG} F42.ac9\n")
        self.commit("python changes")
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 1)
        self.assertIn("untagged test file: test/test_new.py has no", run.stderr)
        self.assertIn("dangling spec tag: f42.ac9", run.stderr)
        self.assertNotIn("test_dangling.py has no", run.stderr)

    # spec: F6.ac7 — a scheduler checkout without coffee_shop keeps the original Python-only gate.
    def test_without_frontend_project(self):
        shutil.rmtree(self.repo / "coffee_shop")
        (self.project / "FEATURES.md").write_text(FEATURES.replace("- **AC7** — frontend covered.\n", ""))
        self.init()
        run = self.gate("--base", "base")
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
