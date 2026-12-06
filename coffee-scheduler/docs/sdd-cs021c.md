# SDD CS-021c — Evaluate minor eligibility by duty and equipment

Story-specific SDD for CS-021c, refining the umbrella criteria **F10.ac15** (the `role_eligibility`
allow-list) and **F19.ac4 / F19.ac5** (promotion discipline). It lives beside `docs/sdd-cs016a.md`
etc.; tests tag the F-level criteria they refine (`spec: F10.ac15`, `spec: F19.ac4`).

Primary sources: [29 CFR §570.33](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.33)
(prohibited) and [29 CFR §570.34](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.34)
(permitted).

## Problem

`compliance/engine.py::_role_eligibility` decides a 14–15-year-old minor's occupation legality from a
**role title** matched against a pipe-separated allow-list. A role title is not proof the employee
performs only permitted duties (evidence-matrix blocker for `FED-MINOR-1415-OCCUPATION`). CS-021c adds a
typed, source-bound **duty/equipment evidence** contract so an explicitly classified job can be permitted
only when **every** duty of the actual assignment is supported by trusted evidence, while the conservative
role-title path remains the behavior whenever that evidence is absent or unusable.

## Scope and non-goals

- **In scope:** a typed duty/equipment evidence contract on the compliance `Snapshot`; an auditable
  duty→classification mapping with CFR citations; `_role_eligibility` extended to consume the evidence;
  **migration `0050`** adding the persisted, tenant-scoped `minor_duty_evidence` / `minor_duty_fact`
  tables (RLS, read-only `app_ro`/`app_rw` grants, a `minor_duty_ops` provisioning role, the evidence
  write-lock trigger); the engine `_read_station_duties` loader on the real `_read_snapshot` path (so the
  solver, publish gate and open-shift claim all consume it through the same `Snapshot`/`judge`/`evaluate`
  path); and the publish/claim proposal carrying the persisted `station_id`.
- **Non-goals (deferred, coordinated):** a **trusted runtime producer** of the facts (the tables are
  provisioned only by `minor_duty_ops`; no producer is wired, so an unprovisioned install reads nothing
  and stays conservative — the [[CS-021h]] `protected_leave` precedent), an **approved real-device
  classification catalog** (the shipped mapping is synthetic), and **solver per-slot duty wiring** (CP-SAT
  slots model stations only as a capacity count with no per-slot station identity, so the solver keeps the
  conservative role-title allow-list). Because both the producer and an approved classification are
  absent, `FED-MINOR-1415-OCCUPATION` **stays `VERIFY`**; the canonical workbook/template verification is
  unchanged.
- **Shared files touched (for Codex coordination):** migration head moves `0047 → 0050` (migration
  inventory); `scripts/ci/observability_boundaries.json` gains the `_read_station_duties` engine read site
  (existing `compliance/engine.py` exemption) and a new `0050` migration exemption block; and
  `test/test_cs078_publish.py::test_migration_round_trip`'s dependent-teardown list gains `0050` (its
  triggers use `0038`'s `lock_schedule_evidence_write()`).

## Contract

```
DutyFact(tenant_id, location_id, station_id, duty_code, device_class|None,
         valid_from, valid_to|None, provenance, archived=False)
StationDutyEvidence(tenant_id, location_id, station_id, duties, complete,
                    valid_from, valid_to|None, provenance, archived=False)
```

- Added to `Snapshot.station_duties: tuple[StationDutyEvidence, ...] = ()` and
  `Proposal.assignment_stations: tuple[str, ...] | None = None` — both appended **last** so positional
  callers cannot shift into them (the `protected_leave` precedent).
- Validity is **half-open** `[valid_from, valid_to)`, compared against the shift's venue-local date.
- The scheduling request, role title and free text **cannot** assert authority: evidence is matched only
  on `(tenant_id, location_id, station_id)` drawn from the authenticated snapshot; a cross-tenant or
  cross-store row is ignored.

## Evidence states (each distinguished, each conservative)

For every station in `assignment_stations`, the engine selects the **active, in-force, complete** evidence:

| State | Detection | Behavior |
| --- | --- | --- |
| **absent** | no row for the station | conservative role-title allow-list |
| **incomplete** | row(s) present, none `complete=True` | conservative role-title allow-list |
| **expired** | `valid_to <= shift_day` | conservative (treated as not in force) |
| **archived** | `archived=True` | conservative |
| **conflicting** | >1 active, in-force, complete row for the station, or duplicate duty codes with differing classification | conservative (never broaden) |
| **complete+trusted** | exactly one active, in-force, complete row | **duty verdict** (authoritative) |

`assignment_stations is None` ⇒ no duty evidence requested ⇒ pure allow-list (backward compatible).

## Duty verdict (when complete+trusted for every station)

Evaluate **every** duty across all assignment stations:
- all duties **PERMITTED** ⇒ `PASS` (the explicitly classified job is permitted, even for a role the
  title allow-list would block — this is the point of the change).
- any duty **RESTRICTED** or **UNKNOWN** ⇒ `FAIL` and binds. An unresolved/ambiguously described device
  (e.g. an "espresso" machine with no resolved operating class) stays **UNKNOWN** and therefore **FAIL** —
  it is never assumed permitted. A role-only or deliberately incomplete record can never broaden.

### Classification mapping (synthetic, illustrative — not an approved encoding)

> **Superseded for devices by [[CS-021j]]** (`docs/sdd-cs021j.md`): the in-code `DEVICES` map below
> was removed. A device now clears only through an approved, in-force record in the
> `minor_equipment_classifications` catalog (migration 0057), which ships empty. The `OPERATIONS`
> vocabulary is unchanged.

Keyed by resolved `device_class` when present, else `duty_code`; an unrecognized key ⇒ UNKNOWN.

- **PERMITTED:** `cashiering` §570.34(d), `price_marking` §570.34(e), `bagging_carryout` §570.34(f),
  `automatic_coffee_machine` / `coffee_grinder_automatic` §570.34(i).
- **RESTRICTED:** `power_food_grinder` §570.33(e), `commercial_mixer` §570.33(e),
  `baking_cooking` §570.33(c).

§570.34(i) permits "coffee grinders, automatic coffee machines"; §570.33(e) prohibits power-driven food
grinders — the two are in tension for espresso/coffee equipment, which is why a device must carry a
**resolved operating class** before it is cleared, and why the rule is not promoted on this mapping.

## Runtime reach and cost

Evidence lives on the `Snapshot`, which the solver (`legality_from_compliance`), the publish gate
(`api/schedule_publish.py`) and the open-shift claim path load once per `(tenant, employer, employee)`.
Repeated assignments at the same station reuse the in-memory snapshot — **no per-candidate N+1**. The
solver consumes `evaluation.hard_failures`; the publish gate consumes `result.binding` — a duty `FAIL`
binds through both unchanged. Denial reasons name the `rule_id`, the offending `duty_code` and its CFR
citation, with **no** other employee data.

## Verification status

`FED-MINOR-1415-OCCUPATION` **stays `VERIFY`**. The engine now evaluates duty evidence correctly, but
there is no approved real-device classification and no trusted runtime producer of the facts; promotion
awaits both. Tests assert the status is unchanged (`spec: F19.ac4`).

## BUG-094 hardening (precedence & operation/device validation)

Codex review found four ways inconsistent evidence could wrongly permit a restricted minor
assignment. The fixes:

- **Narrow canonical boundary.** Only `MINOR_OCCUPATION_RULE_ID` (`FED-MINOR-1415-OCCUPATION`) consults
  duty evidence; every other `role_eligibility` rule keeps its pure allow-list, so trusted evidence can
  never override a separate policy's role list.
- **Operation AND device validated.** `classify_duty` looks up the operation (`duty_code`) and the
  device (`device_class`, when present) independently; BOTH must be PERMITTED. A permitted device label
  never rescues a restricted/unknown operation, and vice versa.
- **Denial-preserving precedence** (`_minor_duty_verdict`): a known restricted/unknown duty in ANY
  matched row at ANY station FAILs and binds — retained even when another station is missing, empty or
  conflicting (a conflict returns all rows, so a denial in either is still honored). Eligibility
  broadens to PASS only for a complete, consistent, non-empty, fully-permitted assignment (every station
  has exactly one matched row with at least one duty, all permitted). Otherwise it defers to the
  conservative allow-list — which can never erase a denial, because a denial already returned first. An
  empty complete record no longer grants a blocked role.

Legacy role fallback is preserved for wholly-absent evidence but is never used to erase a known
restricted/unknown fact. Canonical verification is unchanged (rule stays VERIFY).

## BUG-095 hardening (typed operation/device vocabularies; incomplete negatives)

A second Codex review found three further holes. The fixes:

- **Separate typed vocabularies.** `DUTY_CLASSIFICATION` is split into `OPERATIONS` (`duty_code` →
  verdict, citation, `requires_device`) and `DEVICES` (`device_class` → verdict, citation, the
  operation it was reviewed for). `classify_duty` looks each field up only in its own map, so a device
  identifier in the operation field (e.g. `automatic_coffee_machine` as a `duty_code`) is an unknown
  operation and authorizes nothing, and a device alone never authorizes an operation.
- **Equipment operations require a compatible reviewed device.** A permitted operation flagged
  `requires_device` (e.g. `operate_coffee_equipment`) is UNKNOWN (denied) without a `device_class`, with
  an unknown/restricted device, or with a device reviewed for a different operation. A permitted
  non-equipment operation must carry no device (a device there is an incompatible field).
- **Active incomplete negatives bind.** `_active_evidence` drops the `complete` filter: every active,
  in-force, non-archived scoped row (complete OR incomplete) is scanned for a known restricted/unknown
  duty, so an incomplete record documenting a restriction still FAILs. Broadening still requires each
  station to have exactly one row that is **complete**, non-empty and fully permitted — partial,
  incomplete or conflicting evidence never expands the role fallback.

## BUG-096 hardening (evidence bound to the station's canonical store)

A Codex PostgreSQL review of the candidate found that duty evidence trusted a **self-reported**
store. `minor_duty_evidence` carried two *independent* foreign keys — `(tenant_id, station_id) →
stations` and `(tenant_id, location_id) → stores` — so a row could name a station physically at store
18 while claiming `location_id = 17`: both FKs accepted it. A draft shift at store 17 that referenced
the store-18 station then matched that row (the engine matched evidence on the row's own
`location_id`), and publication preflight flipped from deny to allow. The fixes, matching the SDD's
stated intent that evidence is scoped to the *authenticated* store:

- **Composite canonical FK (migration `0050`).** `stations` gains a unique key on
  `(tenant_id, station_id, location_id)` (a superset of its PK, so no row can violate it), and
  `minor_duty_evidence` replaces its station-only FK with
  `(tenant_id, station_id, location_id) → stations`. Both referencing columns are `NOT NULL`, so the
  composite FK rejects any evidence whose `(tenant, station, store)` triple is not a real station at
  that exact store — closing the wrong-store, nonexistent, and archived-into-another-store
  provisioning paths at the authorized `minor_duty_ops` role. A station with no store
  (`location_id IS NULL`) cannot anchor evidence at all.
- **Fail-closed runtime for unsupported station references.** The `Snapshot` carries the canonical
  `station_id → location_id` map (`_read_station_locations`, read from `stations` on the real
  `_read_snapshot` path). `_minor_duty_verdict` denies and binds when any `assignment_stations` entry
  is absent from that map or maps to a *different* store than the proposal's — a cross-store or
  nonexistent reference cannot have its duties verified, so the occupation rule fails closed rather
  than consulting a self-reported evidence row or deferring to the role-title allow-list. The solver,
  publish gate and claim re-read all consume the same canonical map; the shift's free-text
  `station_id` (unconstrained by the schema) can no longer broaden eligibility. The guard is inert
  only when no canonical map is loaded (pure-unit snapshots), so legitimate same-store assignments and
  the BUG-094/095 behavior are unchanged.

## Tests

- `test/test_cs021c_minor_duty.py` (offline, red-first): age/legal scope, occupation (cashier-only vs
  mixed, sourced device types, unknown/ambiguous device, restricted prep, multi-station), evidence
  (absent/incomplete/expired/archived/conflicting, cross-tenant and cross-store isolation, unreadable
  rule config), the classification mapping, and the stays-`VERIFY` discipline.
- `test/test_cs021c_minor_duty.py` also covers BUG-094: restricted station + missing station retains the
  denial, empty complete record does not grant a blocked role, restricted/unknown operation with a
  permitted device label fails, conflicting records retain a known denial, and a custom role rule keeps
  its allow-list.
- `test/test_cs021c_minor_duty_db.py` (disposable PostgreSQL): the real `load_scoped_snapshot` read path
  on the `0050` tables (permitted/restricted/ambiguous/expired/incomplete/absent, `app_rw` write refused,
  RLS isolation); the real CP-SAT candidate path via `legality_from_compliance`
  (positive/negative/different-station); and a synthetic **non-NYC** tenant whose real **publication**
  (`preflight`) and **claim** (`_check` with `changed_assignment`) re-read the persisted duty evidence —
  a restricted duty denies and replacing it with permitted evidence clears, proving authority is re-read
  each check, with no NYC supervision-coverage dependency.
- `test/test_cs021c_minor_duty.py` also covers BUG-096 (red-first): a wrong-store evidence row cannot
  broaden, a nonexistent station reference fails closed even for a title-permitted role, and a
  legitimate same-store assignment still broadens under the canonical map.
- `test/test_cs021c_minor_duty_db.py` also covers BUG-096 on disposable PostgreSQL (red-first): the
  authorized `minor_duty_ops` role cannot provision a wrong-store evidence row (the composite FK
  rejects it), the real publication `preflight` stays denied for a minor on a store-18 station
  referenced by a store-17 shift, and a legitimate same-store Barista positive still passes.
- Regression: `test/test_cs078_publish.py::test_migration_round_trip` extended for `0050`; the full
  migrated+seeded DB suite and the dedicated migration round-trip suite.
