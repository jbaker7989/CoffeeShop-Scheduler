# CS-021h — Trusted runtime protected-leave producer for `NYC-ESSTA-NO-REPLACE`

**Story:** CS-021h (F14 / F19), P1, size M · **Status:** Open, **blocked on an approved production leave source**
**Owner areas:** Staff-comms / call-out workflow (the producer) + Labor Compliance (the engine contract, already done)
**Gate:** promotion of `NYC-ESSTA-NO-REPLACE` from `VERIFY` → `VERIFIED` (CS-021) is gated on this story.
**Author/review model (when executed):** Codex dev + tests → independent Claude completeness review → Claude test run → commit/push.

## 1. Context and problem

`NYC-ESSTA-NO-REPLACE` (NYC Earned Safe and Sick Time Act — an employer may not require an employee who
uses protected sick/safe time to find their own replacement) is encoded in the compliance engine and
**fails closed**, but it **never fires at runtime** because nothing trustworthy tells the engine that a
given call-out is protected leave.

What already exists on `main` (done — do **not** rebuild):
- `compliance/engine.py` `Proposal.protected_leave: bool | None` — a **typed, cause-free** signal
  (True = protected, False = not, None = unknown), **appended last** in the dataclass so positional
  callers cannot shift a value into it; strict bool validation (a non-bool raises
  `ComplianceConfigError`), and the ESSTA handler **raises (fails closed)** when cover is required under
  unknown/contradictory applicability instead of silently skipping.
- `requires_employee_to_find_cover: bool` on `Proposal` (the "was the employee told to find cover?" fact).
- The rule stays `VERIFY` with the documented blocker: *no trusted runtime producer supplies
  `protected_leave`* (`grep -rn "protected_leave" --include=*.py` shows it set **only in tests**;
  `data/apply_cs021_verification.py` records the same blocker).

The gap this story closes: a **production code path** that sets `Proposal.protected_leave` from
**canonical leave records**, under the repository trust boundary (AGENTS.md:56 — *"request input cannot
select authority"*; AGENTS.md:22-23 — *"canonical contracts and fail-closed behavior at trust
boundaries"*), with an integration regression proving the end-to-end ESSTA FAIL.

## 2. Ratified scope decisions (from planning clarification)

1. **Leave source = a new canonical call-out / leave-event table** (typed protected sick/safe category),
   the natural F14 call-out home. **CS-021h does NOT build this table** — it is a *separate* story's
   deliverable and is the "approved production leave source" this story is blocked on (see §3).
2. **CS-021h is producer-only** — it builds the trusted producer that *consumes* the approved source,
   plus the integration regression. The table/intake/approval is out of scope here.
3. **Derive `protected_leave` only.** `requires_employee_to_find_cover` is a *separate* trusted signal
   owned by the cover-search / scheduling workflow, **not** derived from the leave source in this story.
4. **Protected = ESSTA sick time + safe time only.** Vacation/personal PTO is **not** protected. The
   producer maps a **typed leave category → a cause-free bool internally**; the cause/category must
   never appear in engine outputs, logs, prompts, metrics, or fixtures.

## 3. Dependency gate — the approved production leave source (BLOCKER)

CS-021h consumes a canonical call-out/leave-event table that **does not exist yet** (schema has no
`call_out`/`leave_event`/`protected` leave table; `time_off_requests` from CS-074 is *planned PTO
date-ranges with a free-text reason*, **not** a typed same-day sick/safe call-out source and is **not**
a valid source for this rule). Therefore CS-021h is **blocked until** that source is delivered and
**approved**, exactly as CS-021d gates on "approval of the trusted operational source."

**Required source contract (what the F14/CS-018 call-out story must deliver and get approved):**
a tenant-scoped, RLS-protected, soft-delete-aware canonical table of leave/call-out events with, at minimum:
- `tenant_id`, `employee_id` (canonical identities, never request-supplied);
- the shift/day the leave applies to (date or the specific `shift_id`/interval);
- a **typed leave category** with an enumerated domain that distinguishes ESSTA **sick** and **safe**
  time from non-protected categories (vacation/personal) — a `CHECK`-constrained enum, not free text;
- an **approval/validity status** (e.g. `recorded`/`approved`) so only authoritative rows are trusted;
- `created_at` / effective timestamps; soft-delete columns consistent with the Tier-A pattern.

The producer must treat only rows that are (a) for this tenant+employee+shift, (b) in an authoritative
status, and (c) of a protected (sick/safe) category as `protected_leave = True`.

**Until the source is approved,** CS-021h may be developed against this contract using a disposable
fixture table that matches it (see §6 tests), but **canonical activation and the `NYC-ESSTA-NO-REPLACE`
promotion stay behind the approval gate.** Do not point the producer at `time_off_requests` or any
request-carried field to "unblock" it.

## 4. The producer — design

New module, e.g. `agents/staff_comms/protected_leave.py` (producer lives in the call-out/staff-comms
owner area), with a pure mapping core + a thin RLS-scoped reader:

- **`derive_protected_leave(conn, *, tenant_id, employee_id, shift_id|shift_day) -> bool | None`**
  - Opens/uses an `app_ro`, tenant-scoped transaction via `data_access.session` (RLS enforces tenant;
    never a Python tenant filter; never owner credentials).
  - Reads canonical leave rows for `(tenant_id, employee_id)` covering the shift, excluding
    soft-deleted rows and non-authoritative statuses.
  - Maps the typed category → protected bool with a **pure, unit-testable** function
    `is_protected_category(category) -> bool` (sick/safe → True; vacation/personal → False).
  - Returns `True` if an authoritative protected row applies; `False` if an authoritative non-protected
    row applies and no protected one does; **`None` (unknown) → engine fails closed** if a conflicting/
    unreadable/ambiguous state is seen (do not guess). Contradictory canonical rows (a protected and a
    non-protected authoritative row for the same shift) → fail closed (`None`/raise per the engine contract).
- **Integration seam:** the call-out/cover workflow builds the `Proposal` and sets
  `proposal.protected_leave = derive_protected_leave(...)` — the value is **computed from canonical
  records**, never copied from request/body/query input. `requires_employee_to_find_cover` continues to
  come from the cover-search workflow's own trusted signal (out of scope here).
- **Cause-free guarantee:** the function returns only a bool/None. The category string and any reason
  text must not be returned, logged, attached to spans, placed in prompts, or persisted into engine
  inputs. Add a focused test asserting the cause never appears in the produced `Proposal` or in emitted
  telemetry/log lines for the ESSTA path.

## 5. Acceptance criteria (author as F19/F14 `acN`; tag tests to the real ids)

- **ac1 — canonical source only:** `protected_leave` is derived solely from canonical leave rows read
  under tenant RLS; there is no code path where a request/body/query value can set or influence it.
- **ac2 — spoof-proof:** a request carrying `protected_leave`/`leave_category`/`reason` cannot change the
  derived value (regression: hostile request + no canonical row ⇒ not protected; hostile request + a
  canonical non-protected row ⇒ not protected).
- **ac3 — protected scope:** an authoritative **sick** or **safe** row ⇒ `True`; **vacation/personal** ⇒
  `False`; mixed ⇒ the protected row wins only if authoritative, else fail closed.
- **ac4 — end-to-end ESSTA FAIL:** with a canonical protected row and `requires_employee_to_find_cover`
  true, `evaluate()` returns a binding **FAIL** on `NYC-ESSTA-NO-REPLACE`; with no protected leave an
  otherwise-identical ordinary change **PASSes**.
- **ac5 — fail closed:** unknown status, unreadable row, contradictory authoritative rows, or a missing
  category ⇒ `None`/raise so the engine fails closed (never a silent PASS).
- **ac6 — cause-free:** the leave cause/category never appears in the `Proposal`, engine results,
  `rule_eval_log` notes, logs, prompts, metrics, or test fixtures beyond the producer's internal mapping.
- **ac7 — RLS/scope:** cross-tenant and soft-deleted leave rows are never trusted; the read uses `app_ro`
  and the tenant GUC; absent rows due to RLS are treated as "no protected leave," not an error, but an
  unreadable/again-ambiguous state fails closed.
- **ac8 — promotion gate:** `NYC-ESSTA-NO-REPLACE` is promoted to `VERIFIED` **only** once the approved
  canonical source is live and ac1–ac7 pass end to end against it; until then the rule stays `VERIFY`.

## 6. Test matrix (stdlib `unittest`, no pytest)

- **Pure mapping (offline):** `is_protected_category` for sick/safe/vacation/personal/unknown; unknown ⇒
  not-protected-but-flagged (drives `None`/fail-closed upstream, never silent True).
- **Producer with a fixture source (DB-gated, rollback-only):** build a disposable table matching the §3
  contract (or seed the real table once approved); rows for the target employee/shift in each
  category/status; assert the derived bool and the `None`/fail-closed cases.
- **Spoof regression:** a `Proposal` built via the call-out path cannot take `protected_leave` from
  request input; only the canonical read sets it.
- **End-to-end:** call-out/leave producer → `Proposal` → `evaluate()` ⇒ ESSTA FAIL on protected leave,
  PASS on an ordinary change (ac4).
- **Cause-free:** assert no category/reason leaks into the `Proposal`, results, `rule_eval_log`, or logs.
- **RLS/soft-delete:** cross-tenant row ignored; soft-deleted row ignored; tenant-GUC-unset read is not a
  vacuous pass.

## 7. Edge cases & risks

- Same-day call-out vs. a multi-day safe-time leave spanning the shift (interval vs. date matching).
- Two authoritative rows disagreeing (protected + non-protected) ⇒ fail closed, not "first wins."
- A protected row that is soft-deleted/cancelled after approval ⇒ not trusted.
- Positional `Proposal` construction accidentally shifting a value into `protected_leave` (the engine
  already appends it last; the producer must use keyword construction).
- Category enum drift between the source table and `is_protected_category` ⇒ unknown category must fail
  closed, never default to protected or to not-protected silently.
- Leakage of the cause via an error message, span attribute, or log on the ESSTA path.
- Using `time_off_requests` or any request field as a shortcut (explicitly forbidden).

## 8. Implementation sequence (when unblocked)

1. Confirm the approved canonical call-out/leave-event source exists with the §3 contract (status +
   typed category + RLS/soft-delete). If not approved, **stop** — CS-021h stays blocked.
2. Add the F19/F14 acceptance criteria (§5) to `FEATURES.md`; write failing-first tests (§6) including
   the disposable-fixture producer tests and the end-to-end ESSTA FAIL.
3. Implement `is_protected_category` (pure) + `derive_protected_leave` (RLS-scoped reader) in the
   staff-comms/call-out owner area; wire the call-out/cover workflow to set `proposal.protected_leave`
   from it (keyword-constructed), leaving `requires_employee_to_find_cover` to the cover workflow.
4. Run focused tests + the compliance regression suite + the cause-free/RLS checks; prove the spoof and
   fail-closed cases.
5. Once green against the **approved** source, promote `NYC-ESSTA-NO-REPLACE` to `VERIFIED` (update the
   workbook/verification script, `verified_on`, source citation) **in the same change**, and update
   `Backlog.md`/`FEATURES.md`/the CS-021 evidence matrix. If the source is not yet approved, land the
   producer + tests against the fixture and keep the rule `VERIFY` with the gate documented.

## 9. Scope guard — explicitly OUT

- Building the canonical call-out/leave-event table, its intake, or its approval (separate F14/CS-018 story).
- Deriving `requires_employee_to_find_cover` (cover-search workflow's own trusted signal).
- Any schema change to `time_off_requests`; any use of request-carried leave facts.
- Re-touching the engine `protected_leave` contract or the ESSTA fail-closed logic (already done).
- Pricing/premium work, other CS-021a–g rules, or activating the CS-022 gate.

## 10. Definition of done

- [ ] Approved canonical leave source confirmed to meet the §3 contract (or story remains blocked).
- [ ] `derive_protected_leave` reads only canonical rows under RLS; no request-settable path (ac1/ac2).
- [ ] Sick/safe ⇒ protected; vacation/personal ⇒ not; ambiguous ⇒ fail closed (ac3/ac5).
- [ ] End-to-end ESSTA FAIL on protected leave; ordinary change PASSes (ac4).
- [ ] Cause never leaks to outputs/logs/prompts/fixtures (ac6).
- [ ] Integration regression + focused/regression suites green; independent Claude review clean.
- [ ] `NYC-ESSTA-NO-REPLACE` promoted to `VERIFIED` **iff** the approved source is live; otherwise the
      producer lands against the fixture and the promotion gate stays documented.
