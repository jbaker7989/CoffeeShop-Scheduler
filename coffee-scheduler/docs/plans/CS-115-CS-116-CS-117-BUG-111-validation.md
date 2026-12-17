# Codex validation and review: CS-115, CS-116, CS-117, BUG-111

Date: 2026-12-17. Implementer/test author: Claude. Independent execution, integration and review: Codex.
Plan: [Detailed development plan](./CS-115-CS-116-CS-117-BUG-111-development-plan.md).
Baseline: `88f215e` (`origin/main`). Integration branch: `jbaker7989/cs115-117-bug111-integration`.

## Delivered behavior

- CS-115: tenant-aware Time-off approvals navigation, active-page semantics, wrapping layout and focusable links.
- CS-116: independent loading, successful-empty, access-denied and retryable-error states for time-off and attendance queues; malformed-row protection; abort/stale-response guards; no mutation replay; success notices survive transient list-refresh failure.
- CS-117: strict selectable-store and calendar validation; repeated-field rejection; tenant-safe recovery preserving valid companion values; invalid inputs issue no roster/board read; genuine empty results remain distinct from errors.
- BUG-111: the server requires an eligible reviewer for each new unscheduled clock-in, using the same canonical manager source as the picker. Replay precedes revalidation. Punch and approval writes are atomic.

## Independent test results

Codex ran the commands below directly in the integrated checkout. Worker reports were additional evidence, not substitutes for these runs.

| Check | Result |
| --- | --- |
| Baseline seeded pytest before backend integration | 1,624 passed, 81 optional/gated skips; 550 subtests passed; zero failures |
| Final combined seeded pytest | 1,660 passed, 81 optional/gated skips; 595 subtests passed; zero failures |
| Final stdlib discovery, excluding the separately executed destructive migration module | 1,144 run, 78 skipped; 1,066 passed, zero failures |
| Focused BUG-111/118 unit and real PostgreSQL tests | 29 passed, 45 subtests passed, zero skips/failures |
| Extra explicit-target schedule/authentication/isolation checks | 38 passed, 16 subtests passed, zero failures/skips |
| Earlier adjacent attendance/gateway/approval check | 105 passed, 61 subtests passed, zero failures |
| Frontend `npm test` | 216 passed, zero failures/skips |
| `npm run lint` | Passed |
| `npx next typegen` then `npx tsc --noEmit` | Passed |
| Project Ruff check on every changed Python file | Passed |
| `scripts/ci/check_all_offline.sh origin/main` | All eight gates passed |
| Separate destructive migration suite | 8 passed, zero failures |
| Actual Next server-rendered attendance, schedule and time-off routes | HTTP 200; field errors, tenant links, current destination and initial loading state verified |
| Interactive browser, phone-width and physical keyboard checks | Unavailable: Orca returned `browser_use_disabled`; settings were not changed |

The full pytest skips cover optional agent runtimes, separately opted-in compliance/auth integrations and PgBouncer/collector services. The full run's schedule/HTTP-isolation cases initially lacked GATEWAY_DATABASE_URL; the explicit-target 38-test follow-up then exercised those cases and the adjacent auth/isolation contracts without skips. Actual PgBouncer transaction pooling and the other optional integrations were not claimed as validated. All new BUG-111/118 PostgreSQL cases ran with their explicit opt-in and zero skips.

The frontend tests include 94 real-page filter/render cases, component state/network tests and real React DOM mount-order tests. Real React StrictMode exercises transport installation and unmount cleanup. Responsive/focus assertions verify markup and styles; they are not a claim of interactive device or assistive-technology testing.

## Test environment and commands

Three isolated PostgreSQL 16 containers were used on unused loopback ports. The pytest and unittest targets were independently migrated to head 0063, loaded with committed synthetic ETL fixtures, then seeded with rule templates. The migration suite used its own unseeded cluster so downgrade-to-base could not damage either business-test target. No existing developer/demo database was used. Disposable credentials were fixture-only and are omitted here.

From `coffee-scheduler/`, with `DATABASE_URL` explicitly pointing to the relevant disposable target:

```sh
BUG111_DATABASE_INTEGRATION=1 NO_PROXY='*' python3 -m pytest test/ -q -ra \
  --ignore=test/test_migrations_roundtrip.py --durations=10
BUG111_DATABASE_INTEGRATION=1 NO_PROXY='*' python3 -m pytest \
  test/test_bug111_reviewer_routing.py test/test_bug111_reviewer_db.py -q
python3 -m pytest test/test_bug114_frontend_traceability.py test/test_ci_project_paths.py -q
scripts/ci/check_all_offline.sh origin/main
ruff check --config ruff.toml api/attendance.py api/db.py \
  scripts/ci/check_spec_traceability.py test/test_bug111_reviewer_routing.py \
  test/test_bug111_reviewer_db.py test/test_cs075_time_entries.py \
  test/test_bug114_frontend_traceability.py
```

The stdlib run uses `unittest.defaultTestLoader.discover("test")`, recursively flattens the suite and excludes only IDs beginning `test_migrations_roundtrip.` before running `unittest.TextTestRunner`. This is the same destructive-module separation as CI's pytest job. It was executed with the explicit second disposable target and BUG111_DATABASE_INTEGRATION enabled.

On the third disposable target only:

```sh
NO_PROXY='*' python3 -m pytest test/test_migrations_roundtrip.py -q
```

From `coffee_shop/`:

```sh
npm ci
npm test
npm run lint
npx next typegen
npx tsc --noEmit
```

## Review findings and disposition

| Finding | Reproduction/evidence | Disposition |
| --- | --- | --- |
| BUG-114 | Traceability ignored actual frontend tags and falsely reported F30/F31 follow-ups uncovered | Fixed; gate now inspects both supported test trees; seven fixture regressions plus existing path regression passed |
| BUG-115 | Post-write 401/403 left ready rows/actions mounted | Fixed; denied state replaces stale data; four failing-first regression cases added |
| BUG-116 | Parent passive transport installation ran after child first-read effects | Fixed; layout-effect installation; real React prefixed/unprefixed, StrictMode and one-refresh tests passed |
| BUG-117 | Live Next Attendance render emitted uncached-data/prerender error | Fixed; explicit `instant = false`; export regression and live Next recheck passed without the error |
| BUG-118 | Reviewer day used transaction-start time while punch used later wall-clock time | Fixed; one post-lock server instant drives both validation and recorded timestamp; controlled midnight and real-clock PostgreSQL regressions passed |
| BUG-119 | Restricted `app_employee` SQL directly inserted a pending approval routed to a staff reviewer | Open follow-up; Codex reproduced and rolled back the fixture; requires separate database-grant/schema hardening |

All findings have detailed backlog entries with impact, acceptance, edge cases and dependencies. BUG-119 predates the gateway fix and is not reachable through the corrected punch endpoint; the open story makes the remaining database defense-in-depth limitation explicit.

## Independent review conclusions

- Authority comes from the authenticated tenant/employee context and the canonical scheduled-manager source, never an arbitrary tenant/user lookup.
- Missing, inactive, unscheduled, staff, unknown and foreign reviewers fail without either write. Replay retains original routing after eligibility changes. Real restricted-role tests verify rollback and concurrency.
- Captured time is server-owned and taken after the attendance lock; midnight cannot split the eligibility day from the persisted punch time.
- Queue failures remain distinct from empty results. New mount reads are tenant-scoped and use bounded recovery. A denial removes stale actions; transient post-write failures preserve success.
- Calendar boundaries, duplicate query values, missing stores and lookup failures have explicit recovery paths. Redirect control flow is rethrown rather than swallowed by panel error handling.
- New tests precede their production fixes in commit history. The final traceability gate covers both Python and Node tests.

## Delivery record

All required local checks passed. CS-115, CS-116, CS-117 and BUG-111 are Done on the integration branch; review findings BUG-114 through BUG-118 are fixed and BUG-119 remains Open. This report does not claim a merge to main.

Pushed to `origin/jbaker7989/cs115-117-bug111-integration`; [PR #82](https://github.com/jbaker7989/CoffeeShop-Scheduler/pull/82) contains the implementation, test-first history, completed statuses and this evidence. Code integration through `cde7cf4` passed the full local suites; completion documentation is in `e79c135` and its delivery-link follow-up. The PR displays live CI status.

The three Codex-owned disposable PostgreSQL containers and synthetic UI gateway/development servers were removed or stopped after validation. Worker sessions were released through Orca; worktrees and committed review artifacts remain available. The original dirty checkout was not staged, reset or modified.
