# CS-021e, CS-021h and BUG-062 development and test plan

Baseline is `origin/main` at `6aa4007cc9b1ca68a5eecabba7ba683db16847ae`. CS-021d and CS-079 are in that baseline. Each workstream starts with a failing test tied to its story, develops against the checked-in contracts, and reports the exact commands and results. Codex independently reviews, tests and integrates the three changes. Scope and activation evidence are reviewed separately for each legal rule.

## Parallel ownership

| Assignment | Claude owns | Integration boundary |
| --- | --- | --- |
| CS-021e | Workday and rate model, spread evaluation, publish and open-shift premium call sites, dedicated tests | Owns `compliance/engine.py` if needed. Keep the existing CS-079 claim and approval contract compatible. |
| CS-021h | Canonical protected-leave fact reader, smallest existing schedule or coverage action that can require self-cover, dedicated tests | Uses existing proposal fields. Owns leave-specific API/repository modules and staff communications when needed. Coordinate any shared engine or gateway changes first. |
| BUG-062 | Migration 0017, forecast preflight and operator runbook, dedicated disposable PostgreSQL tests | Preserve the schema contract and revision number. Coordinate before adding any revision. |

CS-021e uses revision 0048 if a schema change is required. CS-021h uses 0049 if both need a migration. Until the dependency is known, coordinate new revisions with Codex. Use only small, necessary changes in shared files. Codex owns shared backlog status, changelog, schema documentation coordination and consolidated verification. In the shared worktree, work only in owned files and leave staging, commit and branch operations to Codex.

## CS-021e · NY hospitality spread-of-hours premium

**Outcome.** Calculate one spread premium for one eligible employee's covered workday when the elapsed span from the first start to the last end exceeds ten hours. Include intervening off-duty time and shifts at another location under the same covered employer and workday. The source of truth for workday bounds, legal scope and the applicable basic minimum rate must be explicit. [NY Department of Labor Hospitality Industry Wage Order, §146-1.6](https://forms.labor.ny.gov/WP/CR146.pdf#page=8)

1. Trace the current DB snapshot, live/published shifts, proposal candidates, premium quote builder and revalidation callers. Pin today's supported behavior with F10/F19 compatibility tests and identify the existing workday definition, if available. Introduce or extend a typed tenant-scoped workday model with stable identity, an IANA zone and trustworthy bounds. Define the behavior for an assignment crossing a workday boundary from approved input. Reject ambiguous or missing facts through the existing rule gate; a guessed midnight or store time zone can silently underpay.
2. Gather all effective intervals for the same employee, employer and workday in one consistent repository snapshot. Dedupe equivalent shifts, ignore canceled or deleted rows, and merge proposal changes without counting a superseded version. Calculate elapsed span in absolute time with explicit aware input. Keep different employers, tenants and workdays separate. Derive quote identity from the tenant, employee, applicable employer, workday and premium kind. Retain policy and rate versions as provenance and bind them into quote revalidation.
3. Resolve the effective basic minimum using workday date, covered jurisdiction and canonical rate data. Require defined precedence for overlapping rate rows. A missing, ambiguous or mismatched input stays on the existing fail-closed verification path. Use decimal currency and stable rounding. Preserve unrelated premium rules and current canonical activation state.
4. Exercise the same evaluator through manager publish and worker claim/approval where they produce premium decisions. A second evaluation of the same workday must never quote another full premium for an existing entitlement. A material change to the workday, eligibility, scheduled intervals or amount must invalidate stale acknowledgement. Keep scheduled premium estimates separate from actual payroll.

| Case | Required evidence |
| --- | --- |
| Threshold and elapsed time | Exactly ten hours, first supported precision above, unpaid gap, unordered and duplicate intervals, overlapping intervals, overnight and both DST transitions |
| Workday and employer scope | Same vs. different employer and tenant, different stores with shared coverage, overlapping/adjacent workdays, deletion/cancellation, replacement crossing a workday boundary |
| Rate authority | Distinct effective rates across regions and dates, cents and decimal rounding, overlapping and missing rates, no use of employee wage or tip credit |
| Workflow integration | PostgreSQL-backed canonical shift snapshot, publish/claim/approve quote parity, concurrent claims/retries, unchanged non-spread premiums, stale approval when facts change |
| Activation | Existing canonical audit succeeds and unsupported or unverified coverage stays gated |

## CS-021h · Trusted NYC protected-leave facts

**Outcome.** At the real action boundary, prevent requiring an employee to find coverage for covered leave. Derive the protected fact from tenant-scoped canonical authority and the self-cover requirement from server action semantics. Use an effective, cause-free classification. [NYC DCWP Protected Time Off FAQ](https://www.nyc.gov/site/dca/about/paid-sick-leave-FAQs.page)

1. Trace existing time-off records, call-out/coverage messages, eligibility checks and proposals. Locate the actual path that could require an employee to provide a replacement and the existing authenticated authorization and tenant-scoped transaction. Document the chosen boundary and why callers cannot bypass it. If the boundary is absent, implement the smallest real workflow service or entry point that establishes it and preserve optional or manager-driven coverage search.
2. Resolve only the scoped employee and interval through a tenant-restricted canonical reader. Model protected, ordinary and unknown distinctly with an effective range and trusted source/version or equivalent auditable lineage. Ordinary time-off type, free text, workflow approval and employee declarations are insufficient by themselves. Keep reasons, medical data, leave identifiers and the protected classification out of responses and unrelated logs. Use existing role and RLS patterns and update the schema inventory if needed.
3. At the trusted producer assemble the existing `protected_leave` and `requires_employee_to_find_cover` fields before the guarded action. Protected and unknown must fail closed for mandatory employee self-cover. Preserve authorized ordinary coverage and optional supervisor-led coverage. Recheck stale or changing authoritative facts inside the action transaction, including retries. Keep the canonical rule in its current verification state unless the approved source and production evidence are confirmed. A restricted synthetic fixture can prove behavior while source approval is pending.
4. Document who can supply/reconcile authority and how the program behaves when classification data is absent or temporarily inaccessible. Wire the policy check before sending a message, making a task or mutating workflow state. Prefer explicit errors and coverage alternatives already supported by the product.

| Case | Required evidence |
| --- | --- |
| Trust boundary | Forged protected/ordinary and self-cover fields rejected or ignored, unauthorized write cannot create an authoritative fact, tenant and employee isolation under actual deployed roles |
| Record lifecycle | Exact half-open interval boundaries, partial coverage, cancellation or withdrawal, conflicting classifications, unknown/missing data, stale reclassification or dependency failure |
| Real workflow | End-to-end synthetic protected leave denies required self-cover before side effects, ordinary succeeds when authorized, optional/manager flow works, repeat or concurrent request does not duplicate state or messages |
| Privacy | Stable minimal response and no reason, protected classification or private record data in messages or application logs |
| Compatibility | F14/F19 contracts, time-off and canceled-workflow regressions remain green, verification gating stays intact |

## BUG-062 · Forecast migration 0017 on populated PostgreSQL

**Outcome.** Operators can run a read-only preflight ahead of upgrade and see actionable counts. Valid populated databases reach the same final schema. Invalid ones fail clearly, without losing rows or committing partial DDL.

1. Provide a documented, deterministic per-rule preflight covering the eight NOT NULL columns, interval ordering and minimum, both tenant-composite foreign keys, and duplicate live identity. Ignore soft-deleted rows only for live uniqueness. Align PostgreSQL null and numeric semantics exactly with historical 0017; call out the later finite-value migration separately. Report safe counts and rule identifiers, without row data. Document ownership/role requirements so RLS cannot silently produce a false clean report.
2. Bound installation locks. Use staged checking and validation where transaction boundaries actually release disruptive locks, or use an explicit bounded maintenance-window approach and document what still blocks during scans. Preserve atomicity or prove safe retry after every staged failure, including leftover invalid indexes. Review concurrent writers entering after preflight, migration restart, lock timeout, statement timeout and downgrade. Keep final names, nullability, FK and partial-index definitions identical.
3. Fail before expensive DDL on known invalid data. Runbook must say which checks to run, how to correct data with ordinary owner controls, how to confirm retry readiness and how to handle installations already past 0017. Avoid automatic backfill, deletion or quarantine. Cross-link from `docs/contracts/forecast-output.md`.

| Case | Required evidence |
| --- | --- |
| Per-rule diagnostics | Each null independently, all interval inequalities, each FK with the same key present only in another tenant, a true live duplicate, allowed soft-deleted duplicates, multiple simultaneous findings |
| Populated compatibility | PostgreSQL 16 at 0016 with valid synthetic rows, upgrade to 0017 and head, row equality, final constraints enforce new writes, schema drift gate clean |
| Operational failure | Separate reader and writer sessions, lock or timeout behavior, data race after preflight, clean revision and catalog on failure, safe retry |
| Reversibility | Populated 0016→0017→0016→0017, pristine base→head→base→head, final names and downgrade cleanup |

## Codex verification and handoff

1. Verify touched files against their contracts and agent guidance. Run the focused story tests and relevant F8, F10, F14, F19, F43, CS-079, publish, time-off, security and traceability regressions.
2. Use disposable PostgreSQL 16 with independent connections and actual application roles. Run the populated 0017 regression and pristine migration roundtrip in separate databases. Use PgBouncer/OTel where the full suite gates require them. Run the backend suite, schema-drift check and canonical demo run. Include UI tests if a UI-facing contract changes.
3. Report exact commands, results and skips. Reproduce candidate regressions independently before filing a new story. Each story records expected and observed behavior, impact, test and status. Changes remain candidates until required technical gates and any separate authority approvals are satisfied.
