# CS-022 development and test plan

## Deliverable and dependency

CS-022 checks the live, migrated `maven-demo` seed under `app_ro` with tenant RLS. F26 owns the contract, including exact citations, version coverage, verification evidence, and the runtime rule shape for `COV-FPC`. The existing CLI returns 0 for complete reconciliation, 1 for findings, and 2 for setup errors. The canonical seed currently returns 1 for a date gap before 2026-01-01 and an unverified rule from that date. The code and tests can be completed against controlled fixtures while those findings remain visible.

CS-021d owns the approval of effective dates and applicability, the operational evidence for actual duty, and any corresponding seed promotion. CS-022 owns the check and its CI execution. A known failing canonical run blocks automatic required CI activation. This preserves the original [CS-022 dependency](CS-041-CS-022-observability-and-coverage-law.md#41-goal-and-dependency-gate).

## Implementation sequence

1. Inventory the current CLI, F26 tests, canonical seed inputs and CI jobs. Preserve all working-tree changes from the CS-021d and CS-079 candidate.
2. Add an on-demand GitHub Actions workflow that provisions a fresh PostgreSQL 16 service, applies Alembic migrations, imports the canonical workbook for `maven-demo`, seeds any required templates, and runs the real reconciliation command using the pinned project dependencies. Use the existing CI versions and local disposable service pattern. Give the workflow read-only repository permission.
3. Run focused F26 contracts before the canonical check so a failing canonical check cannot hide broken contract tests. Let the gate's nonzero exit fail the workflow. Report findings and setup errors through the existing redacted output. Keep the workflow manually triggered while approval is pending. After an approved canonical run passes, review adding the standard PR and main triggers and registering the check in branch protection.
4. Use separately scoped synthetic database fixtures for positive and negative controls. Keep negative mutations transactional and isolated from the canonical seed. Extend existing coverage only where the candidate leaves a gap. Keep policy dates, verification status and workbook content unchanged unless supported by an approved source supplied for this work.
5. Codex reviews Claude's implementation and executes the focused, workflow-equivalent fresh-seed, migration and repository checks independently. Record the exact canonical outcome and test counts. Start the CS-021d and CS-079 Claude workstreams only once the user-specified predecessor gate is satisfied. Use [the downstream implementation plan](CS-021d-CS-079-completion-plan.md), and assign disjoint files or worktrees.

## Test stories

| ID | Expected result | Evidence |
| --- | --- | --- |
| 022-T01 | A setup with a matching tenant, a live verified exact supervision citation, and contiguous coverage exits 0. | Real CLI and disposable PostgreSQL under `app_ro` |
| 022-T02 | Missing seed/configuration exits 2. Missing or renamed canonical LAW inventory cannot pass. | CLI setup negative controls |
| 022-T03 | A dated gap, unverified or malformed evidence, incorrect jurisdiction/shape, or a foreign-tenant citation exits 1. | F26 regression suite with version and RLS cases |
| 022-T04 | The workflow invokes the exact live gate after migration and seeding. Its result fails the job on exits 1 and 2. | Workflow contract tests and local execution of the workflow commands |
| 022-T05 | The same canonical check runs on a fresh seed and on a populated upgrade. Promote the workflow to required checks only after both pass with approved evidence. | Independent Codex execution, with migration reversibility tested separately |

## Ownership and acceptance

Claude writes CS-022 code and tests. Codex executes them and records the canonical release result. The release sequence requires a clean canonical run before downstream dispatch. Once it passes, separate Claude agents develop and create tests for CS-021d and CS-079, and Codex runs the individual and combined suites. Keep the story status accurate while the canonical release result or an external approval remains outstanding.

## Execution record

- Claude implemented the [manual workflow](../../../.github/workflows/coverage-law.yml) and real database CLI and workflow contract tests. The workflow and canonical source remain local. Required CI activation is pending.
- Codex independently ran the 27 F26 tests and 59 subtests on both a freshly seeded migration-0046 database and a database seeded at 0037 before upgrading to 0046. Both test runs passed with zero skips. The workflow commands also ran in sequence against a separate fresh database. The canonical gate returned exit 1 on both seed paths for `COV-FPC` linked to `NYC-FPC-COVERAGE`. It reported a date gap before 2026-01-01 and an unverified rule from 2026-01-01 onward.
- The repository suite before the 11 added tests passed 954 tests and 332 subtests with zero skips under PgBouncer. The added tests passed in the independent F26 runs. Eight migration round-trip tests and schema drift, Ruff, spec traceability, test-first, observability and review checklist checks passed. A mutation check verified that the workflow contract rejects a skipped gate, an ignored gate failure and a trailing command that masks a failure.
- CS-021d and CS-079 remain queued until the canonical run passes with approved source evidence.

## Approved demo activation inputs

- The `maven-demo` coverage claim begins on 2026-01-01 inclusive. This is the supported application window for the demo.
- The NYC food-protection supervision rule was approved for the demo on 2025-12-10. Record that date as `verified_on` and retain the source citation for the exact continuous supervisor rule. [NYC Health Code §81.15(a)](https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article81.pdf#page=19)
- Apply the bounded seed change to a fresh database and a database with the legacy canonical seed. Check that tenant-owned modifications survive the upgrade. Run the real gate on both before dispatching downstream development.

## First clean canonical runs

- The canonical gate exited 0 on a fresh migration-0047 seed and on a database seeded with the legacy rule at 0046 and upgraded to 0047. Both runs checked eight coverage rows and 31 labor rows. The populated database passed 33 focused tests and 59 subtests with all database integration checks enabled.
- The final migration and ETL guards passed 103 tests and 72 subtests with zero skips on each database path. A separate populated database with operator-modified coverage, labor and template rows preserved all three edits. The separate migration round-trip passed eight tests. Production activation still requires the combined verification run.
