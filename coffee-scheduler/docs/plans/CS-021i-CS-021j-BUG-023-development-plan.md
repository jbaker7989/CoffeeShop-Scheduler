# CS-021i, CS-021j, and BUG-023 Development Plan

**Status:** Implementation plan
**Prepared:** 2026-12-05
**Source of truth:** `coffee-scheduler/Backlog.md` and the current compliance/test-first contracts.

**Execution update (2026-12-06):** BUG-023 is implemented and verified by the work described below. CS-021i and CS-021j remain planned; this update does not mark or implement them. The current branch now includes migration `0050`, so the earlier stale-checkout warning was resolved by fast-forwarding before implementation.

## Summary

Implement CS-021j’s approved, effective-dated equipment classification catalog first, then CS-021i’s trusted producer of per-assignment duty/equipment evidence. The producer must consume canonical roster facts and the approved catalog; request-supplied claims and job titles alone must never authorize restricted work. Keep the federal minor occupation rule fail-closed and at `VERIFY` until both stories and their legal evidence are approved.

BUG-023 is an open F60 specification defect: the blanket requirement that every domain table carry `tenant_id` does not identify shared global reference tables or define their write policy. Resolve this alongside the CS-021 work by documenting a named global-table exception set and enforcing read-only access for `app_rw`; trusted ETL/global-admin paths own writes.

## Baseline and sequencing

1. Start from the current canonical `coffee-scheduler/` branch and confirm its migration head, `FED-MINOR-1415-OCCUPATION` schema, canonical roster fields, and existing duty-evidence tables. The local checkout observed while preparing this plan does not contain migration `0050` even though the backlog references it; reconcile this baseline before implementation. Do not infer or recreate migration history from a stale tree.
2. Implement CS-021j first: obtain an approved classification dataset and its primary-source references; persist and expose it through a narrow read-only lookup. Do not ship a guessed or illustrative classification as approved data.
3. Implement CS-021i against that catalog: derive typed evidence from canonical roster/assignment records inside a trusted server-side path and persist evidence using the established migration-0050 contract.
4. Run focused unit, integration, security-boundary, migration, and regression checks. The rule remains `VERIFY` unless legal review and the existing verification workflow separately approve promotion.

## CS-021j — Approved equipment classification catalog

### Intended behavior

- Replace synthetic device mappings with an explicitly approved catalog classifying equipment against the applicable 29 CFR §570.33(e)/§570.34(i) categories.
- Each catalog record has a stable equipment key, classification outcome, legal source citation/URL, approval reference, and effective-from date; an optional effective-to date bounds its validity. Avoid relying on display names or fuzzy matching for a legal decision.
- Lookup is deterministic for an equipment key and an assignment date. No current applicable record, conflicting applicable records, malformed catalog data, or unknown equipment returns an explicit **unknown/unapproved** result; the compliance boundary treats that result as ineligible.
- Catalog edits require the trusted compliance/data administration path. Ordinary schedule requests and `app_rw` request payloads cannot create or alter approved classifications.

### Implementation work

- Add or extend a versioned catalog storage contract consistent with the existing migration-0050 evidence model. Include uniqueness/exclusion guarantees preventing overlapping effective periods for the same normalized equipment key.
- Seed only classifications that have an approved source and approval record. Preserve old rows for audit/history; represent corrections with a new effective version rather than silently rewriting past decisions.
- Add a typed catalog resolver that normalizes only documented key formatting (such as surrounding whitespace and case), returns the classification plus provenance, and fails closed on missing or ambiguous data.
- Update compliance rule evaluation to use catalog results. Keep legal meaning and role semantics separate: an approved equipment class is evidence, not a blanket approval for every duty or employee.
- Document the approval/update process and the rule’s verification gate. Do not promote the rule to `VERIFIED` as part of code-only completion.

### CS-021j acceptance and tests

- Approved permitted equipment and prohibited equipment resolve to their approved classes and carry source/approval provenance.
- Unknown keys, no effective record, expired records, future-only records, duplicate/overlapping records, and malformed classifications fail closed.
- Effective-date boundaries are deterministic: `effective_from` applies inclusively; `effective_to` (when present) is exclusive, consistent with the repository’s effective-dating convention.
- Case/whitespace normalization behaves as documented; punctuation or aliases not explicitly registered do not accidentally match another device.
- A request cannot inject a catalog classification, source reference, or approval state.
- Database constraints reject invalid classes, missing required provenance, and overlapping active periods; migrations upgrade and downgrade cleanly without altering unrelated data.

## CS-021i — Trusted duty/equipment evidence producer

### Intended behavior

- Derive assignment duty/equipment facts from canonical roster and assignment records in a trusted service path. Do not accept duty claims from client input, role titles, free-form notes, or unverified imports as proof.
- Resolve every equipment reference through CS-021j. Persist typed evidence with tenant, employee/assignment, duty, equipment key/classification, effective date, and provenance sufficient to trace the canonical source and catalog version.
- Evaluate mixed-duty assignments using the union of actual recorded duties/equipment. If evidence is incomplete, stale, cross-tenant, or inconsistent, do not infer that the assignment is safe.
- Preserve the existing conservative behavior when migration/tables are unavailable or no evidence exists: only the established `Register`-only allowance remains; broader eligibility requires complete trusted evidence.

### Implementation work

- Add a server-side producer/service that accepts canonical assignment identifiers, loads tenant-scoped roster facts, resolves equipment via CS-021j, validates the evidence set, then writes using the existing trusted database role/transaction boundary.
- Derive tenant and employee identity from authenticated/canonical database context, not caller-controlled fields. Verify every referenced assignment and equipment record belongs to the same tenant and employee scope.
- Make production idempotent for the same source assignment/version: retries update or no-op deterministically and do not create duplicate evidence. A changed canonical source creates a traceable new version or replaces current evidence according to the existing table contract; never leave multiple current facts for one key.
- Wire the producer into the real roster/assignment lifecycle so evidence is refreshed on relevant changes and cannot silently remain stale. Keep the operation atomic: either the whole evidence set is current or the previous trusted state remains and the assignment is treated conservatively.
- Feed the producer’s typed result into the compliance judge. Avoid broad exception swallowing; operational failures are observable, while eligibility remains fail-closed.

### CS-021i acceptance and tests

- Canonical register-only assignment produces only the Register evidence and remains eligible under the existing conservative rule.
- Canonical mixed cashier/prep assignment produces both duties and resolves equipment from the approved catalog; the judge evaluates the actual set end to end.
- Prohibited equipment, unknown equipment, missing duty, incomplete source records, conflicting records, and expired/stale evidence do not widen eligibility.
- Forged request fields for duty, equipment, tenant, employee, source, or classification are ignored or rejected; they cannot alter persisted evidence or judge outcome.
- Cross-tenant identifiers cannot read, write, or influence evidence. Test both service authorization and database row-level isolation using the actual application role.
- Retry/replay does not duplicate rows; concurrent refreshes cannot leave two contradictory current evidence sets; source changes invalidate or version prior evidence predictably.
- Unprovisioned schema/table, database timeout, and resolver failure produce a safe, explicit fallback and a diagnosable error/metric; no exception path silently grants broader eligibility.
- Regression tests preserve the rule’s existing Register-only fallback and verify the rule stays `VERIFY` pending legal approval.

## BUG-023 — Explicit policy for global reference tables

### Intended behavior

- Define a small, named set of truly global reference tables that are intentionally tenant-less. Do not expand the exception to operational/domain data that varies by tenant.
- Global reference tables are readable by application roles only where required, but `app_rw` cannot insert, update, delete, truncate, or alter them. Their mutation path is a controlled ETL/global-admin role, outside ordinary tenant request processing.
- Tenant-owned data retains its existing `tenant_id`, RLS, and tenant-scoped write policy. The global-table carve-out must not weaken tenant isolation or make data from one tenant writable through another tenant context.

### Implementation work

- Inventory all tables used as shared reference data, starting with the backlog’s `weather_codes` example. For each candidate, verify its data is identical across tenants, identify its actual writers, and record whether it is global or tenant-owned. Do not infer global status from a missing `tenant_id` alone.
- Add the explicit global-table set and rationale to the F60 multi-tenancy architecture/contract and correct the over-broad F60 acceptance wording to say every tenant-owned domain table is tenant-scoped, with named global reference exceptions.
- Align database grants and migration ownership with the documented policy: revoke mutation privileges from `app_rw` on the approved global tables; grant only the minimum read privilege needed. Keep ETL/global-admin writes explicit and testable.
- Update tenant-scoped prune/cleanup logic so it can never delete global reference rows. Preserve the existing BUG-009 weather-code protection and generalize only where the inventory justifies it.
- Add catalog-driven tests that compare the documented exception set with actual tenant isolation/table metadata and fail when an unreviewed tenant-less table or an undocumented global table appears.

### BUG-023 acceptance and tests

- Every tenant-owned domain table remains tenant-scoped under the existing isolation contract; every tenant-less shared reference table appears in the documented named exception set with an owner and write policy.
- `app_rw` can perform only intended reads on global tables; INSERT, UPDATE, DELETE, and TRUNCATE attempts are denied by PostgreSQL, including when a tenant context is set.
- The controlled ETL/global-admin role can perform its required seed/update operation; it cannot accidentally bypass tenant RLS on tenant-owned tables beyond its existing authorized scope.
- Tenant-specific cleanup/prune operations leave global reference rows unchanged.
- A schema/catalog regression catches a new unscoped table, an undocumented exception, or a grant that reintroduces application writes.
- Upgrade/downgrade tests prove privilege changes are reversible and do not change table contents or unrelated grants.

## Cross-story validation, rollout, and completion gates

- Add tests before implementation changes, following the existing CI test-first contract. Keep new unit tests offline and deterministic; use a disposable PostgreSQL database for schema, RLS, effective-date, transaction, and concurrency cases.
- Run focused CS-021i/j tests, BUG-023 privilege/catalog tests, compliance engine tests, migration round-trip tests, tenant-isolation tests, then the repository’s required checks. Record exact commands and results in the PR.
- Review the migration on an empty database and a database with representative existing evidence. Any backfill must be explicit, auditable, tenant-scoped, and safe to rerun. No production seed may contain invented legal approvals.
- Do not claim legal compliance or promote `FED-MINOR-1415-OCCUPATION` to `VERIFIED` until the approved catalog/source evidence and the project’s legal-verification gate are satisfied.
- Update the backlog status only after code, tests, migration, documentation, and independent review meet the acceptance criteria. Keep CS-021k (solver per-slot wiring) separate; this plan does not make the solver less conservative.

## Key risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Synthetic or stale equipment mapping is treated as legal authority | Require approved provenance and effective dating; unknown/ambiguous lookup denies expansion. |
| Client or role-title claims bypass trusted evidence | Derive facts only from tenant-scoped canonical records and trusted server/database paths. |
| Partial writes create contradictory evidence | Use one transaction, uniqueness constraints, idempotency, and concurrent-refresh regression coverage. |
| Historical assignments are evaluated using today’s catalog | Resolve against assignment date and retain catalog/evidence provenance. |
| Stale local migration history causes incompatible schema changes | Reconcile with the canonical current branch and migration head before coding. |
| Global-table exception weakens tenant isolation or permits uncontrolled writes | Keep the exception set explicit, least-privileged, catalog-tested, and separate from tenant-owned tables. |
