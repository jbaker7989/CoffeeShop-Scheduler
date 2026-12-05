# Parallel dev plan — CS-021g, CS-021b, CS-091 (premium pricing)

**Created:** 2026-12-05 · **Author:** Jason Baker (+ Claude Code)
**Base:** current `main` (`45c7b7f`).
**Theme:** make Fair Workweek premiums *priced* end-to-end — the compliance engine emits them (CS-021g clopen, CS-021b change), and the CP-SAT objective trades them off (CS-091).

## Why these three go together (and how to parallelize)
- **CS-021g** (F19, engine): price the `NYC-FWW-CLOPEN` $100-per-instance premium — today the `rest_hours_between_shifts` handler returns only PASS/FAIL.
- **CS-021b** (F19/F28, engine): price the `NYC-FWW-CHANGE-PREMIUM` tiered ($10–$75) premium — today the `premium_amount` handler fail-closes on prose tiers.
- **CS-091** (F11, solver): encode schedule/crew-scoped premium verdicts as CP-SAT cost terms over the assignment variables, so the solver can trade a premium against the labour cost that triggers it.

**Dependency reality (so "parallel" is honest):**
- CS-091 *consumes* what CS-021g/CS-021b *produce*. The solver can only price a premium the engine emits.
- CS-021b additionally needs a **posted-schedule baseline** (original-vs-changed record) that the solver has no input for — a greenfield solve has no "change", so its price is $0. That baseline is an **F14/F74 concern** (`CS-078` publish+versioning, `CS-018`/`CS-079` re-plan), **out of scope here** and flagged as the blocking dependency.

**The linchpin — freeze the integration contract first (Day 0, together), then build in parallel:**

### Shared contract: priced premium verdict → solver
The engine already returns, per candidate, `LegalityVerdict(allowed, binding, premiums)` where `premiums` is a tuple of `(rule_id, Decimal amount)`; the solver sums per-assignment premiums into `SchedulingModel.premiums` and prices them in `objective.py`. Extend this into a single typed shape that also carries **schedule/crew-scoped** premiums with their **scope** and **stable identity**, so CS-091 can build against it before CS-021g/CS-021b are done:

```
PremiumQuote(
    rule_id: str,
    amount_cents: int,              # integer cents, solver-ready units
    scope: "per_assignment" | "pair" | "workday" | "crew" | "change",
    identity: tuple,                # stable key: e.g. (emp, dayD, dayD+1) for a clopen pair
    consent_required: bool,         # clopen: priced regardless of consent; consent governs legality, not price
)
```

- CS-021g/CS-021b emit `PremiumQuote`s (scope `pair` / `change`).
- CS-091 builds the objective pass that turns any `PremiumQuote` with a `pair`/`crew`/`change` scope into a CP-SAT term over the assignment vars named by `identity`, independent of which rule produced it — so it can be built and unit-tested with **injected/stubbed quotes** while the engine stories are still in flight.
- Land this contract (types + the empty-but-wired solver pass + a stub producer) as a tiny **shared prep PR first**; the three stories then branch from it and merge back independently.

**Branches (one worktree each off the shared-contract commit):**
`compliance/cs021g-clopen-premium`, `compliance/cs021b-change-premium`, `solver/cs091-premium-objective`.

---

## CS-021g — Price the NYC-FWW-CLOPEN $100 clopening premium (F19 · engine)

### Current state
`engine.py` `_judge_rule`, key `("rest_hours_between_shifts", ">=", "HOURS")` (≈line 1096): returns PASS when `gap >= 11`, else FAIL ("clopening rest Xh < 11 without consent"). Round-3 work already made consent **non-waiving** (`NON_WAIVABLE_BY_CONSENT_RULES = {"NYC-FWW-CLOPEN"}`), so a clopening cannot be PASS-by-consent — but the **$100 per-instance premium (§20-1231, owed regardless of consent) is never emitted as a PREMIUM**. Precedent to mirror: the spread-of-hours handler (key `span_hours`) emits `_result(rule, "PREMIUM", _money(floor), …, workday.quote_key(rule.rule_id))` — a priced premium with a stable workday identity.

### Design
1. **Structured premium amount.** The $100 is currently prose. Add a structured source: a `value_num`/dedicated column on the `NYC-FWW-CLOPEN` rule row (preferred — mirrors how other priced rules carry a number), or a documented premium-amount field. The handler must **fail closed** (as `premium_amount` does) if the amount isn't a finite structured value — never invent $100.
2. **Clopening-pair identity.** A clopening is a *pair* of shifts (prior close day D, next open day D+1) with `rest_gap < 11h`. Build a stable `clopen_pair` identity analogous to `Workday.quote_key`: `(tenant, employer, employee, dayD.isoformat(), dayD+1.isoformat(), "NYC-FWW-CLOPEN")`. Reuse `_rest_gap(proposal, zone)` for the gap; reuse the workday/zone machinery for tz-correct day boundaries.
3. **Emit PREMIUM.** When a qualifying pair is worked (`gap < value_num`), return `_result(rule, "PREMIUM", amount, "<rule> clopening pair …; pair=<identity>", None, value_num)` — **regardless of consent** (consent governs legality, which is already non-waivable; it does not remove the pay). When `gap >= value_num`, PASS with no premium.
4. **Pair-worked evidence.** Only price a pair that was actually worked (both shifts present in the proposal's `week_shifts`/prior spans), mirroring `incremental_claim_premiums`/`_prior_workday_premium`’s "anchor to a real scheduled shift" discipline. Refuse to infer the premium was paid without evidence (idempotent obligation identity, like spread).
5. **Verification:** promoting `NYC-FWW-CLOPEN` to `VERIFIED` in the workbook is a **separate step** gated by the evidence matrix (both source-support and engine-coverage). CS-021g delivers engine coverage; the workbook flip happens once the matrix owner confirms — don't flip it inside this story unless the matrix says so.

### Tests (`test/test_cs021g_clopen_premium.py`)
Engine-level (offline, `judge()` on `Snapshot`/`Proposal` fixtures):
- **Priced when worked:** a close→open pair with `gap < 11h` → a `PREMIUM` result with `premium_cost_usd == structured amount` and the stable pair identity in the reason.
- **Consent does not remove pay:** same pair with a consent waiver present → still `PREMIUM` (legality stays non-waivable; price unchanged). Consent absent → still `PREMIUM`. (Pins §20-1231 "regardless of consent".)
- **No premium at/above threshold:** `gap == 11h` exactly (boundary) → PASS, no premium; `gap = 11h01m` → PASS.
- **Same-day pairs excluded:** two shifts the same civil day are not a clopening.
- **Prior shift spanning midnight; DST:** compute the gap tz-aware across a fall-back/spring-forward boundary (reuse `CANONICAL_TZ`), assert the gap and premium are correct on those days.
- **Fail closed on unstructured amount:** amount missing/non-finite/negative → `ComplianceConfigError`/`ComplianceUnavailable`, never a silent $0 or invented $100.
- **Idempotent identity:** evaluating the same pair twice yields one stable obligation identity (no double-quote), matching the spread-premium idempotency test.
- **Scheduled vs actually-worked:** a pair that is scheduled but the prior shift wasn't worked (no evidence) is not priced.

### Risks
- **Amount source:** if the $100 stays prose, the handler must fail closed; adding a structured column touches the workbook + ETL — coordinate with the labor-rules schema (reproduce via migrate→ETL→seed).
- **Pair identity vs the per-candidate solver model:** the solver evaluates one candidate at a time; the clopen pair is inherently two shifts. The engine emits the *obligation* (used by publish/claim); the *solver-side* pricing is CS-091 and uses the pair identity from the shared contract, not a per-candidate verdict. Keep the engine's job = emit the priced obligation with identity.

### Done
`NYC-FWW-CLOPEN` emits a priced, idempotent `PREMIUM` with a stable clopening-pair identity, regardless of consent, failing closed on an unstructured amount; engine tests green. Workbook VERIFIED-flip deferred to the evidence-matrix gate.

---

## CS-021b — NYC-FWW-CHANGE-PREMIUM tiered schedule-change matrix (F19/F28 · engine)

### Current state
`_judge_rule` key `("premium_amount", "", "USD")` (≈line 1094): `raise ComplianceConfigError("premium tiers are prose; refusing to invent an amount")` — correct fail-closed. `advance_notice_days` (≈line 1101) already computes `notice = shift_day - proposal.posted_on` (so `Proposal.posted_on` exists) and returns PASS/FAIL. `Proposal` also carries `schedule_change` (seen in `incremental_claim_premiums`). The **$10–$75 tiers are an unstructured `value_text`**, and there is **no typed original-vs-changed schedule record** (publication timestamps, coverage/initiator evidence, covered fast-food employer category).

### The tier matrix (§20-1222, confirmed)
Source: NYC DCWP official "Fast Food Workers' Rights" notice (06/2023), which implements §20-1222 — the enforcing agency's own table. The matrix is **3 change-types × 3 notice-windows**, premium is **per change**:

| Advance notice | Added hours / added shift | Change with no impact on hours | Reduced hours |
|---|---|---|---|
| **< 14 days** | $10 | $10 | $20 |
| **< 7 days** | $15 | $15 | $45 |
| **< 24 hours** | $15 | $15 | $75 |

**Carve-outs — premium NOT required when:**
1. **Employer closure** for: threat to worker safety/property, public-utility failure, public-transit shutdown, fire/flood/natural disaster, or government-declared state of emergency.
2. **Employee-requested** change to a shift, *in writing* (→ `initiator = employee`).
3. **Shift trade** between employees.
4. The changed shift triggers **overtime** pay.

**Consent ≠ waiver (resolves the gating logic):** per the notice verbatim — *"You do not give up your right to premium pay when you agree to a schedule change."* So an **employer-initiated** change still owes the premium even when the employee consents; only an **employee-*requested*** change (carve-out #2) is exempt. The real gate is `initiator` (employer vs employee), **not** consent — exactly the `initiator` field below. Amounts live in DCWP's implementing rules under §20-1222, not the bare statute; the evidence-matrix owner should cite both at VERIFIED-flip time (dev does not need this).

### Design
1. **Structure the tier matrix.** Replace the prose `$10–$75` with the confirmed 3×3 table above — a dedicated rules representation the engine reads deterministically (a typed premium-tier column/sidecar keyed by `advance_notice_days` bucket ∈ {`<14d`, `<7d`, `<24h`} × change-impact ∈ {`added`, `no_impact`, `reduced`}). The structured source carries the nine amounts; the handler never hard-codes them. Fail closed if the matrix is absent/ambiguous (keep today's behaviour for unstructured input).
2. **Typed schedule-change contract.** Define `ScheduleChangeEvent` (original shift(s) + changed shift(s), `posted_on` publication timestamp(s), `initiator` = employer vs employee, `change_impact` = added / no_impact / reduced hours, plus the carve-out signals: `employee_requested_in_writing`, `shift_trade`, `employer_closure_reason`, `triggers_overtime`) on `Proposal` (or a sidecar), so the engine can classify the change, apply carve-outs, and select the tier. `posted_on` already exists; add the original-vs-changed, initiator, impact, and carve-out fields.
3. **Employer coverage gate.** The premium applies only to a **covered fast-food employer**. Gate on the employer-category flag (reuse `_flag_ok`/`employer_flags`; the `fww_covered` fixture flag already exists — a non-covered tenant → not applicable, not a premium).
4. **Carve-outs before pricing.** Short-circuit to *no premium* when any §20-1222 carve-out holds: employee-requested-in-writing, shift trade, employer-closure reason (safety/utility/transit/disaster/emergency), or the change triggers overtime. **Consent is NOT a carve-out** — an employer-initiated change the employee agreed to is still priced.
5. **Emit PREMIUM.** For a covered employer, an **employer-initiated** change with no carve-out, inside a notice window, map `(notice_bucket, change_impact)` → the tier amount and emit `PREMIUM` with a stable change identity `(tenant, employer, employee, shift identity, posted_on, change_type)`. Reduced-hours changes are the costliest column ($20/$45/$75). Changes ≥ 14 days' notice → no premium.
6. **Baseline dependency (explicit).** A "change" requires an original schedule to compare against — the posted-schedule baseline. In isolation the engine can be fed a `ScheduleChangeEvent`; end-to-end in the solver it needs **CS-078** (publish/versioning) + the **CS-018/CS-079** re-plan path. CS-021b delivers the engine pricing; wiring a real baseline is the F14/F74 dependency (and is why CS-091 prices change premiums at $0 until that exists).

### Tests (`test/test_cs021b_change_premium.py`)
Engine-level (offline):
- **Tier selection (all 9 cells):** parametrize over the full 3×3 matrix and assert each `(notice_bucket, change_impact)` → its exact amount: `<14d`→$10/$10/$20, `<7d`→$15/$15/$45, `<24h`→$15/$15/$75. Every cell exercised.
- **Covered employer only:** `fww_covered=FALSE` → not applicable (no premium); `TRUE` → premium per tier.
- **Initiator & consent:** employer-initiated change in-window → premium; employer-initiated **with employee consent** → still premium (consent ≠ waiver); employee-requested-in-writing → no premium.
- **Carve-outs (each → no premium):** shift trade; employer-closure reason (safety/utility/transit/disaster/emergency); change that triggers overtime; employee-requested-in-writing. One test per carve-out, each otherwise inside the costliest `<24h`/reduced cell to prove the carve-out, not the window, suppresses the premium.
- **Notice boundary:** change exactly at 14 days (→ no premium), just inside 14 days (→ `<14d` tier), exactly at 7 days / 24 hours boundaries → the lower-notice (costlier) bucket per the `<` windows.
- **Reduced vs no-impact:** same change classified `reduced` costs strictly more than `no_impact` in the same window ($20>$10, $45>$15, $75>$15).
- **Fail closed:** unstructured/absent tier matrix → `ComplianceConfigError` (today's behaviour preserved); missing `posted_on`/change record → fail closed, never invent.
- **Stable identity / idempotent:** re-evaluating the same change yields one obligation; multiple changes to the same shift resolve per the rule (not double-counted).
- **No baseline → not a change:** a `Proposal` with no original-vs-changed record is not priced (this is the greenfield $0 path CS-091 relies on).

### Risks
- **Scope:** this is the largest of the three (new typed contract + tier matrix + employer gate). Keep the *baseline wiring* out — deliver engine pricing against an injected `ScheduleChangeEvent`.
- **Legal accuracy:** tier values confirmed from the DCWP §20-1222 notice (table above) — no longer an open input. The workbook VERIFIED-flip is still gated by the evidence matrix (cite statute + DCWP rule), same as CS-021g.
- **Schema churn:** structured tiers + change contract touch `Proposal` and possibly the labor-rules workbook/ETL — reproduce via migrate→ETL→seed; register any new DB call sites in the CS-041 boundary registry if that gate is active.

### Done
`NYC-FWW-CHANGE-PREMIUM` prices a covered-employer, employer-initiated, in-window change via a structured tier matrix, with a stable idempotent identity, failing closed on unstructured input or a missing change record; engine tests green. Real baseline wiring flagged as the CS-078 / CS-018-079 (F14/F74) dependency.

---

## CS-091 — Price schedule/crew-scoped premiums in the objective (F11 · solver)

### Current state
`legality_from_compliance` restricts each candidate's snapshot to `PER_ASSIGNMENT_METRICS = {role_eligibility, work_window, hours_per_day, span_hours, rate}`; only those `PREMIUM` verdicts reach `SchedulingModel.premiums`, and `objective.py` (`premium_parts`) prices exactly those. Clopen (`rest_hours_between_shifts`) and change (`premium_amount`/`advance_notice_days`) are schedule/crew-scoped → invisible → the objective understates premium cost.

### Design (build against the shared contract — parallel-safe)
1. **Premium-pricing pass** (new): consume `PremiumQuote`s (shared contract) with scope `pair`/`crew`/`change` and build CP-SAT terms over the assignment variables named by `identity`, appended to `objective.py`'s `premium_parts` in the same cents × `premium_penalty_weight` units. **Rule-agnostic** — it prices any quote, so it is testable with injected quotes before CS-021g/CS-021b land.
2. **Clopen integration** (consumes CS-021g): for each `pair`-scoped quote `(emp, dayD, dayD+1)`, add `clopen[(emp, dayD)]` BoolVar `>= assign(closeD) + assign(openD+1) - 1`, forbid it (`== 0`) when the clopen is **not consent-permitted** (stays hard, today's default), else price it. Keep `RULE_MIN_REST_HOURS` hard for the non-consented case so the default (no consent input) is byte-identical to today.
3. **Change premium** (consumes CS-021b): `change`-scoped quotes are priced **only** when a `posted_schedule` baseline is present on `SolverInputs` (new optional field, default `None`). No baseline → no term → identical objective. The baseline input itself is the F14/F74 dependency (CS-078 / CS-018-079) — out of scope; wire the hook, leave it inert, document it.
4. **No double-count:** a premium priced here must not also be in the per-assignment `model.premiums`; assert disjoint by `rule_id`.

### Tests (`test/test_cs091_schedule_scoped_premiums.py`)
- **Mechanism unit (no engine dep):** inject a synthetic `pair`-scoped `PremiumQuote`; assert `objective.py` adds exactly one term = `penalty * amount_cents * (indicator var)` tied to the right assignment vars.
- **Clopen priced (headline AC):** two feasible schedules differing only by a consented clopening → the clopening objective is **strictly greater** by exactly the quote amount (compare coefficients deterministically, not just a solve).
- **Non-consented clopen stays hard:** no consent → pair infeasible (var forced 0), no premium term; objective identical to today.
- **Change premium $0 without baseline:** `posted_schedule=None` → no `change` term; existing objective tests unchanged (regression).
- **Change premium priced with baseline:** inject a baseline + a `change` quote → term added; strictly costlier than no-change.
- **No double-count:** a rule priced by the new pass is absent from `model.premiums` (disjoint by rule_id).
- **Edge/adversarial:** DST clopen gap (tz-aware); cross-store consecutive-day pair (scope matches the rule's `applies_to_store`/statute); non-integer/zero/missing `amount_cents` → `ObjectiveError`, never silent 0; a week of 7 consecutive clopen pairs — term count linear, model builds within the [[CS-092]] time budget.
- **DB-gated objective build** (mirror `test_cs016c_objective.py::DatabaseObjectiveTests`): a real one-day/one-week objective builds with the new terms, stays feasible, and premium attribution appears in `runner.py` output.

### Risks
- **Consumes engine output:** the clopen/change integration tests that use *real* engine verdicts are gated on CS-021g/CS-021b; the **mechanism** tests (injected quotes) are not — keep them separate so CS-091 can land its mechanism independently and the integration tests light up as the engine stories merge.
- **Relaxing hard min-rest** into a priced option is a behaviour change — gate strictly on a present consent input.
- **Solver performance:** pairwise indicator vars are linear in employees×days; assert against the [[CS-092]] budget.

### Done
A schedule incurring a (consented clopen) premium costs strictly more than an equivalent one that does not; the pricing pass is rule-agnostic and reusable for the change premium; non-consented clopening stays hard-forbidden; change premium is $0 without a baseline with the hook + F14/F74 dependency documented; objective/solver suites green within budget.

---

## Parallel execution plan

| Phase | Work | Who/branch | Blocks |
|---|---|---|---|
| **0 (shared, first)** | Freeze the `PremiumQuote` contract; add types + the empty solver pricing pass + a stub producer; merge as one small PR | one dev | nothing; unblocks all three |
| **1 (parallel)** | CS-021g clopen premium (engine) | `compliance/cs021g-clopen-premium` | Phase 0 |
| **1 (parallel)** | CS-021b change premium (engine) | `compliance/cs021b-change-premium` | Phase 0 |
| **1 (parallel)** | CS-091 mechanism + clopen pricing against injected quotes | `solver/cs091-premium-objective` | Phase 0 |
| **2 (integration)** | Flip CS-091's integration tests from injected quotes to real engine verdicts | after CS-021g merges (clopen), after CS-021b merges (change) | Phase 1 |
| **deferred** | Real posted-schedule baseline for change premium | **CS-078** (F74) + **CS-018/CS-079** (F14) | separate stories |

**Merge order:** Phase 0 → CS-021g and CS-091-mechanism (either order) → CS-091 clopen integration → CS-021b → (later) baseline wiring. Each PR is independently green; CS-091's change-premium path stays inert ($0, no baseline) until the F14/F74 work lands.

### Cross-cutting (all three)
- Run the full local CI gate before pushing (memory: `local-ci-gate-verification`): offline checks **plus** a migrated+seeded DB suite. The engine premium tests are offline; CS-091's objective build and any workbook/ETL change are DB-gated under migrate→ETL→seed.
- Workbook/`Proposal`/schema changes (CS-021g amount column, CS-021b tier matrix + change contract) must reproduce via migrate→ETL→seed and seed through the demo ETL (memory: `solver-changes-need-ci-seed-reproduction`); register new `op.execute`/`cur.execute` sites in the CS-041 observability boundary registry if that gate is active on the branch (memory: `cs041-db-callsite-registry`).
- Neither engine story flips its workbook `verification_status` to `VERIFIED`; that is gated by `docs/compliance/CS-021-evidence-matrix.md` (both source-support and engine-coverage), tracked under the CS-021 umbrella and `PromotionDiscipline` tests.
