# CS-021 / F19 — compliance verification evidence matrix

**Retrieval date for all primary sources below: 2026-11-28.** Baseline: GitHub `main` at `fe006e8`
(includes CS-022). Scope: the nine `VERIFY` rows and one `ASSUMPTION` row in the canonical
`Labor_Rules` workbook (`data/coffee_shop_labor_rules.xlsx`).

**Current canonical workbook:** 23 VERIFIED, seven VERIFY and one ASSUMPTION.
NY-MEAL-EVENING and the exact NYC-FPC-COVERAGE rule are the two promoted rows.
Mark Brown approved the NYC-FPC-COVERAGE demo encoding on 2025-12-10 for demo
coverage beginning 2026-01-01. Production actual-supervision intake still needs
an approved operational source. The 2026 demo start does not date the statute.

Two separate questions are tracked for every row, because they are separate evidence:

1. **Source support** — does the cited primary source say what the rule's *encoded meaning* claims?
2. **Engine coverage** — does the F10 engine (`compliance/engine.py`) actually *evaluate* that encoded
   meaning, completely and correctly, without inventing an interpretation of an ambiguous edge?

A row is promoted to `VERIFIED` **only when both are yes.** A confirmed source over a rule the engine
cannot fully/correctly evaluate is **not** a verification; the row stays `VERIFY` with the exact blocker
recorded here and in the workbook `notes` cell. `test/test_cs021_compliance_verification.py::PromotionDiscipline`
enforces the counts and statuses.

## Outcome summary

| Rule | Decision | Why |
| --- | --- | --- |
| `NY-MEAL-EVENING` | **VERIFIED** | Source (s162(3)) complete; engine fixed to require one contiguous, clipped, exact-second ≥20-min break. |
| `NY-SPREAD-10H` | VERIFY (blocked) | Source confirmed; premium unsubstantiated (candidate now scopes workdays and rates. Production authority and reconciliation remain open). |
| `NY-MEAL-EARLY-LATE-START` | VERIFY (blocked) | Source confirmed; "at a time midway" placement latitude is an unsettled edge not to be invented. |
| `NY-CALLIN-HOSP` | VERIFY (blocked) | Engine models only the single-shift 3h floor at the regular rate. |
| `FED-MINOR-1415-OCCUPATION` | VERIFY (blocked) | Role→duty mapping is a contested, conservative assumption. |
| `NYC-FWW-CHANGE-PREMIUM` | VERIFY | The engine prices injected changes from the structured matrix. The production posted-schedule baseline is deferred to F14/F74. |
| `NYC-FWW-CLOPEN` | VERIFY (blocked, [[CS-021g]]) | Round 3: consent cannot WAIVE the rule (data + engine-invariant); $100 premium still unpriced. |
| `NYC-ESSTA-NO-REPLACE` | VERIFY (blocked, [[CS-021h]]) | Round 3: engine generalized to protected safe/sick/prenatal leave + fails closed; restricted classification reader staged. Production leave authority remains open. |
| `NYC-FPC-COVERAGE` | **VERIFIED for the canonical demo** | The exact supervision rule supports the approved demo window. Production actual-supervision authority remains open. |
| `NY-TIPCREDIT-EXCLUDED` | ASSUMPTION (kept) | Documented product decision, not a legal ban. |

---

## Verified row

### NY-MEAL-EVENING — additional 20-minute evening meal
- **Source:** NY Labor Law § 162(3). URL: https://www.nysenate.gov/legislation/laws/LAB/162 (official NY
  Senate codified text; read 2026-11-28 — a bare `curl` gets a 403 anti-bot response, the page is live in
  a browser/fetch).
- **Applicable version / interval:** current codified § 162; rule `effective_from = 2026-01-01`, unbounded.
- **Affected workers / establishment:** non-factory (mercantile/other) employees; a coffee shop qualifies.
- **Verbatim (§162(3)):** a person "employed for a period or shift starting before eleven o'clock in the
  morning and continuing later than seven o'clock in the evening" gets "an additional meal period of at
  least **twenty minutes between five and seven o'clock in the evening**."
- **Source supports:** trigger = start before 11:00 **and** end after 19:00 ✔; **one** meal period of ≥20
  min ✔; window 17:00–19:00 ✔. "A meal period" is singular/contiguous by plain meaning — there is **no**
  placement ambiguity (unlike §162(4)'s "midway").
- **Engine coverage:** `_meal` "before 11:00 to after 19:00" branch → `_longest_break_in_window`. The
  **Codex audit** found the prior `_break_minutes_inside` *summed* break durations, so two 10-min breaks,
  overlapping/duplicate rows, or a wrong-local-date break could forge a PASS. **Fixed:** the handler now
  returns the **longest single** break clipped to the intersection of (the window anchored to the shift's
  local start date) and (the proposal's own shift span), in **exact elapsed seconds** (no minute
  rounding). Two scraps no longer sum; duplicates do not inflate; a 19m59s break fails. The shipped
  `NY-MEAL-NOON` (30 min) shares this handler and is covered by a regression test.
- **Workbook delta:** `verification_status VERIFY→VERIFIED`, `verified_on→2026-11-28`,
  `source_url https://dol.ny.gov/ → §162`.
- **Tests:** `::EveningMeal` (AC1) — contiguous pass, non-contiguous/duplicate/cross-date/clipped fails,
  exact-second boundary; `::NoonMealRegression` — contiguous 30-min pass, split 15+15 fail.

---

## Blocked rows (stay VERIFY — exact blockers)

### NY-SPREAD-10H — spread of hours  *(demoted by the audit)*
- **Source:** 12 NYCRR § 146-1.6 (NY DOL Hospitality Wage Order, Part 146). URL:
  https://forms.labor.ny.gov/WP/CR146.pdf (official DOL text, HTTP 200). **Source is confirmed:** spread
  (first clock-in to last clock-out, including gaps) strictly > 10h ⇒ **one extra hour at the basic
  minimum wage**, applicable to **all** restaurant/all-year-hotel employees **regardless of pay rate**.
- **Staged engine:** The scoped path groups actual employment spans by employer and workday,
  selects the applicable basic rate, and returns a stable premium identity. Claim and publication
  flows carry the same workday evidence. The default canonical rule remains VERIFY.
- **Release evidence:** Labor Compliance and Payroll must approve the workday authority, scoped
  rate source, actual-punch reconciliation and duplicate-payment protection.


### NY-MEAL-EARLY-LATE-START — 45-minute midway meal  *(demoted by the audit)*
- **Source:** NY Labor Law § 162(4). **Confirmed:** a non-factory shift of **more than six hours** starting
  between **13:00 and 06:00** needs **45 minutes** ("sixty minutes … factory, and forty-five minutes …
  mercantile or other establishment") "at a time **midway** between the beginning and end." 45 (mercantile)
  vs 60 (factory) is resolved for a coffee shop.
- **Engine coverage gap (why it stays VERIFY):** the engine requires a single break to cover the **exact**
  temporal midpoint. § 162(4)'s "**at a time midway**" carries placement latitude (how far off-center is
  still "midway"?) that the statute/DOL does not quantify; resolving it to exact-midpoint containment would
  be **inventing** the interpretation. `_midway_break` has been **hardened** (exact elapsed seconds, clipped
  to the shift span, out-of-shift breaks not credited) so the engine is correct *once* the placement rule is
  settled, but the row stays `VERIFY` until then. **Blocker.** (Hardening pinned by `::MidwayMealHardening`, AC2.)

### NY-CALLIN-HOSP — call-in / reporting pay
- **Source:** 12 NYCRR § 146-1.5. Floors of **3h/one shift, 6h/two shifts, 8h/three shifts** (whichever is
  *less* than the regularly scheduled hours), with the unworked **balance paid at the basic minimum rate**.
- **Engine coverage gap:** the `hours_paid_min >= 3` handler models only the **single-shift 3h floor** priced
  at the employee's **regular rate**. Multi-shift floors and the split attendance/balance rate are unmodeled.
  **Blocker.**

### FED-MINOR-1415-OCCUPATION — 14–15 permitted-occupation restriction
- **Source:** 29 CFR § 570.34 (permitted) / § 570.33 (prohibited), via law.cornell.edu/cfr/text/29/.
  § 570.34(d)–(f) **permit** cashiering, price marking, "bagging and carrying out customers' orders" →
  **Register permitted.** § 570.33(e) **prohibits** power-driven "food grinders"; **but** § 570.34(i)
  **permits** kitchen machines "such as but not limited to … milk shake blenders, **coffee grinders,
  automatic coffee machines**." The two are in tension for espresso/coffee equipment.
- **Engine coverage / scope gap:** the engine faithfully evaluates an allow-list and Register is sound, but
  **Barista = barred** rests on a contested reading, and a role title is not proof an employee performs only
  permitted duties. The `Register`-only list is a **conservative local duty restriction**, not a verified
  encoding of the full federal set. **Blocker** per the plan's explicit caution. (Allow-list behavior tested
  under F10.ac15.)
- **Equipment catalog ([[CS-021j]], candidate):** device classes now come only from the approved,
  effective-dated `minor_equipment_classifications` catalog (migration 0057) with CFR paragraph, source
  URL and approval reference; unknown, unapproved, expired, future-only, conflicting or malformed entries
  deny (F19.ac28–ac36). The catalog ships **empty**: no device has an approval record yet, so the
  espresso-machine question above is still open and the row stays **VERIFY**.
- **Duty producer ([[CS-021i]], candidate):** a trusted producer derives each assignment station's
  duty/equipment evidence from the canonical, effective-dated station duty roster (migration 0058) and
  resolves equipment through the CS-021j catalog on the shift date; requests cannot supply duties,
  tenant, employee, source or classification (F19.ac37–ac50). A known roster source that cannot be
  evaluated, or that is incomplete or empty, fails closed rather than falling back to the role title, and each judged assignment records
  its source version and exact catalog record. No roster is recorded on any install, so the
  `Register`-only fallback still applies everywhere and the row stays **VERIFY**.

### NYC-FWW-CHANGE-PREMIUM — schedule-change premium
- **Source:** NYC Admin Code § 20-1222; DCWP fast-food guidance.
- **Engine coverage (CS-021b):** The `premium_amount` rule reads a JSON matrix in `value_text` with
  the three notice buckets and three impacts in whole USD. It prices an injected `ScheduleChangeEvent`
  for a covered employer and emits a stable per-change identity. The prose format still raises
  `ComplianceConfigError` on a change requiring pricing. (AC3 and AC17 tests.)
- **Remaining dependency:** CS-078 and CS-018/CS-079 supply the production posted-schedule baseline.
  The row stays VERIFY pending the evidence-matrix review.

### NYC-FWW-CLOPEN — clopening rest / premium  *(consent-waiver guard round 3; [[CS-021g]])*
- **Source:** NYC Admin Code § 20-1231. "The fast food employer **shall pay the employee $100 for each
  instance** that the employee works such shifts" — owed **per instance regardless of consent**; written
  consent removes the prohibition on *requiring* the shift, not the payment.
- **Round-3 bounded fix (two layers):** (1) the canonical row is now `waivable_by_consent = FALSE`; (2) the
  engine treats only `NYC-FWW-CLOPEN` as **non-waivable-by-generic-consent regardless of the field**
  (`NON_WAIVABLE_BY_CONSENT`), so protection is invariant to a stale `waivable=TRUE` on an un-upgraded row.
  A generic consent waiver can no longer flip a sub-11-hour clopening `FAIL` to a "waived" `PASS`, so the
  **obligation stays visible**. **Wording correction:** this is **not** a claim that consent cannot remove a
  priced premium — the engine does **not yet price** the `$100`.
- **Remaining gap (stays VERIFY):** the `$100` premium is **not priced** (the rule only models
  `rest_hours_between_shifts >= 11` PASS/FAIL), and there is no stable clopening-pair identity or
  pair-worked evidence. **[[CS-021g]]** owns the premium model. (AC8 tests, incl. the stale-waivable case.)
- **Existing-install transition:** `seed_rule_templates.py --cs021-template-upgrade` flips a stale
  `NYC-FWW-CLOPEN` template's `waivable_by_consent` TRUE→FALSE, guarded by the known prior value + full
  structural match (metadata/overrides/history untouched); disposable-DB tests cover it.

### NYC-ESSTA-NO-REPLACE — no-replacement prohibition  *(engine improved round 3; stays VERIFY; [[CS-021h]])*
- **Source:** NYC DCWP Paid Safe and Sick Leave (https://www.nyc.gov/site/dca/about/paid-sick-leave-FAQs.page,
  read 2026-11-29): the law "prohibits your employer from requiring you to search for or find a replacement
  employee … to use **safe and sick leave or paid prenatal leave**"; voluntary swaps need mutual agreement;
  employers may not require the leave **cause** on documentation.
- **Engine coverage (done):** the `process` handler generalizes from `call_out_reason == "sick"` to
  `_essta_context(proposal)` driven by a typed, **cause-free** `Proposal.protected_leave` (appended LAST so
  positional callers cannot shift; strict `bool`/`None` validation). When cover is required: protected →
  `FAIL` (binds); explicit ordinary → `PASS`; **unknown → raises `ComplianceUnavailable`**; **contradictory
  (`protected_leave=False` + sick reason) → raises `ComplianceConfigError`** — it never silently skips. Cover
  not required / normal schedule → not interrupted. Result text is category-neutral.
- **Staged runtime ([[CS-021h]]):** The restricted reader derives cause-free classification from
  tenant-bound facts. Mandatory self-cover requires complete rule approval metadata and a single
  version covering the shift. Normal call-out intake makes management responsible for coverage.
  The rule stays VERIFY until the production leave authority is approved and reconciled.
- **Tests:** `::EsstaProtectedLeave` (AC7) — sick/safe FAIL+binds, ordinary PASS, unknown & contradictory
  fail closed (raise), non-bool rejected, normal schedule not interrupted, result omits the cause.

### NYC-FPC-COVERAGE — Food Protection Certificate coverage
- **Source:** NYC Health Code Article 81 (§ 81.15): a **supervisor holding** a Food Protection Certificate
  must be **on the premises and supervising during all hours of operation**.
- **Verified demo:** Mark Brown approved the continuous-supervisor rule on 2025-12-10. The
  canonical coverage interval begins 2026-01-01 inclusive. CS-022 verifies the exact rule shape and
  effective dates on fresh and upgraded databases.
- **Production gate ([[CS-021d]]):** Operations must approve the store opening, closing,
  supervising-duty, credential, break and absence source. Require supported dates for each tenant
  before treating actual supervision as verified.


---

## Assumption row (kept)

### NY-TIPCREDIT-EXCLUDED — tip credit not modeled
- **Status:** product design decision, not a statute. Part 146 **permits** a tip credit subject to notice +
  tip tracking; the product models **full basic wages with no tip-credit offset** → labor-cost estimates are
  **conservative (higher)**, **not** a statewide ban. Keep `ASSUMPTION` (`enforcement = PAY_ONLY`, never binds).

---

## Deployment / data notes
- **Workbook update path:** `data/apply_cs021_verification.py` — deterministic, cell-scoped, **idempotent**
  (re-run = byte-for-byte no-op) and **declarative** (forces the eight blocked rows back to `VERIFY` and
  clears `verified_on`, so a prior over-promotion is corrected, not just a fresh workbook annotated). It is
  the only thing that edited the workbook; no bytes were blindly normalized.
- **Fresh vs. seeded DBs.** The canonical demo DB is (re)seeded from this workbook by
  `scripts/etl_excel_to_postgres.py` (`maven-demo`). The ETL **upserts** (`ON CONFLICT … DO UPDATE`), so a
  **re-run updates** the existing maven-demo `labor_rules` metadata (status/`verified_on`/`source_url`/`notes`).
  A **fresh** bootstrap (migrate → ETL → seed → CS-021 template upgrade) picks up the new state automatically.
- **Template upgrade path (bounded — audit round 2).** `scripts/seed_rule_templates.py` seeds
  `labor_rule_templates` with `ON CONFLICT DO NOTHING`, so an **existing install's template rows are NOT
  refreshed** by a re-seed — new-tenant onboarding (migration 0016's provisioning) would keep handing out the
  stale pre-CS-021 metadata. A broad "refresh all canonical metadata" option was **removed**: a loose version
  (comparing only a few structural columns, no prior-metadata guard) could promote an unrelated row or a
  scope/waiver-forked row, and making it fully safe meant encoding exact prior metadata and a full NULL-safe
  comparison for every changed row. Instead, **`seed_rule_templates.py --cs021-template-upgrade`**
  (`upgrade_cs021_templates`) is a **bounded, exactly-scoped** admin step: it promotes **only** the one CS-021
  change that affects provisioning legality — `NY-MEAL-EVENING` (`2026-01-01`) `VERIFY → VERIFIED` — and only
  when the template row is still byte-for-byte the pre-CS-021 canonical row: **every** structural / eligibility
  / scope / effective column (incl. `effective_to`, `requires_employer_flag`, `rule_jurisdiction`, age fields,
  waiver flags) matches the current maven-demo canonical **NULL-safe**, **and** the metadata equals the exact
  known pre-CS-021 values. So an unrelated rule, a scope/waiver/effective-date fork, a metadata-only override,
  and an already-upgraded row are all left untouched; idempotent (second run promotes 0). The eight rows that
  stay `VERIFY` only gained blocker `notes`/`source_url` text — informational, not a legality change — so they
  are **not** auto-backfilled into templates; they live in this matrix and the workbook. Upgrade order:
  `alembic upgrade head` → ETL (re-run) → `seed_rule_templates.py` → `seed_rule_templates.py
  --cs021-template-upgrade`. Independent validation on an existing disposable installation promoted one template row on the first run and zero on the second. A fresh installation seeded the verified row directly.
  **Round-3 note:** `--cs021-template-upgrade` now runs **two** bounded, independently-guarded transitions:
  the `NY-MEAL-EVENING` promotion (unchanged) **and** the `NYC-FWW-CLOPEN` `waivable_by_consent` TRUE→FALSE
  flip (`upgrade_cs021_clopen_waiver`) — the latter scoped by the known prior value + full structural match,
  touching only that one field and preserving metadata/overrides/history. No ESSTA template transition is
  included because ESSTA is **not** promoted this round. Both transitions have disposable-DB tests.
- **Tenant overrides:** tenant-local `labor_rules` rows are per-tenant and are **not** touched by a
  template/maven-demo reseed; migrate them deliberately if desired.
- **Disposable DB integration tests** (`test/test_cs021_template_upgrade_db.py`, gated on `DATABASE_URL` +
  `CS061B_DATABASE_INTEGRATION`, never pointed at a shared DB; validated locally inside a rolled-back
  transaction): the clean pre-CS-021 `NY-MEAL-EVENING` row is promoted, idempotent, and an unrelated rule, a
  waiver fork, an effective-date fork, a scope fork, and a metadata-only override are each **preserved**; and
  the `NYC-FWW-CLOPEN` waiver flip changes a stale `TRUE` row, is idempotent on a `FALSE` row, preserves a
  structural fork, leaves metadata untouched, and skips unrelated rules.
- **Engine fixes.** Round 1: `_longest_break_in_window` (one contiguous break, clipped, exact-second; replaces
  the summing `_break_minutes_inside`), `_midway_break` (exact seconds, clipped to shift), `_meal`'s ">6 hours"
  trigger via `_elapsed_hours`. Round 2 (DST, audit): `_elapsed_hours`, `_longest_break_in_window`, and
  `_midway_break` now compute every duration/clip/midpoint on **UTC instants** (`_utc`) — same-ZoneInfo
  subtraction uses wall time, so a fall-back `00:00–06:00` shift read 6h instead of the true 7h. The configured
  clock window is still materialized in **local** time, then reduced to instants. Weekly hour math (`_hours`,
  `_span_hours`, `_week_hours`) is deliberately **unchanged** — its DST-rounding is part of the `NY-SPREAD-10H`
  blocker, not fixed here. Round 3 (CS-021 reopen): `Proposal.protected_leave` (typed, cause-free, appended
  LAST + strict `bool`/`None` validation) + `_essta_context` generalize the ESSTA no-replacement rule to any
  protected safe/sick/prenatal leave (legacy sick path preserved) and **fail closed (raise)** when cover is
  required but applicability is unknown or contradictory — the prior code silently returned no result. The
  canonical `NYC-FWW-CLOPEN` row is set `waivable_by_consent=FALSE` **and** `rest_hours_between_shifts` is in
  `NON_WAIVABLE_BY_CONSENT` so a generic consent waiver cannot flip the clopening FAIL to a waived PASS,
  invariant to a stale field (not a claim about a priced premium — none is priced). No new DB/HTTP/tool
  boundary was added (the F41 observability inventory is unchanged).

## Independent validation

- The focused CS-021, F10, rules-admin and CS-022 suite passed 90 tests and 52 subtests with disposable PostgreSQL enabled.
- A cell-level comparison with the baseline found 13 changes, all in `Labor_Rules` source or verification metadata. Rerunning the workbook updater was a no-op.
- The canonical CS-022 command exited 1. It reported a date gap before 2026-01-01 and an unverified `NYC-FPC-COVERAGE` rule for the interval beginning 2026-01-01. The check remains gated.
- The full PostgreSQL suite passed 667 tests and 237 subtests. Four of the six gated skips passed in a separate six-test PgBouncer run. Two optional Collector checks remain skipped.
- Six migration round-trip tests and all 12 F41 observability tests passed. The call-site scanner and repository static checks also passed.

## Round 3 independent validation

- On disposable PostgreSQL, the scoped upgrade changed one existing clopening template and changed zero rows on rerun. The template kept `VERIFY`. The evening-meal template remained `VERIFIED` and the ESSTA template remained `VERIFY`.
- The workbook updater was a no-op on rerun. Against the previous published revision, only four cells changed, all in the ESSTA and clopening rows. The verification counts remained 22/8/1. The new `Proposal.protected_leave` field follows every existing positional field.
- The focused suite passed 120 tests and 69 subtests, including unknown or conflicting leave facts, the stale clopening waiver flag, preservation of unrelated company waivers, and template forks. The observability gate and six migration round-trip tests passed.
- The canonical CS-022 check still reports a pre-2026 effective-date gap and unverified food-protection coverage.
- The full PostgreSQL suite passed 685 tests and 237 subtests. A separate six-test PgBouncer run covered four of the six gated skips. Two optional Collector checks remained skipped.
