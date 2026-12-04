# Completion plan for CS-022, CS-041, and CS-021

## Baseline and delivery order

Start from GitHub main at `a1064eb`. The canonical workbook has 23 VERIFIED, seven
VERIFY and one ASSUMPTION. CS-022's reconciliation CLI and manual workflow are
merged. CS-041 is merged and Done. The CS-021d demo rule is verified. Production
supervision intake remains open. The CS-018 call-out workflow has a tested local
candidate.

1. Prove CS-022 on fresh and previously populated PostgreSQL 16 databases, then
   require its stable Actions check on pull requests to main.
2. Revalidate CS-041 alongside the new compliance paths. Add focused fixes only
   for demonstrated defects in an existing contract.
3. Complete rule evidence and integrate tested CS-021c, d, e and h increments.
   Compare the e/h candidate, PR #56 and local call-out workflow. Select one
   production protected-leave path and a single linear migration history.
4. Stage the payroll rules CS-021a, b and g with synthetic evidence. Keep a
   production rule gated until its actual evidence source and applicability are
   approved. Review each rule independently before promotion.

Use separate spec, test and implementation commits. Keep unrelated forecast and
shift-trade changes out of this delivery.

## CS-022 required PR check

- On a fresh PostgreSQL 16 database migrate to head and load the canonical
  `maven-demo` workbook and templates. In a second database load the legacy
  canonical workbook at revision 0046, seed an operator-edited template and a
  tenant fork, then migrate to head. Verify those changes survive and the real
  `app_ro` reconciliation CLI exits 0 on both paths.
- Keep the approved demo coverage window beginning 2026-01-01 inclusive. Retain
  Mark Brown's 2025-12-10 demo approval date and the exact verified continuous
  supervising coverage rule. Keep the effective start and verification date
  separate.
- Add a `pull_request` trigger for main alongside `workflow_dispatch`, with
  stable check name `Coverage-law canonical check`. Use disposable PostgreSQL,
  read-only GitHub token permissions, pinned dependencies and no path filters.
  Keep migration, canonical import, template seed, F26 contracts and the real CLI
  in that order. Preserve the CLI's distinct nonzero exits for finding and
  setup error and let either fail the job.
- Run the new check on a positive validation PR and prove a negative PR fails
  when the canonical LAW rule is unverified. Complete a green validation run
  against current main before registering the exact Actions check as required.
  Verify effective main rules and preserve other protections. Avoid path
  filters or conditionals that could skip a mandatory check. Mark CS-022 Done
  after the work is merged and the requirement is verified on GitHub.
- Test exact citations, missing verification metadata, applicable jurisdiction
  and metric, abutting legal versions, one-day gaps, overlaps, invalid and
  unbounded ranges, wrong tenant, soft deletion, empty seed and setup failure.

## CS-041 observability regression

- Run F41.ac1–ac7 and the AST inventory check before changes and for each new
  compliance increment. Use the real instrumented boundary with a fake
  transport or a disposable database. Keep exporter tests network-independent.
- Verify the exact operation span, kind, parent, error outcome and cleanup on
  rollback. Exclude SQL values, pay and leave details, personal identifiers
  and raw payloads. Telemetry failure must preserve the business result.
- Prove the gate rejects raw alias/helper calls, including a fixture that also
  makes a correctly traced call. Verify registered adapters pass. Scope
  unavoidable migration inventory entries by owner, reason and exact call site.
  Verify stale fingerprints fail validation. Keep CS-041 Done unless an
  existing acceptance criterion demonstrably fails.

## CS-021 rule increments

Every row needs a primary source/version, effective interval, covered workers
and establishments, approved data owner, expected outcome, and approval record.
Separate unavailable evidence from confirmed inapplicability, planned cost
from actual obligation, and a retry from a correction. Build only with
synthetic data until actual authority is approved for production use.

| Story | Implementation and activation | Minimum tests |
| --- | --- | --- |
| CS-021a call-in pay | Model typed report-for-duty, scheduled shift sequence, attendance, applicability and scoped rates. Implement approved rules and caps for one, two or three shifts. Separate actual wages from the minimum-rate balance. Bind one stable obligation to the report event. Require Attendance and Payroll source approval. | No work, partial attendance, short fixed/irregular shift, overtime, missing/conflicting evidence, effective-date rate and replay without double pay. |
| CS-021b Fair Workweek changes | Use immutable before/after versions, original notice, covered employer, initiator, exceptions and change identity. Encode approved tiers and keep consent, request, exception and payment separate. | Immediately before/at/after 14-day, seven-day and 24-hour boundaries, DST, increases/decreases/unchanged hours, successive edits, missing applicability, prior compensation and replay. |
| CS-021c minor duties | Reuse revision 0050 and its solver, publication and claim consumers. Require approved device/duty mapping and authoritative store/station evidence before widening eligibility. | Ages 13–16, cashier-only, mixed duty, permitted/prohibited equipment, multiple stations, missing/stale evidence, transfers, tenant isolation and soft deletion. |
| CS-021d supervising coverage | Keep demo approval scoped to its supported interval. Require trusted production opening, closing, designated supervisor, credential, break, absence and correction events. Verify each tenant's supported interval before activating a LAW claim. | Handoff, one-second gap, credential expiry, absence, break, closed days, end-exclusive bounds, half-hour closing and concurrent corrections. |
| CS-021e spread of hours | Reuse the pushed workday increment once reviewed. Confirm approved employer workday and scoped basic wage floor. Bind one obligation per employee/employer/workday and reconcile actual punches. | Ten hours and one second over, gaps, midnight/week bounds, both DST transitions, cross-site/employer, missing/ambiguous or out-of-scope rates and replay. |
| CS-021f overnight meal | Obtain written authority for midway latitude, endpoints and exceptions. Preserve the conservative behavior at VERIFY while interpretation remains open. | Six hours and one second over, 13:00/06:00, overnight/DST, fragments, adjacent meal obligations, outside-shift breaks and authorized exceptions. |
| CS-021g clopening premium | Bind both assignments and actually worked evidence to a stable pair. Separate rest and consent decisions from the priced worked-pair obligation. | Eleven hours, same-day and overnight pairs, DST, rescheduling, pair partly unworked, consent, replay and payroll correction. |
| CS-021h protected leave | Select a cause-free production classifier backed by an approved leave authority and bind tenant, employee, interval and source version. Apply the guard before a mandatory employee cover request. Keep manager-led cover and voluntary trades separate. | Protected/ordinary/missing/conflicting facts, boundary/DST, source outage, spoofed request fields, cross-tenant data, replay and sanitized outputs. |

Preserve the verified evening-meal rule. Document `NY-TIPCREDIT-EXCLUDED` as the
existing product assumption. Change a row from VERIFY only after source,
runtime, test and upgrade evidence agree. Use the existing bounded workbook and
template upgrade paths with exact preconditions and tenant-fork preservation.

## Verification and closeout

Run tagged F10, F19, F26, F41 and affected solver, gateway, shift-marketplace,
call-out and payroll tests. Use separate databases for fresh seed, populated
upgrade, roundtrip and concurrent/failure tests. Verify roles and tenant scope.
Race publication against evidence correction and race duplicate payroll
deliveries. Inject failure between writes to verify business state, audit and
outbound events roll back together. Run the repository offline gates, the full
backend suite and affected UI tests. Record exact SHA, results, skipped tests
and GitHub checks. File bugs from reproducible findings and assign missing
production authorities to explicit follow-up work. Keep CS-021 in progress
while a required operational input or evidence approval remains open.

## Delivery evidence

- CS-022 canonical data passed on a fresh database and an upgraded 0046
  snapshot. The populated upgrade kept a tenant fork and an operator-edited
  template. GitHub ran the [positive PR check](https://github.com/jbaker7989/CoffeeShop-Scheduler/actions/runs/47437285804)
  and [rejected an unverified canonical LAW rule](https://github.com/jbaker7989/CoffeeShop-Scheduler/actions/runs/47436028252).
  The [main ruleset](https://github.com/jbaker7989/CoffeeShop-Scheduler/rules/28789552)
  requires the canonical check from GitHub Actions.
- CS-041 passed the existing boundary contracts, the external call-site gate,
  and a mixed adapter/raw-call probe. The probe also detected a stale
  migration fingerprint. CS-041 stays Done.
- [Workday and protected-leave PR](https://github.com/jbaker7989/CoffeeShop-Scheduler/pull/60).
  Disposable PostgreSQL passed 1,187 full-suite tests and 352 subtests, plus
  eight tests on a pristine migration roundtrip.
- [Staged payroll PR](https://github.com/jbaker7989/CoffeeShop-Scheduler/pull/59).
  Call-in, change premium, and worked clopening fixtures have separate stable
  identities. Production source binding, approval, and payroll export remain
  open. CS-021 remains in progress.
