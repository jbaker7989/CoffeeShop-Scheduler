# PostgreSQL schema & ERD — Coffee Shop Scheduler (F47 / CS-047)

**Status:** Implemented in migration `0001` (applied to the local data plane; §5 decisions resolved) · **Owner:** TBD · **Date:** 2026-11-12
**Decision:** the schema is **multi-tenant-ready from day one** — every tenant-owned domain table carries `tenant_id`
and is protected by Row-Level Security, with `maven-demo` as the sole seed tenant. The SaaS features
(F60–F70) then add auth/billing/admin *around* an already-isolated core rather than reworking every table.
See [`../../PLAN.md`](../../PLAN.md) and [`architecture/saas-multi-tenancy.md`](./architecture/saas-multi-tenancy.md).

This document is the canonical contract. **Alembic migrations under `coffee-scheduler/db/` are generated
from this schema, not the other way round.** It supersedes the `.xlsx` workbooks as the source of truth;
the workbooks become ETL inputs (F44) and export targets (F46).

---

## 1. Conventions

### 1.1 Tenancy & isolation (applies to every *tenant-owned* domain table)
- Every tenant-owned domain table has `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE`.
- Every tenant-owned domain table: `ENABLE` **and** `FORCE ROW LEVEL SECURITY`, with a policy
  `USING (tenant_id = current_setting('app.tenant_id', true)::uuid)` **and** the same `WITH CHECK`.
- The application connects as a **non-owner** role (`app_rw` / `app_ro`) without `BYPASSRLS`; only the
  `migrator` role bypasses RLS (migrations + ETL). `current_setting(..., true)` returns NULL when unset,
  so a query with no tenant context matches **zero rows** (fail-closed).
- Every tenant-owned table index and every former global `UNIQUE` is **prefixed with `tenant_id`**, so two tenants can reuse
  the same natural key (`rule_id`, `location_id`, …) independently.
- **Explicit table categories:**
  - `tenants` is the global root, has no `tenant_id`, and is protected by self-scoped RLS; application roles may read only the current tenant row and cannot mutate it directly.
  - `weather_codes` is the sole shared global reference table in the F47 data plane. It has no `tenant_id` or RLS; `app_rw` and `app_ro` have `SELECT` only. The migration/ETL owner is the only writer, and tenant snapshot loads upsert codes without pruning them.
  - `labor_rule_templates` is a global, reviewed policy registry added by CS-062. It has no `tenant_id` or RLS and no direct grants to application roles; only narrowly scoped security-definer onboarding functions read it. Migrations own changes.
  - `employee_pii` is **not** a global exception: it has `tenant_id` and RLS, while direct access is restricted to `secrets_rw`.
- Any future table without `tenant_id` must be added to the appropriate named category above with its RLS and writer policy before it is created. A missing `tenant_id` alone never establishes that a table is global.

### 1.2 Naming & types
- Tables & columns: `snake_case`, plural table names. Surrogate PKs are `UUID DEFAULT gen_random_uuid()`
  except where a stable natural/business key already exists (`rule_id`, `location_id`, `product_id`,
  `transaction_id`, `weather_code`) — those are kept and scoped by `tenant_id`.
- Money: `NUMERIC(10,2)`. Rates/multipliers: `NUMERIC`. Times: `TIME`; timestamps: `TIMESTAMPTZ`.
- Booleans are real `BOOLEAN`. Controlled vocabularies use `CHECK (… IN (…))` or native `ENUM` where the
  set is stable (see each table). Loose/extensible config uses `JSONB`.
- Ages are **never stored** — `employees.dob` only; age is computed on the shift date (carried over from the
  single-tenant PII rule).

### 1.3 Effective-dating (temporal tables)
Tables whose rows are valid over a date window use a half-open range and a GiST exclusion constraint so two
overlapping versions of the same key cannot coexist:
```sql
validity daterange NOT NULL DEFAULT daterange(effective_from, effective_to, '[)'),
EXCLUDE USING gist (tenant_id WITH =, <natural_key> WITH =, validity WITH &&)
```
Applies to: `labor_rules`, `consent_waivers`, `school_calendar`, `events`. (`holidays` is keyed by date, no
overlap possible.)

### 1.4 Partitioning (high-volume tables)
`PARTITION BY RANGE` on the time column, monthly partitions, created ahead by a maintenance job:
- `transactions` → `transaction_date`
- `weather_hourly` → `date`
- `rule_eval_log` → `evaluated_at`

A partitioned table's primary key **must include the partition key**, so those PKs are composite
(e.g. `transactions (tenant_id, transaction_id, transaction_date)`).

### 1.5 Roles
| Role | Grants | Used by |
|---|---|---|
| `migrator` | owner + `BYPASSRLS` | Alembic migrations, ETL (F44) |
| `app_rw` | `SELECT/INSERT/UPDATE/DELETE` on tenant-owned domain tables; `SELECT` only on `tenants` and `weather_codes`; no direct access to `labor_rule_templates`; **no** `BYPASSRLS` | Solver, manager UI, write paths |
| `app_ro` | `SELECT` on tenant-owned domain tables, `tenants`, and `weather_codes`; no direct access to `labor_rule_templates` | Labor-Compliance agent, analytics, read paths |
| `secrets_rw` | DML on `employee_pii` / future `tenant_secrets` only | the narrow path that needs PII/secrets |
| `supervision_ops` | Tenant-scoped read and write on reviewed supervision records, with access to the tenant timezone and scheduling evidence lock | Operations import of reviewed supervision plans |

### 1.6 Soft-delete lifecycle
- **Tier A editable records** — `employer_config`, `stores`, `store_hours`, `stations`, `fixed_tasks`,
  `coverage_rules`, `shift_rules`, `cost_targets`, `throughput_standards`, `demand_adjustments`,
  `product_taxonomy`, `taxonomy_meta`, `employees`, `employee_pii`, `labor_rules`, `consent_waivers`,
  `school_calendars`, `school_calendar_days`, `holidays`, `schedules`, `shifts`, `shift_assignments`, and
  `forecasts` carry `deleted_at TIMESTAMPTZ NULL` and `deleted_by UUID NULL`. Normal deletion sets those
  markers; it never removes a row. Each has `idx_<table>_live (tenant_id) WHERE deleted_at IS NULL` and an
  `AS RESTRICTIVE FOR SELECT` `soft_delete_hidden` policy. The policy hides marked rows unless a trusted
  admin transaction has set `SET LOCAL app.show_deleted = 'on'`; its
  `current_setting('app.show_deleted', true)` form safely hides rows when the GUC is unset.
- **Tier B existing lifecycle** — `tenants.status`, `tenant_invitations.status`, `tenant_users.is_active`,
  and `events.status` remain their lifecycle markers; no duplicate marker columns are added.
- **Tier C exclusions** — `calibration_log`, `rule_eval_log`, `audit_log`, and `auth_login_attempts` are
  append-only/immutable; `transactions`, `weather_hourly`, and `weather_daily` are immutable ingested source
  data and are re-ingested rather than edited; `weather_codes` is a global reference; and
  `auth_refresh_tokens`, `auth_revoked_tokens`, `auth_password_reset_tokens`, `auth_mfa_recovery_codes`,
  `onboarding_verification_tokens`, and `saas_admins` are security-token/admin infrastructure with their own
  expiry/consumption hygiene. None gets
  a soft-delete marker.
- **F69 carve-out** — the audited GDPR erasure path is the only hard-delete exception: it may erase
  `employee_pii` after the retention process or purge a whole tenant, including backup purge. It is not an
  ordinary repository, migration, or UI operation.

---

## 2. ERD

```mermaid
erDiagram
    tenants ||--o{ employees : has
    tenants ||--o{ stores : has
    tenants ||--o{ labor_rules : has
    tenants ||--o{ transactions : has

    employees ||--o| employee_pii : "1:1 (restricted)"
    employees }o--|| stores : "home_location_id"
    employees }o--o| school_calendars : "school_calendar_id"
    employees ||--o{ consent_waivers : "has"
    employees ||--o{ shift_assignments : "assigned"

    stores ||--o{ store_hours : "per-day hours"
    stores ||--o{ stations : "has"
    stores ||--o{ fixed_tasks : "has"
    stores ||--o{ cost_targets : "has"
    stores ||--o{ coverage_rules : "has"
    stores ||--o{ transactions : "at"
    stores ||--o{ weather_daily : "at"
    stores ||--o{ demand_adjustments : "scoped"
    stores ||--o{ events : "at"

    product_taxonomy ||--o{ transactions : "classifies"
    product_taxonomy }o--|| throughput_standards : "category"
    taxonomy_meta ||--o{ product_taxonomy : "versions"

    labor_rules ||--o{ consent_waivers : "waivable"
    labor_rules ||--o{ rule_eval_log : "evaluated"

    schedules ||--o{ shifts : "contains"
    shifts ||--o{ shift_assignments : "staffed by"
    shifts ||--o{ rule_eval_log : "checked"
    forecasts }o--|| stores : "for store"

    weather_codes ||--o{ weather_hourly : "describes"
    weather_hourly }o--|| stores : "at"
    school_calendars ||--o{ school_calendar_days : "day rows"
    holidays }o--|| tenants : "scoped"
    employer_config }o--|| tenants : "scoped"
    calibration_log }o--|| tenants : "scoped"
```

> The ERD is grouped for readability; `tenant_id` FKs to `tenants` are implicit on **every** domain table
> and omitted from the diagram to keep it legible. `weather_codes` and `tenants` are the only global tables.

---

## 3. Tables

Each table lists its source sheet, columns, PK, FKs (with `ON DELETE`), indexes, and any RLS/partition/
temporal notes. `tid` = `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE` (RLS-protected),
stated once per table rather than repeated.

### 3.1 `tenants` *(root; global, no RLS)*
Source: SaaS plan (new). | PK `id UUID`.
| col | type | notes |
|---|---|---|
| id | UUID PK | `gen_random_uuid()` |
| slug | TEXT UNIQUE NOT NULL | URL-safe; reserved-slug denylist enforced in app |
| name | TEXT NOT NULL | |
| status | TEXT NOT NULL | `CHECK IN ('trial','active','suspended','churned')` |
| plan | TEXT NOT NULL DEFAULT 'starter' | `CHECK IN ('starter','pro','enterprise')` |
| jurisdiction | TEXT NOT NULL DEFAULT 'NY-STATE+NYC' | drives rule-engine lookup |
| timezone | TEXT NOT NULL DEFAULT 'America/New_York' | IANA tz |
| created_at | TIMESTAMPTZ NOT NULL DEFAULT now() | |
| trial_ends_at | TIMESTAMPTZ NULL | CS-062; trial suspension deadline |
| provisioned_at | TIMESTAMPTZ NULL | CS-062 idempotent provisioning marker |
| settings | JSONB NOT NULL DEFAULT '{}' | non-secret config only |

Seed row: `maven-demo` (`active`, `pro`, `NY-STATE+NYC`).

### 3.1a CS-062 onboarding support

`tenant_users.email_verified_at TIMESTAMPTZ NULL` is the reusable verified-action gate: owners can
authenticate before verification, but provisioning (and the future solver `/schedule` surface) requires it.
`onboarding_verification_tokens` is tenant-scoped, RLS-enabled token infrastructure with a composite
`(tenant_id,user_id)` FK, a unique peppered `token_digest`, expiry, consumption timestamp, and creation
timestamp; raw verification secrets are never stored. `labor_rule_templates` is deliberately global/no-RLS,
but not directly readable by application roles; the security-definer onboarding port is its only runtime reader.
It is keyed by `(jurisdiction, rule_id, effective_from)`. Migration `0016` snapshots the
reviewed Maven `US-FED`/`NY-STATE`/`NYC` rules under the verified tenant jurisdiction `NY-STATE+NYC`.
Provisioning refuses a jurisdiction that has no template; it never falls back to NY rules.

### 3.2 `employer_config`
Source: `coffee_shop_labor_rules.xlsx!Employer_Config`. | PK `(tenant_id, employer_id)`.
`employer_id, employer_name, jurisdiction, wage_order, fww_covered BOOLEAN, chain_location_count INT, notes,
deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL`. RLS. Index `(tenant_id, employer_id)` plus live-row index.

### 3.3 `stores` + `store_hours` *(split from the workbook's `Store_Profile` sheet)*
Source: `labor_standards!Store_Profile`. **Split into two tables** so every store FK has a unique store key
(the flat per-day grid is not unique on `location_id`, which ~12 tables FK to). Decided in migration `0001`.
- **`stores`** *(store identity)* — PK `(tenant_id, location_id)`. `location_id INT, store_location TEXT,
  max_staff_on_floor INT, stations INT, profile_type TEXT, basis TEXT`. This is the FK target for
  `stations`, `fixed_tasks`, `coverage_rules`, `cost_targets`, `demand_adjustments`, `employees.home_location_id`,
  `transactions.store_id`, `weather_hourly`, `weather_daily`, `events`, `schedules`, `shifts`, `forecasts`.
- **`store_hours`** *(per-day grid)* — PK `(tenant_id, location_id, day_of_week)`;
  FK `(tenant_id, location_id)` → `stores`. `open_time TIME, close_time TIME, pre_open_minutes INT,
  post_close_minutes INT, first_staff_in TIME, last_staff_out TIME`.
Both carry `deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL` and a live-row index. `first_staff_in`/
`last_staff_out` are populated by ETL from open/close ± pre/post minutes (plain columns in `0001`, not generated,
to keep the first migration simple).

### 3.4 `stations`
Source: `labor_standards!Stations`. | PK `(tenant_id, station_id)`.
`station_id, location_id INT, store_location TEXT, station_type TEXT, staffed_by_role TEXT`.
FK `(tenant_id, location_id)` → `stores.location_id` (`ON DELETE CASCADE`). RLS. `deleted_at TIMESTAMPTZ NULL`,
`deleted_by UUID NULL`, and a live-row index.

### 3.5 `fixed_tasks`
Source: `labor_standards!Fixed_Tasks`. | PK `(tenant_id, task_id)`.
`task_id, location_id INT, task TEXT, role TEXT, duration_minutes INT, timing TEXT, frequency TEXT, basis TEXT`.
FK location. RLS. `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index.

### 3.6 `coverage_rules`
Source: `labor_standards!Coverage_Rules`. | PK `(tenant_id, rule_id)`.
`rule_id TEXT, location_id INT NULL, description TEXT, value TEXT, unit TEXT, basis TEXT`. `location_id` NULL = all
stores. RLS. `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index. Cross-ref: F26
reconciliation with `labor_rules`.

### 3.7 `shift_rules`
Source: `labor_standards!Shift_Rules`. | PK `(tenant_id, rule_id)`.
`rule_id TEXT, description TEXT, value TEXT, unit TEXT, basis TEXT, deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL`.
RLS. Live-row index.

### 3.8 `cost_targets`
Source: `labor_standards!Cost_Targets`. | PK `(tenant_id, location_id)`.
`location_id INT, store_location TEXT, target_labor_pct_of_sales NUMERIC, weekly_overtime_budget_usd NUMERIC(10,2),
understaffing_penalty_weight NUMERIC, premium_penalty_weight NUMERIC, basis TEXT, deleted_at TIMESTAMPTZ NULL,
deleted_by UUID NULL`. FK location. RLS. Live-row index.

### 3.9 `throughput_standards`
Source: `labor_standards!Throughput_Standards`. | PK `(tenant_id, product_category)`.
`product_category TEXT, prep_role TEXT, items_sold_jan_jun_2023 INT, seconds_per_unit NUMERIC,
units_per_labor_hour NUMERIC, basis TEXT, notes TEXT`. Includes the `(per transaction overhead)` pseudo-row.
RLS. `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index. Coverage invariant with
`product_taxonomy.product_category` (BUG-002 guard → DB `CHECK`/trigger or ETL assert).

### 3.10 `demand_adjustments`
Source: `labor_standards!Demand_Adjustments`. | PK `(tenant_id, adjustment_id)`.
`adjustment_id TEXT, trigger_type TEXT, condition TEXT, location_id INT NULL, demand_multiplier NUMERIC,
staff_delta INT, applies_hours TEXT, basis TEXT, notes TEXT, deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL`.
RLS. Live-row index. `demand_multiplier` `CHECK BETWEEN 0.5 AND 1.5`.

### 3.11 `product_taxonomy`
Source: `labor_standards!Product_Taxonomy` (CS-009). | PK `(tenant_id, product_id)`.
`product_id INT, product_detail TEXT, product_type TEXT, product_category TEXT, taxonomy_version TEXT`.
FK `(tenant_id, taxonomy_version)` → `taxonomy_meta`. RLS. `product_id → product_category` is a function
(enforced by PK + app/ETL assert, per F29.AC2). Also `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`,
and a live-row index.

### 3.12 `taxonomy_meta`
Source: `labor_standards!Taxonomy_Meta`. | PK `(tenant_id, taxonomy_version)`.
`taxonomy_version TEXT, source_period TEXT, generated_on DATE, n_products INT, n_types INT, n_categories INT,
deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL`. RLS. Live-row index.

### 3.13 `calibration_log`
Source: `labor_standards!Calibration_Log` (CS-008). | PK `(tenant_id, calibration_id)`.
`calibration_id TEXT, "table" TEXT, row_key TEXT, planned_value TEXT, observed_value TEXT, sample_period TEXT,
proposed_value TEXT, approved_by TEXT, approved_on DATE, notes TEXT`. **Append-only** (no UPDATE/DELETE grant
to `app_rw`). RLS.

### 3.14 `employees`
Source: `coffee_shop_staff.xlsx!Staff` (PII removed). | PK `(tenant_id, employee_id)`.
`employee_id INT, first_name TEXT, last_name TEXT, sex TEXT, dob DATE, role TEXT CHECK IN('Barista','Register','Shift lead'),
skill_level INT CHECK(1..3), home_location_id INT, cross_location_eligible BOOLEAN, is_key_holder BOOLEAN,
cash_authorised BOOLEAN, food_protection_cert BOOLEAN, hourly_rate NUMERIC(10,2), availability_persona TEXT,
min_hours_week INT, max_hours_week INT CHECK(min<=max), is_enrolled BOOLEAN, school_calendar_id TEXT NULL,
grade_band TEXT CHECK IN('HS','College','None'), has_other_employer BOOLEAN`.
FKs: `(tenant_id, home_location_id)` → `stores`; `(tenant_id, school_calendar_id)` → `school_calendars`
(NULL iff not enrolled, `CHECK (is_enrolled = (school_calendar_id IS NOT NULL))`). RLS.
Legality `CHECK`s (minor never key-holder; minor weekly caps) carried from `validate_roster_fields.py`.
`deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index.

### 3.15 `employee_pii` *(restricted)*
Source: `data/private/coffee_shop_staff_pii.xlsx`. | PK `(tenant_id, employee_id)`; FK → `employees` (`ON DELETE CASCADE`).
`ssn TEXT, line1 TEXT, line2 TEXT, city TEXT, state TEXT, zipcode TEXT` (encrypted at rest; app-level
envelope encryption for `ssn`). Separate RLS + **separate grant**: only `secrets_rw`/`migrator` read it; `app_rw`/`app_ro`
have **no** grant. `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and the new restrictive policy do not
widen that grant; it has a live-row index. Supports employee-level right-to-be-forgotten (F69).

### 3.16 `labor_rules` *(temporal)*
Source: `labor_rules!Labor_Rules`. | PK `(tenant_id, rule_id, effective_from)`.
28 cols: `rule_id, rule_category, jurisdiction, wage_order, enforcement, applies_age_min INT, applies_age_max INT,
applies_school_status, applies_day_type, applies_season, requires_employer_flag, metric, operator, value_num NUMERIC,
value_time TIME, value_text, unit, consequence, waivable_by_consent BOOLEAN, waiver_doc_required BOOLEAN, priority INT,
effective_from DATE, effective_to DATE NULL, source_citation, source_url, verification_status, verified_on DATE, notes`.
Temporal: `validity daterange` + `EXCLUDE USING gist (tenant_id =, rule_id =, validity &&)` — no overlapping versions of a rule.
RLS. Index `(tenant_id, jurisdiction, rule_category)`, plus `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`,
and a live-row index.

### 3.17 `consent_waivers` *(temporal)*
Source: `labor_rules!Consent_Waivers`. | PK `(tenant_id, waiver_id)`.
`waiver_id TEXT, employee_id INT, rule_id TEXT, document_type TEXT, valid_from DATE, valid_to DATE NULL, doc_reference TEXT, notes TEXT`.
FKs employee, rule. `EXCLUDE (tenant_id =, employee_id =, rule_id =, validity &&)` — one active waiver per employee×rule.
RLS. `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index.

### 3.18 `rule_eval_log` *(partitioned, append-only)*
Source: `labor_rules!Rule_Eval_Log`. | PK `(tenant_id, eval_id, evaluated_at)`; **PARTITION BY RANGE (evaluated_at)** monthly.
`eval_id UUID, schedule_id UUID, shift_id UUID, employee_id INT, rule_id TEXT, result TEXT CHECK IN('PASS','FAIL','PREMIUM','WARN'),
premium_cost_usd NUMERIC(10,2), evaluated_at TIMESTAMPTZ, agent TEXT, notes TEXT`. FKs employee/rule/shift. Append-only. RLS.
Index `(tenant_id, rule_id, result)`, `(tenant_id, shift_id)`.

### 3.19 `school_calendars` + `school_calendar_days`
Source: `labor_rules!School_Calendar`. Split the flat sheet into a header (`school_calendars`: PK
`(tenant_id, calendar_id)`, `calendar_source, source_url, effective_from, effective_to, is_assumption, notes`)
and day rows (`school_calendar_days`: PK `(tenant_id, calendar_id, date)`, `in_session BOOLEAN, day_before_school_day BOOLEAN`).
FK days→header. RLS. **Normalized form chosen in migration `0001`** so `employees.school_calendar_id` has a
unique FK target (`school_calendars.calendar_id`); a flat single table has no unique `calendar_id` to point at.
Both tables have `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index.

### 3.20 `holidays`
Source: `labor_rules!Holiday_Calendar`. | PK `(tenant_id, holiday_id)`.
`holiday_id TEXT, date DATE, holiday TEXT, jurisdiction TEXT, calendar_source, source_url, effective_from DATE,
effective_to DATE NULL, is_assumption BOOLEAN, notes TEXT, deleted_at TIMESTAMPTZ NULL, deleted_by UUID NULL`.
Index `(tenant_id, date, jurisdiction)` plus a live-row index. RLS.

### 3.21 `transactions` *(partitioned)*
Source: `coffee_shop_sales.xlsx` (~149k rows). | PK `(tenant_id, transaction_id, transaction_date)`;
**PARTITION BY RANGE (transaction_date)** monthly.
`transaction_id BIGINT, transaction_date DATE, transaction_time TIME, transaction_qty INT, store_id INT,
store_location TEXT, product_id INT, unit_price NUMERIC(10,2), product_category TEXT, product_type TEXT, product_detail TEXT`.
FKs: `(tenant_id, store_id)`→`stores.location_id`; `(tenant_id, product_id)`→`product_taxonomy`.
RLS. Index `(tenant_id, store_id, transaction_date)`, `(tenant_id, product_id)`.

### 3.22 `weather_hourly` *(partitioned)*
Source: `weather_forecast.xlsx!Hourly_Sales_Weather` (~9k rows). | PK `(tenant_id, location_id, date, hour)`;
**PARTITION BY RANGE (date)**. Columns per sheet (`temperature_2m … weather_bucket, in_trading_hours`, plus the
joined `line_items/items/revenue`). `weather_code` FK → `weather_codes`. RLS.

### 3.23 `weather_daily`
Source: `weather_forecast.xlsx!Daily_Sales_Weather` (543 rows). | PK `(tenant_id, location_id, date)`.
`line_items, items, revenue NUMERIC(10,2), temp_max_f, temp_min_f, temp_mean_f, precip_in, snow_in, max_wind_mph,
rain_hours INT, dominant_weather TEXT`. FK store. RLS. (Feeds CS-008 calibration.)

### 3.24 `weather_codes` *(global reference; no RLS)*
Source: `weather_forecast.xlsx!Weather_Codes`. | PK `weather_code INT`. `description TEXT, bucket TEXT`. WMO standard — shared across tenants.

### 3.25 `events` *(temporal; new, F50/CS-050)*
Per-store effective-dated events feeding the forecaster/solver. PK `(tenant_id, event_id)`.
`event_id UUID, location_id INT, event_type TEXT, title TEXT, start_at TIMESTAMPTZ, end_at TIMESTAMPTZ,
demand_multiplier NUMERIC, status TEXT CHECK IN('active','cancelled'), source TEXT`. Cancellation closes the row
(status) rather than deleting. `EXCLUDE` on overlap per store+type optional. RLS.

### 3.26 Solver output — `schedules`, `shifts`, `shift_assignments`, `forecasts` *(new)*
Referenced by `rule_eval_log`; produced by the solver (F11) and forecaster (F8/F12).
- `schedules` — PK `(tenant_id, schedule_id UUID)`; `location_id, week_start DATE, status, created_at, solver_version`.
- `shifts` — PK `(tenant_id, shift_id UUID)`; FK schedule; `location_id, station_id, start_at, end_at, role`.
- `shift_assignments` — PK `(tenant_id, shift_id, employee_id)`; FK shift + employee; `is_meal_break_covered BOOLEAN`.
- `forecasts` — PK `(tenant_id, forecast_id UUID)`; `location_id, product_category, forecast_hour TIMESTAMPTZ,
  p70 NUMERIC, lower NUMERIC, upper NUMERIC, model_version, taxonomy_version` (consumes CS-009/CS-012 contract).
All have `deleted_at TIMESTAMPTZ NULL`, `deleted_by UUID NULL`, and a live-row index. Solver regeneration
soft-deletes superseded schedules/shifts rather than deleting them. All RLS; indexes
`(tenant_id, location_id, week_start/forecast_hour)`.

### 3.27 Derived / QA (materialized views, not base tables)
- `hourly_demand` (from `transactions`) ← `labor_standards!Hourly_Demand`: a **materialized view** aggregating
  line-items/items per `(location_id, day_of_week, hour_start)`; refreshed after ETL/ingest.
- `hours_validation` ← `labor_standards!Hours_Validation`: a **view** asserting trading inside operating hours
  (QA, not source data). `Store_Profile` generated columns + this view replace the workbook's manual sheet.
- `Summary` / `Data_Dictionary` / `Schema` / `README` / `Out_of_Scope` sheets are **not** migrated — they are
  workbook documentation, superseded by this file.

---

## 4. Mapping the current `validate_*.py` invariants to the database

The xlsx-era guarantees become DB constraints (checked by Postgres) or post-load ETL assertions (F44):

| Invariant (today) | Becomes |
|---|---|
| roster: `min_hours_week ≤ max_hours_week`; minor never key-holder; minor weekly caps | `CHECK` constraints on `employees` |
| roster: `school_calendar_id` set iff enrolled | `CHECK (is_enrolled = (school_calendar_id IS NOT NULL))` + FK |
| per-store feasibility (≥3 key-holders, ≥2 skill-3 baristas, ≥4 FPC) | ETL post-load assertion (aggregate; not a row constraint) |
| taxonomy: `product_id → category` is a function; sales ⊆ throughput (BUG-002) | PK on `product_taxonomy` + FK `transactions.product_id`; `throughput` coverage ETL assert |
| calibration: append-only audit; basis ∈ {ASSUMPTION,CALIBRATED} | append-only grant; `CHECK` on `basis` |
| weather multiplier ∈ [0.5,1.5] | `CHECK` on `demand_adjustments.demand_multiplier` |
| labor-rule effective-date non-overlap | `EXCLUDE USING gist` on `labor_rules` |
| every rule has a `rule_id`; every transaction a valid `store_id` | `NOT NULL` + FK |

ETL (F44) runs the aggregate assertions that cannot be expressed as row constraints and reports per-table
row counts, mirroring the current validators' PASS/FAIL reports.

---

### 4.8 `open_shift_claims`, `store_supervision_operating_days` and `store_supervision_duty`

`open_shift_claims` uses primary key `(tenant_id, id)`. Tenant-composite foreign keys bind
each claim to its posting, employee, claimant, optional decision actor and confirmed F74
schedule version. The unique `(tenant_id, claimant, request_id)` key provides replay identity.
A partial unique index on `(tenant_id, posting_id)` limits each opening to one pending or
confirmed claim. Status transitions preserve the row and write append-only audit events.

`store_supervision_operating_days` uses primary key `(tenant_id, location_id, local_day)`
and references the same tenant's store. `operating` is a bounded half-open `tstzmultirange`
inside that local day. A present empty multirange records a reviewed closure. `source_ref`,
`revision` and `source_digest` identify the reviewed import. Missing days provide no evidence.

`store_supervision_duty` adds `employee_id` to the operating-day key. Its same-tenant,
same-employee credential reference binds each on-duty multirange to a specific credential.
An empty duty multirange records a withdrawn assignment. Both supervision tables enforce
tenant RLS. The supervision import takes the schedule evidence lock and audits each revision.
These records describe planned operation and duty. Actual attendance requires its own evidence.
Downgrade refuses to remove recorded claims and reviewed supervision history.

Migration 0041 adds an insert trigger on `schedule_versions`. When the exact verified supervision
rule applies, the trigger writes an append-only audit event with the publication version, rule
effective bounds and the review revision and digest for each applicable operating day. The event
contains no employee or credential document fields.

`store_actual_supervision_reviews` stores observed records for completed local days. Its primary
key is `(tenant_id, location_id, local_day, revision)` and its store foreign key stays in tenant scope.
Each immutable revision contains an operating multirange, a bounded JSON array of observed
supervision intervals, an opaque source reference and its digest. `supervision_ops` can append
new revisions. The normal plan reader cannot use these records as planned evidence.
Migration 0042 refuses downgrade when actual review history exists.

Migration 0043 records each material pending claim price acknowledgement in the append-only audit
log. The claim keeps its original request identity and expiration. Audit entries include old and
new price fingerprints and omit signed quote tokens.

Migration 0044 indexes actual reviews by tenant, local day, location, and descending revision
for retrospective assessment and conflict detection.

`open_shift_outcome_notifications` uses the claim's composite key `(tenant_id, claim_id)`
as both primary key and foreign key. A status-transition trigger creates one item per rejected,
withdrawn, or recorded expired claim in the same transaction. The gateway checks the current
claimant before reading an item or setting `read_at`. Tenant RLS is forced. Confirmed awards use
the F74 inbox notification. A populated inbox blocks destructive downgrade.

Migration 0046 indexes pending claims by tenant, expiry and claim ID. The tenant-scoped expiry job
uses row locks and skips busy claims. An expiration transition, its audit row and its employee
inbox notice commit together.

### `minor_duty_evidence` and `minor_duty_fact`

Migration 0050 stores dated duty and equipment evidence for a tenant, store, and station.
`minor_duty_evidence` identifies a record by `(tenant_id, evidence_id)` and records its
source, completeness, archive state and half-open effective dates. A record is bound to
its station's **canonical** store by a composite foreign key
`(tenant_id, station_id, location_id) → stations` (backed by a matching unique key on
`stations`), so evidence cannot claim a station belongs to a store it does not — a
wrong-store, nonexistent, or store-less station is rejected at provisioning (BUG-096).
`minor_duty_fact` binds each operation and optional equipment class to its parent with a
tenant-composite foreign key.

Both tables force tenant RLS. Scheduling roles have read access. The dedicated
`minor_duty_ops` role manages evidence under the schedule evidence lock. Downgrade
refuses to drop recorded evidence. The migration provisions no inventory or producer.

### 4.12 `employer_workday_authority`

Migration 0051 records effective workday settings for a tenant, employer and store. The primary
key is `(tenant_id, employer_id, location_id, effective_from)`. Both foreign keys include the
tenant. Each record has an explicit IANA zone, local start time, inclusive start date, optional
exclusive end date and source reference. An exclusion constraint prevents concurrent effective
records for a single tenant and store.

Tenant RLS is forced. The application scheduling roles can read the table. Evidence writes
use the schedule evidence lock. The migration seeds no rows and refuses to drop a populated
authority table.

### 4.13 Protected leave facts

Migration 0052 stores cause-free, tenant-scoped classifications for an employee
and a half-open interval. The restricted app_rw accessor preserves the tenant
scope. Ordinary scheduling roles have no direct access to the table. Production
writes require a separately approved source.

### 4.14 Employee call-out identity

Migration 0053 records the authenticated reporter and schedule version for employee
call-outs in `shift_cover_requests`. The existing assignment index limits active requests
to one per shift and employee. The insert trigger audits the reporting actor and that
coverage belongs to the manager. Audit events omit leave cause and classification.
Downgrade refuses to discard retained call-out history.

### 4.15 Store meal-period policies

Migration 0054 adds `store_meal_period_policies`, a trusted opt-in per tenant and
store with a local effective date and an approval reference. The foreign key
prevents attaching a policy to another tenant's store. Scheduling roles have
tenant-scoped read access. Policy writes use the shared schedule evidence lock.
The migration seeds no policy rows and preserves retained policy evidence on
downgrade by refusing to drop a populated table.

### 4.16 Minor equipment classifications

Migration 0057 adds `minor_equipment_classifications`, the approved catalog that
classifies a device key for 14–15-year-olds ([[CS-021j]], `docs/sdd-cs021j.md`).
Each record carries the reviewed operation, a `PERMITTED`/`RESTRICTED` class, the
reviewed equipment paragraph (only 29 CFR §570.34(i) for `PERMITTED` and §570.33(e)
for `RESTRICTED`), an `https://` source on eCFR, DOL or the Federal Register, an
approval reference (printable ASCII, no surrounding or whitespace-only value) and
date, and a half-open effective period. Every date must lie in years 1–9999 so it
round-trips to Python when the snapshot is loaded.
A GiST exclusion rejects overlapping periods for one tenant and key. Tenant RLS is
forced. Scheduling roles may only read. `equipment_catalog_ops` may insert and may
close an open version's `effective_to` once; a trigger refuses any other change,
so corrections are new versions. Writes use the shared schedule evidence lock.
The migration seeds no records and refuses to drop a populated catalog.

### 4.17 Canonical station duty roster and produced duty evidence

Migration 0058 adds the canonical, effective-dated station duty roster read by the
CS-021i producer ([[CS-021i]], `docs/sdd-cs021i.md`):
`station_duty_roster_versions` (one half-open validity period per station version,
bound to the station's canonical store by composite FK, no overlapping versions, a
completeness flag and a source reference) and `station_duty_roster_lines` (one row
per `(duty_code, equipment_key)`, `UNIQUE NULLS NOT DISTINCT`, so a duty may use
several devices; NULL = no device). Tenant RLS is forced; scheduling roles read only;
`station_duty_roster_ops` inserts versions and lines, deletes lines and closes
`valid_to`. `minor_duty_evidence` gains `source_version` and `source_digest`, and
`minor_duty_fact` is re-keyed to `UNIQUE NULLS NOT DISTINCT (tenant_id, evidence_id,
duty_code, device_class)`. Only the `SECURITY DEFINER` function
`refresh_minor_duty_evidence(station, version, digest)` (EXECUTE: `app_rw`; `READ
COMMITTED` only) writes producer rows: it takes the tenant schedule-evidence lock
before reading the roster, copies duties from it and re-checks persisted facts on
replay. An exclusion constraint allows at most one current producer row per station
and period, and any roster change archives the station's producer rows in the same
transaction. `minor_duty_ops` keeps its column-granted manual path for lineage-free
rows; restrictive row policies (`manual_rows_only_update/delete`,
`manual_facts_only_insert/update/delete`) stop it changing, archiving, deleting or
re-facting a producer row.

Per-assignment provenance: `minor_duty_assignment_provenance` (shift, employee,
producer evidence row, store, station, venue-local date, source version/digest,
catalog digest; unique per assignment, evidence row, station, venue-local date and
catalog digest, so a shift moved to another date gets that date's own row) and
`minor_duty_assignment_equipment` (per duty/device: `resolved` with the CS-021j
`classification_id`, class, operation, effective period and approval reference,
or `no_record`/`conflict` with no record). Both are forced-RLS, read-only to
`app_ro`/`app_rw`, and written only by
`record_minor_duty_assignment_provenance(shift_id, employee_id)` (EXECUTE:
`app_rw`), which takes the evidence lock before reading the assignment, requires the
producer row's header and facts to equal the roster, and returns the evidence,
station and local date it derived. The migration seeds nothing and refuses to drop a recorded roster,
produced evidence, provenance, or a multi-device duty that the 0050 key cannot hold.

### 4.18 `unscheduled_punch_approvals`

Migration 0059 records one review request per unlinked clock-in. PK `(tenant_id, id)`;
unique `(tenant_id, time_entry_id)`. Columns: `tenant_id UUID`, `id UUID` generated,
`employee_id INT`, `time_entry_id UUID`, `manager_id UUID`, `status TEXT` default pending
(pending/approved/rejected), `created_at TIMESTAMPTZ` default clock timestamp,
`decided_at TIMESTAMPTZ NULL`, and (0062) `decided_by UUID NULL DEFAULT NULL`.
Pending is equivalent to a null decided_at. The designated manager_id is routing metadata,
never evidence of who decided. Nullable decided_by preserves unknown actors for historic decisions.

Constraint `unscheduled_approvals_decided_by_fk`: `(tenant_id, decided_by)` references
`tenant_users(tenant_id, id) ON DELETE RESTRICT`; no cascade or actor backfill. Existing employee
and designated-manager composite FKs remain unchanged. No new index or table is required.
Session projection joins `(tenant_id, employee_id, time_entry_id)` to the exact effective
clock-in; linked work on a mismatched business date has no unlinked approval record.

RLS is enabled and forced. Employees SELECT only their own requests and can INSERT only
`tenant_id, id, employee_id, time_entry_id, manager_id`; all decision fields use defaults.
Managers retain tenant-scoped SELECT. Migration 0062 revokes direct app_rw UPDATE and grants
only EXECUTE on `decide_unscheduled_approval(uuid,text,uuid)` to app_rw, revoking PUBLIC execution.
The SECURITY DEFINER primitive fixes search_path to pg_catalog, checks the active actor's
tenant and owner/manager role, locks the scoped request, and transitions pending once. It writes
decided_by and decided_at together with an append-only audit_log entry in the same transaction.
Retries return the stored row; the gateway returns a scoped 409 with that row for opposite decisions.
Unknown and foreign IDs have the same not-found response. Audit failure rolls back the transition.

Deploy order 0062: pause decision writes during the schema/gateway cutover, upgrade schema,
then deploy the actor-aware gateway and resume writes. Old readers and pending-request producers
remain compatible and never supply decided_by; the retired direct-UPDATE decision writer must
be replaced before decision traffic resumes. Rollback deploys the old writer before downgrade.
Downgrade snapshots all decided rows into append-only audit_log using
`unscheduled_approval.rollback_snapshot` before removing decided_by. It preserves status,
decided_at, punch rows and all existing audit evidence. Re-upgrade leaves the actor column null
for historic rows; retained audit contains any known actor without inventing an identity.
Approval and Disputed labels never change recorded minutes or determine payability.

## 5. Decisions — resolved in migration `0001` (CS-047)
1. **Store shape** — ✅ **split** into `stores` (identity) + `store_hours` (per-day), because ~12 tables FK to a
   store and the flat per-day grid is not unique on `location_id` (§3.3).
2. **School calendar** — ✅ **normalized** `school_calendars` + `school_calendar_days`, so the enrolment FK
   resolves (§3.19).
3. **Surrogate vs natural PKs** — ✅ **natural keys kept**, scoped by `tenant_id` (`rule_id`, `location_id`,
   `product_id`, `transaction_id`); surrogate `UUID` only for `events`/`schedules`/`shifts`/`forecasts`/`rule_eval_log`.
4. **Partition granularity** — ✅ `transactions`/`weather_hourly`/`rule_eval_log` are `PARTITION BY RANGE` with a
   **`DEFAULT` partition** created in `0001`; monthly partitions are added later by a maintenance job (ops/CS-043).
5. **`weather_hourly`/`weather_daily`** — ✅ **denormalized join kept** (the sheet's embedded sales columns), for
   workbook/ETL parity; a derived-aggregate view can be added later if the duplication becomes a problem.

### RLS policy note (hardened in `0001`)
The `tenant_isolation` policy uses `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid` so an
**unset or empty** `app.tenant_id` yields NULL → matches no rows (graceful fail-closed), rather than erroring on
`''::uuid`. Applies to every domain table; `employee_pii` additionally restricts DML to the `secrets_rw` role.

Resolve these in the CS-047 plan, then generate the first Alembic revision from this schema.
