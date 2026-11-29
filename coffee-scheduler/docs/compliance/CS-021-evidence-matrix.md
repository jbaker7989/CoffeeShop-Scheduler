# CS-021 / F19 — compliance verification evidence matrix

**Retrieval date for all primary sources below: 2026-11-28.** Baseline: GitHub `main` at `fe006e8`
(includes CS-022). Scope: the nine `VERIFY` rows and one `ASSUMPTION` row in the canonical
`Labor_Rules` workbook (`data/coffee_shop_labor_rules.xlsx`).

Two separate questions are tracked for every row, because they are separate evidence:

1. **Source support** — does the cited primary source say what the rule's *encoded meaning* claims?
2. **Engine coverage** — does the F10 engine (`compliance/engine.py`) actually *evaluate* that encoded
   meaning, completely and correctly?

A row is promoted to `verification_status = VERIFIED` **only when both are yes.** A confirmed source
over a rule the engine cannot (or only partially) evaluate is **not** a verification and the row stays
`VERIFY` with the exact blocker recorded (here and in the workbook `notes` cell). This is the discipline
`test/test_cs021_compliance_verification.py::PromotionDiscipline` enforces.

## Outcome summary

| Rule | Decision | Why |
| --- | --- | --- |
| `NY-SPREAD-10H` | **VERIFIED** | Source + engine both complete. |
| `NY-MEAL-EARLY-LATE-START` | **VERIFIED** | Source + engine both complete. |
| `NY-MEAL-EVENING` | **VERIFIED** (after engine fix) | Source complete; engine fixed in this change (unit bug). |
| `NY-CALLIN-HOSP` | VERIFY (blocked) | Engine models only the single-shift 3h floor at the regular rate. |
| `FED-MINOR-1415-OCCUPATION` | VERIFY (blocked) | Role→duty mapping is a contested, conservative assumption. |
| `NYC-FWW-CHANGE-PREMIUM` | VERIFY (blocked) | `premium_amount` tier string is unevaluable; engine raises. |
| `NYC-FWW-CLOPEN` | VERIFY (blocked) | $100 premium unmodeled; consent can suppress it. |
| `NYC-ESSTA-NO-REPLACE` | VERIFY (blocked) | Engine triggers on `sick` only; ESSTA covers safe + sick. |
| `NYC-FPC-COVERAGE` | VERIFY (blocked) | Supervisor role + all-hours coverage unmodeled. |
| `NY-TIPCREDIT-EXCLUDED` | ASSUMPTION (kept) | Documented product decision, not a legal ban. |

---

## Verified rows

### NY-SPREAD-10H — spread of hours
- **Source:** 12 NYCRR § 146-1.6 (NY DOL Hospitality Industry Wage Order, Part 146). URL:
  https://forms.labor.ny.gov/WP/CR146.pdf (official DOL text, HTTP 200). Section also mirrored at
  law.cornell.edu/regulations/new-york/12-NYCRR-146-1.6.
- **Applicable version / interval:** Part 146 current wage order; `effective_from = 2026-01-01`,
  unbounded `effective_to`.
- **Affected workers / establishment:** all employees of restaurants and all-year hotels, **regardless of
  the employee's regular rate of pay** (Part 146 coverage is rate-independent — the point the row's note
  asked to confirm).
- **Trigger / outcome:** when the spread (first clock-in to last clock-out of the workday, **including
  unpaid gaps**) is **strictly greater than 10 hours**, the employee is owed **one additional hour of pay
  at the basic minimum hourly wage** (not the regular/tipped rate), once per employee per day.
- **Source supports:** strict >10 trigger ✔; span = first-to-last incl. gaps ✔ (DOL/guidance worked
  example: 7–10 a.m. + 7–10 p.m. = 6h worked, 15h spread, premium owed); premium at basic minimum wage,
  not regular rate ✔; rate-independent applicability ✔.
- **Engine coverage:** `span_hours`/`TRIGGER_WHEN_GT` handler computes earliest-to-latest across the day's
  shifts, fires on `> value_num`, prices `_money(wage_floor)` (the `rate >=` basic-minimum rule), not the
  regular rate. Complete.
- **Workbook delta:** `verification_status VERIFY→VERIFIED`, `verified_on→2026-11-28`,
  `source_url dol.ny.gov/minimum-wage → forms.labor.ny.gov/WP/CR146.pdf`.
- **Tests:** `test_cs021_compliance_verification.py::SpreadOfHours` (AC1) — over/exactly-10h, and the
  gap-counting two-shift case. Thresholds are literal in the test, not read from the workbook.

### NY-MEAL-EARLY-LATE-START — 45-minute midway meal
- **Source:** NY Labor Law § 162(4). URL: https://www.nysenate.gov/legislation/laws/LAB/162 (official NY
  Senate codified text; read 2026-11-28 — note a bare `curl` gets a 403 anti-bot response, the page is
  live in a browser/fetch).
- **Verbatim (§162(4)):** a person "employed for a period or shift of more than six hours starting between
  the hours of one o'clock in the afternoon and six o'clock in the morning" gets "at least sixty minutes
  … when employed in or in connection with a factory, and **forty-five minutes** … when employed in or in
  connection with a **mercantile or other establishment**," taken "at a time **midway** between the
  beginning and end of such employment."
- **Establishment:** a coffee shop is a mercantile/other establishment → **45 minutes** is the correct
  figure (resolves the row's "45 vs 60" note — 60 is the factory figure, not ours).
- **Source supports:** >6h trigger ✔; start window 13:00–06:00 ✔; 45-min duration for non-factory ✔;
  "midway" placement ✔.
- **Engine coverage:** `_meal` `start `-prefixed branch with `midway` consequence → `_midway_break`
  requires a break spanning the shift midpoint of ≥ `value_num` minutes. Complete.
- **Workbook delta:** status→VERIFIED, verified_on→2026-11-28, `source_url https://dol.ny.gov/ → §162`.
- **Tests:** `::MidwayMeal` (AC2) — midway pass, start-of-shift 45-min fail, 6h no-trigger.

### NY-MEAL-EVENING — additional 20-minute evening meal
- **Source:** NY Labor Law § 162(3). Same URL as above.
- **Verbatim (§162(3)):** a person "employed for a period or shift starting before eleven o'clock in the
  morning and continuing later than seven o'clock in the evening" gets "an additional meal period of at
  least **twenty minutes between five and seven o'clock in the evening**."
- **Source supports:** trigger = start before 11:00 **and** end after 19:00 ✔; ≥20 min ✔; window 17:00–
  19:00 ✔. (No ">6h" condition — correctly absent from the engine's evening branch.)
- **Engine coverage:** `_meal` "before 11:00 to after 19:00" branch → `_break_minutes_inside(window)`
  compared to `value_num`. **This revealed a defect:** `_break_minutes_inside` returned *hours*
  (`/60`) but is compared to a *minutes* threshold (20), so a conforming 20/25-min break scored ~0.4 and
  the rule could **never pass** — and the already-`VERIFIED` `NY-MEAL-NOON` (30 min) shared the same
  branch. **Fixed in this change** (`compliance/engine.py::_break_minutes_inside` now returns minutes).
- **Workbook delta:** status→VERIFIED, verified_on→2026-11-28, source_url→§162.
- **Tests:** `::EveningMeal` (AC3) — 25-min inside-window pass, noon break fail, day-not-spanning
  no-trigger. The engine fix has a failing-first test in this class.

---

## Blocked rows (stay VERIFY — exact blockers)

### NY-CALLIN-HOSP — call-in / reporting pay
- **Source:** 12 NYCRR § 146-1.5 (Part 146). Restaurant/all-year hotel call-in pay.
- **What the source requires:** call-in pay floors of **three hours for one shift, six hours for two
  shifts, and eight hours for three shifts** (whichever is *less* than the hours in the regularly
  scheduled shift), and the unworked "call-in pay" **balance is paid at the basic minimum hourly rate**,
  not the employee's regular rate.
- **Engine coverage gap:** the `hours_paid_min >= 3` handler models only the **single-shift 3h floor** and
  prices the whole amount at the employee's **regular `hourly_rate`**. The 6h/8h multi-shift floors and
  the split "attendance at regular rate / balance at basic minimum" structure are unmodeled → materially
  incomplete. **Blocker.**

### FED-MINOR-1415-OCCUPATION — 14–15 permitted-occupation restriction
- **Source:** 29 CFR § 570.34 (permitted) and § 570.33 (prohibited), read via law.cornell.edu/cfr/text/29/.
- **What the source says:** § 570.34(d)–(f) **permit** "cashiering, selling…", "price marking…, bagging
  and carrying out customers' orders" → **Register is clearly permitted.** § 570.33(e) **prohibits**
  operating power-driven "food slicers, food grinders, food choppers, food processors, food cutters, and
  food mixers." **But** § 570.34(i) **permits** kitchen machines "such as but not limited to dishwashers,
  toasters, dumbwaiters, popcorn poppers, milk shake blenders, **coffee grinders, automatic coffee
  machines**." The two paragraphs are in tension for espresso/coffee equipment; § 570.34's intro says its
  permissions do not override § 570.33's prohibitions.
- **Engine coverage / scope gap:** the engine faithfully evaluates an allow-list (`role_eligibility`), and
  Register is sound. The **Barista = barred** classification ("Espresso = power-driven machinery") rests on
  a **contested** reading that § 570.34(i)'s permitted "automatic coffee machines" partly undercuts, and a
  role title is **not** evidence an employee performs only permitted duties. The `Register`-only list is a
  **conservative local duty restriction** (being stricter than federal law is lawful), not a verified
  encoding of the full federal permitted-occupation set. **Blocker** per the plan's explicit caution. The
  engine behavior itself is correct and already tested (`test_labor_compliance.py` F10.ac15).

### NYC-FWW-CHANGE-PREMIUM — schedule-change premium
- **Source:** NYC Admin Code § 20-1222 (Fair Workweek, fast food); DCWP guidance
  (nyc.gov/assets/dca/…/FAQs-FairWorkweek-FastFood.pdf).
- **Engine coverage gap:** `metric = premium_amount`, `unit = USD`, `value_text = "Tiered $10–$75 by
  notice window and change type"`. The engine **raises `ComplianceConfigError`** for `premium_amount`
  ("premium tiers are prose; refusing to invent an amount") — correct fail-closed behavior, but it means
  the rule is **unevaluable** as written. Must be split into one structured row per tier with a modeled
  amount before it can be verified. **Blocker.** (Pinned by AC4 test.)

### NYC-FWW-CLOPEN — clopening rest / premium
- **Source:** NYC Admin Code § 20-1231. **Verbatim effect:** unless the employee **requests or consents in
  writing**, no fast food employer shall require two shifts with **fewer than 11 hours** between them when
  the first ends the prior calendar day or spans two days; **"The fast food employer shall pay the
  employee $100 for each instance that the employee works such shifts."** DCWP rules define this "$100
  Clopening premium" per clopening worked. The $100 is owed **per instance regardless of consent** —
  consent removes the prohibition on *requiring* the shift, not the payment. (Some secondary summaries say
  otherwise; the code text and DCWP rules control.)
- **Engine coverage gap:** modeled as `rest_hours_between_shifts >= 11` returning PASS/FAIL with **no $100
  premium priced**, and `waivable_by_consent = TRUE` + `enforcement = SOFT_COST` means a general written
  consent would flip the row to a clean "waived" PASS and **suppress the premium entirely** — exactly the
  plan's "general consent must not suppress a premium" hazard. **Blocker** until the $100 premium is a
  priced outcome and consent cannot suppress it.

### NYC-ESSTA-NO-REPLACE — no-replacement prohibition
- **Source:** NYC Earned Safe and Sick Time Act (Admin Code ch. 8) + DCWP Paid Safe and Sick Leave rules /
  Final Rule. Confirmed: an employer **may not require an employee to search for or find a replacement**
  to cover hours taken as safe or sick leave.
- **Engine coverage / scope gap:** the `process` handler faithfully blocks "require employee to find
  cover," but `_trigger_ok` fires it **only when `call_out_reason == "sick"`**. ESSTA covers **safe
  time** too (domestic-violence/family-care safe reasons); a safe-time call-out that demanded a
  replacement would not be caught. The encoded prohibition is accurate; its **trigger scope is narrower
  than the Act** → promoting would overclaim scope. **Blocker** until the trigger covers all protected
  reasons. (Engine behavior for the sick case is already tested — F10.ac9.)

### NYC-FPC-COVERAGE — Food Protection Certificate coverage
- **Source:** NYC Health Code Article 81 (§ 81.15). Requires a **supervisor holding a Food Protection
  Certificate** to be **on the premises and supervising during all hours of operation**.
- **Engine coverage / scope gap:** `certified_staff_on_site >= 1` checks only that the **evaluated crew**
  contains **≥1 cert-holder** — not that the holder is the **supervisor**, and not that coverage is
  continuous across **all open hours** (that staffed-hour continuity is the solver's `COV-FPC` coverage
  assumption, which is statutorily distinct from the per-shift headcount). The CS-022 date-coverage note:
  the rule's `effective_from = 2026-01-01` is unbounded, so a coverage window inside it is spanned; the
  gate's effective-date reconciliation is unaffected by this change. **Blocker.** Because this stays
  `VERIFY`, the **F26/CS-022 coverage↔law gate correctly stays fail-closed** for the `COV-FPC` LAW
  citation — CS-022 is **not** activated by this change (its own requirements are not demonstrated).

---

## Assumption row (kept)

### NY-TIPCREDIT-EXCLUDED — tip credit not modeled
- **Source / status:** Product design decision, not a statute. 12 NYCRR Part 146 **permits** a tip credit
  for hospitality employees subject to notice and tip-tracking; the product chooses to model **full
  applicable basic wages with no tip-credit offset**.
- **Consequence:** labor-cost estimates are **conservative (higher)** than a tip-credited payroll would be;
  it does **not** imply a statewide ban on tip credits. Adding tip credits later would require modeling
  the § 146-1.3 tip-credit notice, tipped-occupation classification, and tip records.
- **Decision:** keep `ASSUMPTION`; `enforcement = PAY_ONLY` so it never binds a schedule. No promotion.

---

## Deployment / data notes
- **Update path:** `data/apply_cs021_verification.py` — deterministic, cell-scoped, idempotent (re-run =
  byte-for-byte no-op; refuses to run if a "blocked" row is not `VERIFY`). It is the only thing that edited
  the workbook; no bytes were blindly normalized.
- **Fresh vs. seeded DBs:** the canonical demo DB is (re)seeded from this workbook by
  `scripts/etl_excel_to_postgres.py` (`maven-demo`), then `scripts/seed_rule_templates.py` backfills
  `labor_rule_templates`. A **fresh** bootstrap (migrate → ETL → seed) picks up the new statuses
  automatically. An **already-seeded** DB needs the ETL re-run (or an equivalent bounded `UPDATE` of
  `labor_rules.verification_status/verified_on/source_url/notes` for the four changed rows) under the
  owner/migrator role; **tenant overrides** of these rows (tenant-local `labor_rules`) are not touched by a
  template/maven-demo reseed and must be migrated deliberately if desired. These DB steps are **not run
  here** — Codex owns validations and publishing.
- **Engine fix:** `compliance/engine.py::_break_minutes_inside` unit bug (hours→minutes). Affects
  `NY-MEAL-EVENING` and the previously-shipped `NY-MEAL-NOON`; both now evaluate correctly.
