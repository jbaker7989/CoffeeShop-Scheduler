# CS-021c, CS-018a and BUG-057 development and test plan

## Baseline and delivery

Work from `origin/main` at `6aa4007cc9b1ca68a5eecabba7ba683db16847ae` in a dedicated Orca worktree. CS-021e, CS-021h and BUG-062 have a separate unmerged candidate. Keep its files and statuses intact. The three Claude assignments run in parallel. Codex verifies each handoff against the real entry points and runs the integrated gates.

| Assignment | Owned files and boundary | Coordination |
| --- | --- | --- |
| CS-021c | Minor-duty evidence, compliance engine, scheduler and publication consumers, dedicated tests, optional migration 0050 | Owns compliance and publication changes. Reserve 0048/0049 for the prior candidate. If schema work is needed, develop 0050 after the current 0047 head and coordinate linear rebasing when branches land. |
| CS-018a | F14 read-only cover search service, API/repository adapter if needed, dedicated tests | Uses the existing compliance evaluator and trusted store facts. Avoid editing the engine, publication or shared open-shift code without coordination. |
| BUG-057 | Tenant routing/configuration, deployment settings and tests | Owns routing-related configuration and auth routing regressions. Coordinate shared API factory or registry edits. |

Start from the checked-in spec and add a story-specific SDD when the umbrella acceptance criteria are insufficient. Write red unit and integration tests before implementation. Record the failure and subsequent exact passing commands. Use synthetic tenants and records. Seed only disposable databases and keep fixture scope local. Ask Codex to coordinate shared registry, migration inventory and docs edits. Leave staging, commits and status updates to Codex.

## CS-021c · Evaluate minor eligibility by duty and equipment

The current model uses a role-title proxy. For an age subject to the rule, the engine needs a complete, effective set of duties and relevant equipment for the actual assignment. Permit an explicitly classified job only when every duty is supported by trusted evidence. Retain the existing canonical verification state and conservative production behavior while inventory and policy approval are pending. [29 CFR §570.33](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.33), [29 CFR §570.34](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.34)

1. Trace `FED-MINOR-1415-OCCUPATION` from the canonical rule through engine `_role_eligibility`, generator/solver, schedule publication, and claim eligibility. Record the compatibility cases that already rely on the conservative legacy path. Identify the trusted source for complete station/assignment duties, device type, work operation, and effective version. Use a restricted test fixture until an approved source is indicated.
2. Define a typed, bounded contract for duty and equipment facts. Include tenant, store, stable station/assignment identity, half-open validity and provenance. Model explicit completeness and distinguish absent, incomplete, conflicting, expired and archived evidence. The scheduling request, role title and free text cannot assert authority. Treat tenant composite keys, actual roles, concurrent evidence changes and per-store isolation as part of the contract.
3. Use a small, auditable duty/equipment mapping with source citations. Distinguish documented automatic coffee equipment from food-grinding and other restricted duties. An unknown machine described as “espresso” must stay unknown until its permitted operating class and task are established. Evaluate every duty across all active assignment segments. Preserve tighter constraints from other rules and handle ages outside 14–15 through their existing rule paths.
4. Load the trusted evidence through the same path for solver candidates, publish checks and employee claims when these use the rule. Recheck against the normal schedule/evidence lock or transaction mechanism where required. A role-only or deliberately incomplete record must never broaden eligibility. Measure query count against a multi-store schedule and avoid per-candidate N+1 queries. Keep denial reasons audit-friendly with minimal employee data.
5. Keep canonical workbook and template verification unchanged unless an authorized source and the activation requirements are satisfied. Document how operations provides evidence and how unknowns appear to schedulers.

| Area | Required tests |
| --- | --- |
| Age and legal scope | Ages 13/14/15/16, birthday at venue-local boundary, unchanged unrelated minor and adult rules |
| Occupation | Cashier-only versus mixed duty, sourced device types and operations, unknown/ambiguous device, unsafe cleaning or preparation, multi-station assignment |
| Evidence | Missing, incomplete, expired, overlapping, archived or cross-tenant rows, rejected request authority, unauthorized DB write, stale evidence between generation and publish |
| Runtime | Real PostgreSQL roles, solver excludes a disallowed candidate, publication denies an unsafe persisted assignment, open-shift eligibility agrees, unchanged canonical audit |
| Schema and cost | Fresh and upgraded populated PostgreSQL, migration reverse path, no query amplification for repeated assignments |

## CS-018a · Find eligible, legal cover

Deliver a read-only F14 service that ranks available replacements for a canonical published assignment or typed planned opening supported by existing workflows. The caller receives a deterministic shortlist and bounded reason codes for exclusions. A later action owns approval, schedule mutation, staff outreach and protected-leave handling.

1. Trace existing shift, availability, employment scope, training, credentials, coverage and compliant candidate contracts. Reuse CS-013 and the policy/coverage inputs used by publish and CS-079. Share verified rules where practical. Never create an open-shift posting or depend on quote signing to answer a search. Add a typed application entry point callable by CS-018b and appropriate to existing manager authorization. Avoid a new publicly exposed endpoint unless the story genuinely needs one and coverage includes authorization.
2. Load the target and candidate context in a coherent tenant-scoped read transaction. Tenant comes from authenticated context. Resolve real IDs and the exact venue-local/UTC time interval. Refuse missing, historical, cancelled, superseded or deleted shifts as defined by the existing workflow, and exclude the unavailable original worker. Do not infer site, skill, qualification or shift overlap from a label or request body.
3. Apply hard eligibility before scoring. Consider continuous employee availability, time off, concurrent cross-store assignments, minimum rest, weekly hours, minor rules, job/skill and location eligibility, credentials and combined crew impact on key-holder or supervisor coverage. Unknown facts fail conservatively according to the owning rule. Any unsupported context produces an explicit reason. Limits, policy date and evidence come from the same snapshot.
4. Rank deterministically using the backlog dimensions and a stable final tie-break. Document precedence and direction, use typed values, and cap the evaluated candidate/result set with clear behavior if a limit is hit. Return minimal explanation codes that help the authorized manager choose cover while omitting leave reasons, raw pay, protected status and credential contents. Preserve shortlisting as advisory and ensure later approval can re-evaluate it.
5. Keep the service free of writes and messaging effects. Avoid duplicating lawful behavior across workflows. If integrating the newer minor-duty contract is unnecessary for first delivery, consume the stable existing evaluator and run both changes in the combined suite.

| Area | Required tests |
| --- | --- |
| Trust | Valid manager service path, wrong role or tenant, deleted/superseded targets, same IDs across tenants, no private detail disclosure |
| Eligibility | Availability edge and no gap, approved time-off overlap, full-week maximum, rest threshold, endpoint adjacency, cross-store overlap and unknown scope, minor/duty denial |
| Coverage | Failed or expired credential, missing crew input, removing the original assignment before judging candidate crew, key-holder/supervisor bounds, positive candidate |
| Ranking | Input-order-independent ties, clear reasons, none eligible, caps and bounded query cost, DST/overnight and missing availability |
| Side effects | Repeat yields stable result, PostgreSQL read-only path leaves schedules, audit, posting and message state untouched |

## BUG-057 · Require an explicit trusted proxy in routed production

Tenant routing in production behind a proxy requires a validated trusted network configuration for client attribution. The opt-in production path should reject empty or unusable configuration at startup with operationally actionable feedback. The dev and routing-disabled paths keep their existing local behavior.

1. Trace environment loading through `tenant_routing_config_from_env`, the production app factory and any direct configuration injection. Validate mode normalization, absent/blank/all-delimiter configuration, invalid IPv4/IPv6 and global catch-all ranges. Keep the accepted direct connection and local development contracts explicit. Empty values must not silently select a trusted default. Use the established configuration error type and avoid emitting secrets.
2. Preserve the reviewed proxy trust boundary. An untrusted direct peer cannot influence client IP using forwarding headers. A trusted ingress must replace or sanitize the forwarding chain according to the supported topology. Do not broaden existing trust or add a new topology as part of this bug. Document ingress setup, `TRUSTED_PROXY_CIDRS`, the application’s direct peer, and the expected startup failure and recovery.
3. Verify configuration through the production startup path and verify client attribution through the actual gateway. Demonstrate distinct throttle and audit attribution for two clients behind an authorized proxy using controlled synthetic headers and addresses. Check IPv4 and IPv6, disabled routing, and malformed or repeated forwarding values. Preserve tenant bind, CORS/CSRF, cookie and existing single-tenant behavior.

| Area | Required tests |
| --- | --- |
| Startup | Production with explicit valid CIDR starts, missing/blank/unusable input refuses, normalized production mode, development and routing-disabled behavior |
| Trust | Valid trusted peer attribution, untrusted peer ignores forwarded values, malformed/duplicate headers use existing safe behavior, no unverifiable proxy defaults |
| Regression | F70 routing, F61 login/throttle/audit, CS-030 gateway, documented deployment procedure |

## Independent verification and bug reporting

- Check every handoff against the acceptance matrix and inspect the changed and untracked files for Ruff, spec-ID traceability, review checklist and CS-041 observability. Verify real application entry points and make sure persisted role grants match the design.
- Use disposable PostgreSQL 16 with the canonical fixture and template seed. Run focused tests, the full backend suite with PgBouncer and OTel gates where supported, schema drift and the canonical compliance gate. Run a pristine migration roundtrip separately when schema changes are present. Exercise UI or API contract regressions when touched.
- Reproduce failures with isolated fixtures before adding backlog bug stories. Record expected and observed behavior, impact, an actionable test and status grounded in verification. Distinguish a source approval blocker from a development regression.
