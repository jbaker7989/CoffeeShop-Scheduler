#!/usr/bin/env bash
# Run every OFFLINE CI gate locally, in one command, so none is ever forgotten before a push.
#
# Mirror of the no-DB jobs in .github/workflows/ci.yml (Spec-ID traceability, Test-first commit
# guard, Spec lint, Review checklist, CS-041 observability contract, Lint new files). The two
# DB-backed jobs — "Test suite" and "Migration round-trip" — are NOT here: they need a Postgres
# migrated to head and seeded exactly as CI does. Reproduce those separately with:
#   1. fresh pg16, DATABASE_URL set
#   2. (cd db && alembic -c alembic.ini upgrade head)
#   3. python ../scripts/etl_excel_to_postgres.py --database-url "$DATABASE_URL" --tenant-slug maven-demo
#   4. python scripts/seed_rule_templates.py --database-url "$DATABASE_URL"
#   5. python -m pytest test/ -q --ignore=test/test_migrations_roundtrip.py
#      python -m pytest test/test_migrations_roundtrip.py -q    # separate: it wipes the DB
# An offline `unittest discover` run is NOT a substitute: its DB-gated tests silently fall back to
# the local dev DB (unmigrated/unseeded) and give false reds, and any change that makes the solver
# depend on seed data (e.g. a fail-closed credential rule) only shows up under CI's migrate-then-seed.
#
# Usage: scripts/ci/check_all_offline.sh [base-ref]   (default base: origin/main)
# Run from the coffee-scheduler/ directory. Exits non-zero if any gate fails.
set -uo pipefail

BASE="${1:-origin/main}"
cd "$(dirname "$0")/../.." || exit 2
git fetch origin "${BASE#origin/}" --quiet 2>/dev/null || true

FAILED=()
run_gate() {
  local label="$1"; shift
  printf '\n=== %s ===\n' "$label"
  if "$@"; then
    printf '  ✓ %s\n' "$label"
  else
    printf '  ✗ %s\n' "$label"
    FAILED+=("$label")
  fi
}

# --- the offline gates, each mirroring its ci.yml job ---
run_gate "Spec-ID traceability" python3 scripts/ci/check_spec_traceability.py --base "$BASE"
run_gate "Test-first commit guard" python3 scripts/ci/check_test_first.py --base "$BASE"
run_gate "Spec lint" python3 scripts/ci/spec_lint.py
run_gate "Review checklist (changed files)" python3 scripts/ci/review_checklist.py --base "$BASE"
run_gate "CS-041 boundary contracts" env NO_PROXY='*' python3 -m unittest discover -s test -p 'test_cs041_observability.py'
run_gate "CS-041 observability call sites" python3 scripts/ci/check_observability.py
# BUG-019: every test module must run its tests as a script. This guard lives in the DB "Test
# suite" job in ci.yml, but the entrypoint check reads files only (no DB), so mirror it here to
# catch a missing `if __name__ == "__main__":` block before a push instead of in CI.
run_gate "Test harness entrypoints (BUG-019)" env NO_PROXY='*' python3 -m unittest discover -s test -p 'test_bug019_test_harness_runnable.py' -k test_every_test_module_has_a_main_entrypoint

# Lint: additions only, held to ruff.toml (matches ci.yml's ratchet-on-added-files).
printf '\n=== Lint (new files) ===\n'
# Portable to macOS bash 3.2 (no `mapfile`): read the NUL-free paths line by line.
ADDED=()
while IFS= read -r f; do
  [ -n "$f" ] && ADDED+=("$f")
done < <(git diff --name-only --diff-filter=A "${BASE}...HEAD" -- '*.py' | sed 's|^coffee-scheduler/||')
if [ ${#ADDED[@]} -eq 0 ]; then
  printf '  ✓ Lint (new files) — no new Python files\n'
else
  printf 'Linting %d new file(s)\n' "${#ADDED[@]}"
  if ruff check --config ruff.toml "${ADDED[@]}"; then
    printf '  ✓ Lint (new files)\n'
  else
    printf '  ✗ Lint (new files)\n'
    FAILED+=("Lint (new files)")
  fi
fi

printf '\n========================================\n'
if [ ${#FAILED[@]} -eq 0 ]; then
  printf 'ALL OFFLINE GATES PASSED. Remember the DB suite + migration round-trip (see header).\n'
  exit 0
fi
printf 'FAILED GATES (%d): %s\n' "${#FAILED[@]}" "${FAILED[*]}"
exit 1
