# Development Plan — BUG-102, BUG-104, BUG-107 (Round 1, all P0)

**Date:** 2026-12-27
**Paradigm:** Parallel Claude Orca workers (SDD + TDD, reproduce-first) in separate
worktrees off `origin/main`; Claude coordinator runs the test-verification gate; on green,
commit/push + open PRs + merge + mark Done. Workers do **not** push or open PRs.

## Selection (next 3 bug stories by priority)

The three highest-priority open defects are all **P0**, all under **F73 (Time & Attendance)**:

| ID | Title | Feature |
|----|-------|---------|
| BUG-102 | Auto-logout closes a corrected session using the original clock-in | F73 |
| BUG-104 | A punch correction can move an unpaired break outside its session | F73 |
| BUG-107 | An incomplete break shows a full duration for an unscheduled session | F73 |

All three were **"Found" during CS-111/CS-112 validation**, which has since merged to `main`
(PRs #77/#78/#82). A coordinator code read of `origin/main` indicates each is **already
satisfied** by the merged work:

- **BUG-102** — `api/auto_logout.py` `_OPEN_STINTS` excludes a clock-in that has a
  `corrected_from` replacement and keys the "effective clock-out after it" check to the same
  employee/shift stream, so the sweep caps from the *effective* 22:15 clock-in (→ 06:15), not
  the original 22:00.
- **BUG-104** — `api/attendance.py` correction validation yields an orphaned break into its
  own `missing_clock_in` session, so `issues(proposed) ⊄ issues(original)` → approval rejects.
- **BUG-107** — `api/attendance.py` `_sessions` marks a session with an unclosed break
  `incomplete`; `_session_review` returns `recorded_minutes = None` for incomplete sessions
  while the aggregate row still sums 480.

Static analysis of SQL + session logic is error-prone, so this round is **reproduce-first
validation with a permanent regression guard, fixing only if a reproduction actually fails.**

## Per-worker task (TDD, reproduce-first)

Each worker, in a fresh worktree off `origin/main`:

1. **SDD:** allocate the next unused `F73.ac#` ids in `docs/sdd-cs075.md`, one assertion each,
   for the acceptance below.
2. **TDD (failing-first):** add a regression in the attendance DB suite
   (`test/test_cs075_time_entries.py`) that reproduces the exact fixture on a **disposable**
   seeded PostgreSQL, asserting the full acceptance.
3. Run it against current `main`:
   - **If it passes** → the defect is already resolved; keep the test as a permanent guard and
     record the validation in the SDD/story. **No production change.**
   - **If it fails** → fix the minimal production code to satisfy acceptance, without
     regressing CS-111/CS-112 or the other two defects.
4. Commit to the worktree branch. **Do NOT push; do NOT open a PR.** Report evidence.

## Acceptance (verbatim from Backlog)

- **BUG-102:** First sweep leaves the session open. Second inserts one 06:15 system clock-out
  and one alert linked to the effective clock-in. Recorded session reaches 8h before any break
  deduction. Repeating the sweep leaves counts unchanged. Cover corrections + sweep concurrency
  under the CS-111 approval protocol.
- **BUG-104:** Preview identifies the invalid order. Approval rejects it and leaves the
  effective punch, corrections, audit rows and recorded time unchanged. An existing unrelated
  incomplete session still permits an otherwise valid edit.
- **BUG-107:** Both manager board and employee timesheet return `null` for the incomplete
  session's `recorded_minutes` and show its incomplete state. The aggregate row still returns
  480 minutes. Complete sessions keep their calculated durations and review labels.

## Scope limits

- BUG-102 → may edit `api/auto_logout.py` + its tests + SDD only.
- BUG-104 → may edit `api/attendance.py` (correction preview/approval validation) + its tests
  + SDD only.
- BUG-107 → may edit `api/attendance.py` (`_sessions`/`_session_review`/aggregation) + its
  tests + SDD only.
- No migration expected. If one is truly required, **ask the coordinator** for the number
  (do not guess). Register any new `op.execute`/`cur.execute` site in
  `scripts/ci/observability_boundaries.json` (CS-041).

## CI gates (verify locally; these block the PR)

From `coffee-scheduler/`: `bash scripts/ci/check_all_offline.sh` (Spec-ID traceability,
Test-first guard vs `origin/main`, Spec lint, Review checklist — no hardcoded secrets/TODOs/
commented-out code, CS-041, BUG-019 `if __name__ == "__main__"`, ruff new files). DB suite on a
**disposable** `postgres:16`: migrate head, ETL seed (`--tenant-slug maven-demo`), rule-template
seed, then `pytest test/ -q --ignore=test/test_migrations_roundtrip.py`. Never a shared DB.

## Coordinator verification gate (Claude)

Per branch: offline gates + disposable seeded suite + focused attendance suites + migration
round-trip. New defects surfaced during dev → filed as new BUG stories. On all-green: commit/
push each branch, open PRs, reconcile against `main` (up-to-date requirement), merge, and mark
BUG-102/104/107 Done in `Backlog.md`.
