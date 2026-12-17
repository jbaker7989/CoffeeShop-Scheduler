# Development plan: CS-115, CS-116, CS-117, BUG-111

Date: 2026-12-17
Coordinator and independent validator: Codex
Implementers and test authors: Claude, parallel isolated Orca workers
Integration branch: `jbaker7989/cs115-117-bug111-integration`
Baseline: GitHub main `88f215e`; do not import the dirty manager-time-clock branch.

## 1. Goal and completion contract

Deliver discoverable time-off approvals, honest queue load states, recoverable invalid schedule/attendance filters, and server-enforced unscheduled clock-in review routing. Preserve tenant authorization, CS-113 recovery, correction concurrency, recorded-time semantics, and published schedule behavior.

The user authorizes planning, Claude development and test creation in parallel, Codex execution of tests and independent review, filing reproducible findings as bug stories, and committing/pushing after successful validation. Completion requires actual evidence, not worker assertions. Do not mark work complete while its required acceptance coverage is skipped or failing.

Existing local uncommitted changes are unrelated input. Read only the four selected backlog entries from that checkout, copy their descriptions into the isolated integration backlog, and preserve all other local files. Create worker worktrees through Orca. Do not reset, stash, stage, or commit the original checkout.

## 2. Repository process and artifacts

Follow `coffee-scheduler/AGENTS.md`, `coffee_shop/AGENTS.md`, `coffee_shop/CLAUDE.md`, and `coffee-scheduler/test/SKILL.md`. Read installed Next.js documentation before UI implementation. Maintain spec → failing tests → implementation history. Use generated synthetic identities only.

Artifacts:
- This plan, committed before implementation.
- Four detailed backlog entries, initially In progress; final results and links added after validation.
- Feature acceptance additions in FEATURES.md, with unique IDs and standalone `spec: F#.ac#` test tags.
- Focused story specs/test evidence in each worker's delivery note.
- Behavioral frontend tests in coffee_shop/test and backend unit/gateway/PostgreSQL tests in coffee-scheduler/test.
- Codex validation/review report with commands, counts, skips, findings, and commit evidence.
- New BUG entries for confirmed findings, including reproduction, impact, root cause, acceptance, scope, priority, dependencies, and status.

Codex owns shared FEATURES.md and Backlog.md to avoid workers overwriting concurrent edits. Workers may add story-specific docs, but do not change shared status files or push. Each worker commits tests before production code and supplies commit SHAs.

## 3. Parallel work graph and ownership

Three Claude lanes run from the same committed specification base:
1. UI workflow lane: CS-115 plus CS-116. Own manager layout/navigation, time-off queue, attendance approval/alert components, queue-state helper and tests. Two stories share role/navigation and queue components, so keep them together.
2. Filter lane: CS-117. Own store/date parsing helpers, schedule page, attendance page filter validation, filter tests. Attendance page belongs to this lane; queue lane instead supplies a separately importable attendance panel loader/wrapper contract. Coordinate its props with lane 1; Codex resolves integration deliberately.
3. Attendance authorization lane: BUG-111. Own attendance punch validation, canonical eligible-manager lookup integration, focused backend tests, and only necessary compatibility adjustments in existing attendance tests.

Codex retains integration ownership, spec numbering, dependency installation, disposable database creation, test execution, review, finding allocation, status updates and publication. Worker starts are parallel; follow Orca receipts and wakeups. Workers report via worker_done; questions use ask/reply. Never drive another worker through terminal input.

Dependency order: CS-113 is already in main. CS-115/116 and CS-117 can build independently. BUG-111 uses the existing CS-111 lock and CS-112 approval model. Merge the filter lane and UI lane carefully at attendance composition, then the backend fix, then execute combined tests. No new fallback approver policy (CS-120) is introduced.

## 4. CS-115 — Time-off approvals navigation

Priority P1; XS, approximately 0.5 day.
Expected outcome: owners/managers can discover the existing approval queue from the regular shell.

Implementation:
1. Inspect manager layout, tenant path rewriting, current navigation styles and role guards.
2. Add the exact label "Time-off approvals" pointing at the existing /time-off queue.
3. Use the existing responsive navigation; ensure no fixed-width clipping on phone widths.
4. Derive active state from pathname using the same tenant prefix convention as recovery. Use aria-current="page" on the active entry.
5. Keep employee self-service destination and server role guard authoritative.

Acceptance allocation F30.ac4–ac7:
- AC4: Manager navigation contains a link to the existing time-off approval queue.
- AC5: The current time-off approval destination is identified with aria-current.
- AC6: The navigation remains keyboard reachable in the responsive shell.
- AC7: Employee self-service navigation and manager queue role restrictions remain enforced.

Tests: render navigation for manager/owner, current path with/without tenant prefix, desktop/mobile markup, keyboard link semantics, employee separation, and existing direct-route guard behavior. Avoid source-string-only tests when render/behavior tests are available.

## 5. CS-116 — Honest queue state and recovery

Priority P1; S, approximately 1 day.
Expected outcome: loading and failed lookups cannot masquerade as an empty queue.

Initial scope: manager time-off queue, unscheduled attendance approvals, auto-logout alert panels. Existing independent cover/board panels remain visible if another panel fails.

Implementation:
1. Model pending/success/error explicitly. Empty is a derived successful array of length zero, never the initial state.
2. Treat network errors, malformed JSON, and wrong envelope/row shapes as load failures. Never coerce missing arrays to an empty success.
3. Distinguish 401/403 access failures from transient failures. Reuse existing CS-113 recovery behavior, bounded retries and same-origin credential handling.
4. Make each panel load independently; do not allow one rejection to cancel successful siblings.
5. Provide an accessible retry action that retries only its panel and preserves URL store/day context. Clear stale errors on successful retry.
6. Prevent a late response or aborted/unmounted request from replacing newer state.
7. Preserve successful mutation notices when a subsequent refresh fails. Report a refresh error separately; never replay writes as automatic recovery.
8. Keep reviewer actions disabled while a decision is pending and render actionable failures where the touched flow requires them.
9. Supply an importable attendance panel composition/loader to lane 2; do not independently rewrite attendance/page.tsx.

Acceptance allocation F30.ac8–ac14:
- AC8: A pending queue lookup renders loading instead of an empty result.
- AC9: A successful empty lookup alone renders the empty message.
- AC10: Authorization failures render an access/recovery message.
- AC11: Transient and malformed lookup failures render a retryable error.
- AC12: A failed attendance panel preserves independent successful panel content.
- AC13: Successful retry replaces only the affected panel error and retains filter context.
- AC14: An obsolete or aborted lookup cannot overwrite the current queue state.

Tests: deferred promise initial load; success with rows; empty success; 401; 403; 500; rejected fetch; invalid JSON; missing/nonarray envelope; malformed row; retry success; one failed attendance panel; abort and out-of-order response; successful decision followed by refresh failure. Assert rendered behavior and fetch call counts, not just helper outputs.

## 6. CS-117 — Invalid store/date filters

Priority P1; S, approximately 1 day.
Expected outcome: bad bookmarks explain the bad filter and allow correction without pretending a valid query returned no rows.

Implementation:
1. Parse full search parameter values including repeated fields. An array/duplicate is invalid, not missing.
2. Check store syntax and supported integer range, then membership in the authenticated tenant's current selectable /stores response. Use only permitted stores in recovery choices; unknown or retired IDs never become options or backend roster lookups.
3. Distinguish omitted store defaults (schedule first selectable, attendance All stores) from explicitly invalid input.
4. Strictly validate YYYY-MM-DD as a real calendar date within backend bounds (years 0002–9998). Reject overflow dates, timestamps, empty/duplicate supplied fields and impossible leap dates. Normalize a valid schedule date to its Monday using existing weekStartFor, respecting boundary spillover.
5. Leave absent dates to tenant-local backend defaults; do not invent a UTC "today". Preserve a valid companion filter when correcting an invalid field.
6. Render field-adjacent error and recovery form/link even when no roster can be fetched. Invalid inputs suppress the affected attendance/roster query; independent attendance queue panels can still render.
7. Preserve role/status and tenant routing through correction, navigation and refresh.
8. Handle no selectable stores explicitly. Handle /stores auth/error/malformed responses as a lookup failure, not no stores.
9. Accept valid store/day/week responses with zero rows as genuine empty results.

Acceptance allocation F31.ac8–ac14:
- AC8: Invalid or unselectable schedule store input shows a recovery control.
- AC9: Invalid attendance store input shows a recovery control.
- AC10: Invalid calendar date input shows a field-specific recovery control.
- AC11: Repairing one filter preserves its valid companion filter.
- AC12: Duplicate filter fields are rejected as invalid.
- AC13: A valid query with no records retains a genuine empty state.
- AC14: A tenant without selectable stores receives an explicit no-stores state.

Tests: positive allowed store, negative/zero/unknown/out-of-range IDs, whitespace/junk IDs, retired or foreign IDs, missing defaults, duplicate store/date, invalid leap date, leap day, 0001/9999 boundaries, Monday normalization and overflow, preserving other valid controls, no stores, forbidden/failed /stores, valid empty roster. Render pages with mocked gateway and assert invalid inputs never cause affected data fetches.

## 7. BUG-111 — Server-enforced approver routing

Priority P1; S, approximately 1 day.
Expected outcome: a new unscheduled clock-in always has an eligible reviewer and one approval row, or fails without writing either row.

Policy:
- For a new unscheduled clock-in require manager_id server-side. Return a specific 4xx without writing a punch if absent.
- Validate manager_id against the SAME canonical eligible-manager source used by GET /me/managers, including active owner/manager role, tenant, linked employee, and tenant-local scheduled day.
- Current picker has no employee-selected store on an unlinked punch. Do not invent a store selection or silently tighten to a different store policy. Inspect the canonical function and document its actual scope. A wrong-tenant reviewer is always denied. If a missing store relationship is independently a defect, file a separate story rather than grant authority from client input.
- Reuse the employee advisory transaction lock and perform validation before writes in the same transaction.
- Replay lookup precedes new validation: an already committed request still returns its recorded result if manager availability subsequently changes. Do not create duplicate approvals or permit request identity to rewrite original routing.
- Scheduled punches and non-clock-in punch kinds retain their existing paths.
- No approvers means a clear rejection; the CS-120 fallback policy remains separate.

Acceptance allocation F73.ac36–ac41 (confirm no collision with authoritative SDD IDs before use):
- AC36: A new unscheduled clock-in without reviewer is rejected without a punch.
- AC37: An ineligible reviewer is rejected without a punch or approval.
- AC38: A canonical eligible reviewer creates one punch and one pending approval atomically.
- AC39: Replaying an accepted request returns its recorded result without duplicate rows.
- AC40: Scheduled punches and non-clock-in actions retain their contracts.
- AC41: Failed approval insertion rolls back the punch.

Tests:
- Unit ordering tests prove lock → replay → eligibility → insert, and no insert for rejected review selection.
- Real disposable PostgreSQL tests under app_employee and the production repository, not only owner SQL.
- Gateway tests exercise missing reviewer, malformed ID, staff/viewer, inactive/suspended manager, unlinked manager, unscheduled manager, foreign tenant, unknown UUID, canonical eligible owner and manager.
- Test tenant-local day near UTC midnight, zero eligible managers, replay after eligibility changes, concurrent identical request IDs, and approval insertion failure.
- Update legacy unscheduled-clock-in fixtures explicitly; do not weaken validation merely to keep old tests green.
- Preserve review state labels and correction/sweep lock coverage.

## 8. Independent Codex validation

Prepare isolated dependencies and databases. Never inspect or print environment secrets. Use a disposable local PostgreSQL cluster/container on an unused port and generated credentials, with its own data directory and explicit DATABASE_URL. Run migrate → ETL synthetic seed → rule-template seed as CI. Destructive round-trip uses a second disposable database only.

Record baseline failures before attributing failures to this batch. Execute:
1. Focused new frontend tests, then full npm test.
2. npm run lint; npx next typegen; npx tsc --noEmit. Typegen is required on a clean checkout.
3. Focused BUG-111 unit/gateway/PostgreSQL tests and adjacent attendance, CS-111/112 correction/review, auth and isolation suites.
4. Full Python pytest suite against seeded disposable DB, excluding destructive round-trip; stdlib unittest discovery baseline with explicit safe targets.
5. scripts/ci/check_all_offline.sh origin/main; changed Python Ruff check using project config.
6. Migration round-trip only on separately named disposable target if migration code changes; otherwise existing CI round-trip remains the schema regression gate.
7. Build/render or browser checks for touched UI when runtime permits; responsive/keyboard conclusions must match actual evidence.

Use focused logs under a temporary directory; summarize exact pass/fail/skip counts in the committed validation report. Missing optional agent/runtime tests are disclosed separately from required story coverage. A required gate failure must be fixed or explicitly left incomplete.

## 9. Codex bug and edge-case review

Read final combined diff independently of worker reports. Check:
- False empty states, broad catches, stale data after retry, swallowed malformed envelopes.
- All promise rejection paths and cancellation, parallel panel independence.
- CS-113 authentication recovery, tenant prefix, identity changes and no mutation replay.
- Duplicate query parameters, leap/calendar boundaries, week normalization overflow, no stores, unknown stores and safe recovery.
- React server/client prop serialization, hydration and Hook rules, accessible errors/current navigation.
- Approver authority from canonical records, same transaction, request replay, tenant isolation, role grants, rollback and concurrency.
- Spec identifiers uniqueness, behavioral test coverage, failing-first commit ordering and status consistency.

For every reproducible bug/edge-case defect, reserve the next unused BUG number from both local backlog and current integration baseline. Add a detailed entry and regression; ask Claude to implement the repair where within authorized scope. Distinguish a tested edge case from an actual defect: do not create fictitious bug entries for passing cases. Resolve release-blocking batch defects before completing stories. File unrelated defects Open with explicit impact rather than expanding this batch arbitrarily.

## 10. Integration, status and GitHub delivery

Cherry-pick worker spec/test/implementation commits without dropping their test-first history. Resolve shared attendance composition intentionally and rerun affected tests after resolution. Do not cherry-pick unrelated worker commits or copy private/untracked data.

After Codex review and all required tests pass:
- Update CS-115/116/117 and BUG-111 to Done with actual date, contributors, evidence and relevant commit/PR links. Update only this batch's feature follow-up statuses, not unfinished umbrella features.
- Add final validation report and findings to this plan or a linked Markdown report.
- Check git diff --check and staged paths; commit only scoped changes.
- Fetch main again. If main advanced, merge/rebase non-destructively and rerun checks for affected scope.
- Push the integration branch to origin. Open a concrete PR if supported; merging is not required by the user's push request.
- Watch CI; fix failures and repeat affected local validation before pushing corrections.
- Report plan link, GitHub branch/PR, validation counts, filed findings and any genuine unresolved limitations.

## 11. Execution record

- 2026-12-17: Isolated Orca integration worktree created from 88f215e; original checkout remains untouched.
- Claude UI lane: spec 78cf297, tests 92f901e/51f19da, implementation 23dab52; follow-up fixes 134d4fb (denied reload) and 862412f (transport mount order), each preceded by regression commits.
- Claude filter lane: spec ed39aba, tests cd77540, implementation 0824ff4; follow-up traceability fix 5c31794 and blocking-route fix ab2d940, each preceded by regression commits.
- Claude backend lane: spec 763877e, tests 4deb4cc, implementation ab4f990; captured-instant fix c5bde08, regression 7798b5d; CI opt-in 391bc90.
- The integration branch retains cherry-picked spec/test/implementation history; original worker SHAs above identify delivery, while integration SHAs differ.
- Codex independently ran the full seeded pytest suite (1,660 passed, 81 optional/gated skips), stdlib suite (1,144 run, 78 skips), frontend suite (216 passed), separate migration suite (8 passed), focused reviewer suite (29 passed), extra explicit-gateway auth/isolation suite (38 passed), Ruff, TypeScript, ESLint and all eight offline gates.
- Codex reviewed and filed BUG-114 through BUG-119. BUG-114–118 are fixed; BUG-119 is a separate database-grant follow-up with its own plan.
- Interactive Orca Browser Use was disabled. Actual Next server renders and real React DOM tests passed; phone-width and physical keyboard verification are disclosed as unavailable.
- Full evidence: [Codex validation and review report](./CS-115-CS-116-CS-117-BUG-111-validation.md).
- GitHub delivery: [PR #82](https://github.com/jbaker7989/CoffeeShop-Scheduler/pull/82), pushed branch `jbaker7989/cs115-117-bug111-integration`. The validation report records full results and the PR exposes live CI status.
