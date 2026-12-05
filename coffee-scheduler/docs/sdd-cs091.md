# SDD — CS-091: schedule/crew-scoped premium pricing in the CP-SAT objective (F11)

**Status:** In progress. **Feature:** F11 (CP-SAT schedule solver). **Related:** [[CS-021g]] (clopening producer), [[CS-021b]] (change producer), [[CS-092]] (build-scaling budget), [[CS-078]]/[[CS-018]]/[[CS-079]] (posted-schedule baseline, F14/F74).

## Problem
`legality_from_compliance` evaluates one candidate (`employee × slot`) at a time and only `PER_ASSIGNMENT_METRICS` premiums reach `SchedulingModel.premiums` and `objective.py`'s `premium_parts`. Clopening (`rest_hours_between_shifts`) and schedule-change (`premium_amount`/`advance_notice_days`) premiums are **schedule/crew-scoped** — a function of two shifts or of a baseline, not one candidate — so they are invisible to the objective and the solver understates premium cost.

## Design
A shared, dependency-free contract (`contracts/premium.py`) carries a priced obligation from the compliance engine to the solver:

```
PremiumQuote(rule_id, amount_cents: int, scope, identity: tuple, consent_required: bool)
scope ∈ {per_assignment, pair, workday, crew, change}
```

The producer (`compliance/premium_quotes.py::schedule_scoped_premium_quotes`) collects these once per solve; `objective.py::schedule_scoped_premium_parts` turns any quote into a CP-SAT term over the assignment variables its `identity` names, independent of which rule produced it. The pass **fails closed** rather than silently dropping a priced obligation.

For the solver, the producer resolves each `pair`, `crew`, or `change` obligation to an ordered
tuple of `(employee_id, slot_index)` keys in the current slot grid. The first assignment anchors
the quote's store weight and the runner's once-per-obligation attribution. A clopening pair lists
the closing shift first, including for cross-store pairs. The producer determines rule applicability.

`SolverInputs.premium_consents` records explicit `(rule_id, pair_identity)` approvals for that grid.
With a matching consent-required quote, the solver can waive the elapsed minimum rest for that
exact close/open pair. The shift intervals and rest constraints for other pairs remain hard.
`SolverInputs.posted_schedule` defaults to `None` and gates change pricing until F14/F74 supplies
the published baseline. Scoped quotes reaching the objective must have positive integer cents.

## Acceptance criteria

- **F11.ac70** — **Typed contract:** `PremiumQuote` validates fail-closed — rejects an empty `rule_id`, a `scope` outside `PREMIUM_SCOPES`, a non-int or `bool` `amount_cents`, a negative amount, and a non-tuple or empty `identity`. `amount_cents` is integer cents (solver-ready; no float/Decimal in the objective).

- **F11.ac71** — **Inert by default:** With no quotes (`SchedulingModel.premium_quotes == ()`, the default), `schedule_scoped_premium_parts` returns no terms and the objective is byte-identical to the pre-CS-091 objective; existing objective/solver regressions are unchanged.

- **F11.ac72** — **Rule-agnostic pricing:** An injected `pair`-scoped `PremiumQuote` adds exactly one objective term equal to `premium_penalty_weight * amount_cents` gated on an indicator that is true iff every assignment variable named by `identity` is selected; the term is tied to the correct variables and is independent of the producing rule (testable with stubbed quotes before the engine stories land).

- **F11.ac73** — **Clopening priced, non-consented stays hard:** Pricing a consented clopening `pair` quote makes an otherwise-identical schedule strictly costlier by exactly the quote amount; a non-consented clopening stays hard-forbidden (indicator forced to 0, no premium term) so the default with no consent input is byte-identical to today. Term count is linear in employees × days and the model builds within the [[CS-092]] budget.

- **F11.ac74** — **Change premium gated on a baseline; no double-count:** A `change`-scoped quote is priced only when a posted-schedule baseline is present on `SolverInputs` (new optional field, default `None`); with no baseline no term is added and the objective is unchanged (the F14/F74 dependency is wired but inert). A premium priced by this pass is never also present in per-assignment `model.premiums` (disjoint by `rule_id`); a non-integer/negative/missing `amount_cents` reaching the objective raises `ObjectiveError`, never a silent 0.

## Out of scope
The real posted-schedule baseline input (CS-078 publish/versioning + CS-018/CS-079 re-plan) — this story wires the hook and leaves it inert. Workbook `verification_status` promotion stays gated by the CS-021 evidence matrix.
