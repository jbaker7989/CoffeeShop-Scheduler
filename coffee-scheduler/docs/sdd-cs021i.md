# SDD CS-021i — Trusted producer of minor duty/equipment evidence

Story-specific SDD for [[CS-021i]], split from [[CS-021c]] and partnered with [[CS-021j]]. CS-021c
made the `FED-MINOR-1415-OCCUPATION` judge read station duty/equipment evidence from the migration
0050 tables, and CS-021j made devices clear only through an approved catalog. Nothing populated the
evidence at runtime. This story adds the trusted producer. The rule **stays `VERIFY`** (F19.ac4):
the code path is complete, but no canonical roster is recorded and no catalog record is approved.

## Problem

The roster stores role titles only. No canonical record said which duties and equipment a station
involves, and the only writer of `minor_duty_evidence` was a manual provisioning role. A Register
title cannot show that a shift involves cashiering only, and a request cannot be trusted to say so.

## Scope and non-goals

- **In scope:** a canonical, effective-dated station duty roster (migration `0058`); producer lineage
  on the 0050 evidence table; several devices per duty; a trusted database write function serialized
  with every source writer; stale-evidence invalidation; manual-writer protection of producer rows;
  per-assignment and catalog-record provenance; the Python producer `api/duty_evidence.py`; refresh
  before every draft-edit, publication and claim check, with known-but-unevaluated sources failing
  closed; an assignment-level judge entry point; observability.
- **Non-goals:** solver per-slot wiring ([[CS-021k]]); catalog records or approvals ([[CS-021j]]);
  any roster data (the migration seeds none, and no record is invented); promotion of the rule.

## Canonical source (migration `0058`)

```
station_duty_roster_versions(tenant_id, location_id, station_id, source_version, complete,
                             valid_from, valid_to|None, source_reference)
station_duty_roster_lines(tenant_id, station_id, source_version, duty_code, equipment_key|None)
minor_duty_assignment_provenance(tenant_id, provenance_id, shift_id, employee_id, evidence_id,
                                 location_id, station_id, local_date, source_version, source_digest,
                                 catalog_digest, recorded_at)
minor_duty_assignment_equipment(tenant_id, provenance_id, duty_code, equipment_key, catalog_status,
                                classification_id|None, classification, operation_code,
                                catalog_effective_from, catalog_effective_to, approval_reference)
```

- A version is bound to the station's canonical store by composite FK to
  `stations (tenant_id, station_id, location_id)` (the BUG-096 pattern), so a source cannot place a
  station at another store.
- Validity is half-open `[valid_from, valid_to)`. A GiST exclusion forbids overlapping versions for
  one station. Dates are limited to years 1–9999 (the CS-021j convention).
- One line per `(version, duty_code, equipment_key)` (`UNIQUE NULLS NOT DISTINCT`), so one duty can
  reference several devices (for example an espresso machine and a grinder for
  `operate_coffee_equipment`); NULL means the duty uses no device. Codes use the CS-021j key form
  (`^[a-z0-9]+(_[a-z0-9]+)*$`). `minor_duty_fact` is re-keyed the same way
  (`minor_duty_fact_key UNIQUE NULLS NOT DISTINCT (tenant, evidence, duty_code, device_class)`); the
  engine already judges every fact separately, so each device must be permitted on its own.
- Forced RLS by tenant. `app_ro` and `app_rw` read only. Only `station_duty_roster_ops` writes: it
  inserts versions and lines, deletes lines and updates only a version's `valid_to`. The roster
  tables use the schedule-evidence write lock.

## Evidence lineage and the trusted write

- `minor_duty_evidence` gains `source_version` and `source_digest` (both or neither). A row with
  lineage is a **producer row**; rows without it are the CS-021c manual provisioning path, unchanged.
- `minor_duty_ops` keeps its documented manual path for lineage-free rows, still tenant-scoped, but
  loses the right to set lineage columns (column-level grants). Restrictive row policies scoped to
  `minor_duty_ops` (`manual_rows_only_update/delete` on `minor_duty_evidence`,
  `manual_facts_only_insert/update/delete` on `minor_duty_fact`) stop it updating, archiving,
  un-archiving, deleting, or adding/changing/removing facts of any producer row: such statements match
  no producer row, and a fact insert for one is refused (`42501`). Nobody but the write function can
  create or change a producer row.
- `refresh_minor_duty_evidence(station, version, digest)` is `SECURITY DEFINER`, executable only by
  `app_rw`. It takes the tenant from `app_current_tenant()` and refuses a caller that is not in `READ
  COMMITTED` (`0A000`): a snapshot taken before the lock could otherwise materialize a source that a
  writer replaced in between. It then **takes the tenant schedule-evidence lock first**, the same lock
  every roster, catalog and evidence writer takes in its `BEFORE` write trigger, and only then loads
  the version for a live station, recomputes the digest from the canonical lines and refuses a
  different one (`40001`). Every later read sees the same committed source, which cannot change until
  the transaction ends. If a current producer row has the same version and digest **and** its header
  and facts still equal the canonical source, it returns `unchanged`; a tampered row is archived and
  re-materialized. Otherwise it archives overlapping current producer rows for the station and inserts
  the new row and its facts, copied from the canonical lines, and returns `created`. It accepts no
  duty content. The Python producer also takes the lock before its own source read, so the duties it
  reports are the ones materialized.
- Exclusion constraint `minor_duty_evidence_one_current`: no two current (non-archived) producer rows
  for one station may have overlapping validity. A concurrent or replayed refresh therefore cannot
  leave contradictory evidence even under `REPEATABLE READ`.
- Trigger `station_duty_roster_invalidate`: any insert, update or delete on the roster archives the
  station's current producer rows in the same transaction, so stale evidence never outlives a change.
- Digest: SHA-256 of `v{version}|{complete|incomplete}|{valid_from}|{valid_to or ''}` followed by one
  `duty_code|equipment_key` line per (duty, device) in byte order (no device first). Python
  (`source_digest`) and SQL (`station_duty_roster_digest`) compute the same value.

## Assignment and catalog provenance

`record_minor_duty_assignment_provenance(shift_id, employee_id)` is `SECURITY DEFINER`, executable only
by `app_rw`, `READ COMMITTED` only, and takes the same lock first. From the canonical assignment row it
derives the store, station and venue-local date; finds the in-force source version and recomputes its
digest; and requires a current producer row for exactly that version and digest whose header columns
AND facts still equal the roster (otherwise `40001`, so provenance can never point at stale or drifted
evidence). For every device of that row it records the CS-021j
record in force on the assignment date (`minor_duty_catalog_resolution`): exactly one record →
`resolved` with its `classification_id`, class, operation, effective period and approval reference;
none → `no_record`; several → `conflict` with no record chosen. A `catalog_digest` over that resolution
makes the call idempotent per `(assignment, evidence row, station, venue-local date, catalog state)`
(also the table's unique key): a replay returns `unchanged`; a catalog change, or a persisted shift moved
to another local date under the same source version, records (or reuses) the provenance row of that
exact date, never the previous date's. The function returns `(provenance_id, outcome, evidence_id,
station_id, local_date)` as IT derived them under the lock, and every caller checks them against what it
judged (below). An absent assignment, a station-less assignment or a station with no source returns
`assignment_absent`, `no_station` or `no_source` and writes nothing. Provenance is audit only: the engine still decides on the evidence and the catalog
(`classify_duty`), and `classification_id` has no FK so the CS-021j migration keeps its own round
trip (catalog records are append-only).

Provenance is recorded by `refresh_assignment_evidence`, by the lifecycle check for every **persisted**
assignment at a sourced station (so every `publish` records it for the whole schedule), and by
`open_shift_claims._confirm` right after the claimed assignment row is inserted; a claim whose evidence
changed since the judgement is refused (`409 compliance_unavailable`). A draft edit's not-yet-written
row is judged but recorded when the draft is published.

**Schema compatibility (0057).** When the code runs against a database still at 0057, neither the
provenance function nor the roster tables exist, so no canonical source can exist. Only then does
`record_assignment_provenance` return `schema_absent` and claim confirmation proceed (the role-title
fallback is the 0057 behavior). If the function is missing while the roster exists, or the probe itself
fails, the error stays `schema_unavailable` and the claim is refused: a known source is never skipped.

**Lock order.** Every PostgreSQL writer of `shifts`, `shift_assignments`, `employees` and `stations`
(0038), of the roster (0058), the catalog (0057) and the evidence takes the tenant schedule-evidence
advisory lock in its `BEFORE` row trigger, i.e. after PostgreSQL has already locked the row it changes.
A refresh therefore takes the advisory lock FIRST and never takes a row lock after it (that would
invert the writers' order and deadlock). `refresh_assignment_evidence` locks before it reads the
assignment, so a concurrent station or date move either committed before the lock (and is read) or
waits until the refresh's transaction ends. It then re-reads the assignment and requires the provenance
function's `(evidence_id, station_id, local_date)` to equal the refreshed evidence, station and date;
any disagreement (for example a tenant time-zone change, which is not lock-guarded) is
`source_changed` with nothing kept. The lifecycle gate likewise refuses provenance whose station or date
differs from the row it judged (`source_changed`, so that assignment FAILs).

## Producer (`api/duty_evidence.py`)

1. **Request boundary.** `refresh_assignment_evidence(conn, request)` accepts a mapping with exactly
   `assignment_id = "<shift uuid>:<employee id>"`. Any other key (duties, equipment, tenant, employee,
   station, source, classification, completeness, approval) raises `ForgedClaimRejected` before any
   database access. The identifier is parsed by `api.schedule_edit_request.canonical_assignment_id`,
   the draft-edit route's own parser: lowercase canonical UUID and a canonical signed int32 employee
   id (negative ids included, as in the database). Uppercase, braced or hex UUID aliases, zero-padded,
   `+`-signed or `-0` ids, out-of-range ids and oversized digit strings are typed rejections, never
   coerced and never an untyped `ValueError`.
2. **Scope.** The connection must be in a transaction as `app_rw` with `app.tenant_id` set; otherwise
   `DutyEvidenceUnavailable("unscoped_session")`. The tenant is never a parameter. The session check,
   the assignment lookup, the station refresh and the provenance write run in **one savepoint** under
   the typed failure mapping, so a statement timeout, missing schema or lost connection during the
   early assignment read is a typed, logged failure and the caller's transaction stays usable.
3. **Canonical facts.** The assignment row (shift, assignment, employee and tenant joined, none soft
   deleted) gives the employee, store, station and venue-local date. An invisible assignment (absent,
   deleted or another tenant's) raises `AssignmentNotFound`. No station → `no_station`.
4. **Source.** The station must be a live station of the assignment's store, else
   `unsupported_station` (nothing written; the judge already fails closed on such a station). No
   version in force → `no_source` (nothing written).
5. **Resolution.** Every duty is classified by `engine.classify_duty`, and every equipment key is
   resolved through the CS-021j catalog on the assignment date. The typed result lists each duty's
   verdict, citation and catalog status/reason. Restricted, unknown or incompatible equipment is
   still persisted faithfully, so it binds at judge time rather than letting the role fallback apply.
6. **Write.** The function above, then the provenance function, inside the same savepoint, after the
   evidence lock that was taken before step 3 (see *Lock order*). The assignment is re-read and the
   provenance's evidence/station/date must match the refresh.

The result is `DutyEvidenceRefresh(status, location_id, station_id, local_date, source_version,
source_digest, valid_from, valid_to, complete, duties, evidence_id, outcome, shift_id, employee_id,
provenance_id)`.
`judge_assignment(conn, request)` refreshes and then evaluates the assignment through the real
`load_scoped_snapshot`/`evaluate` path, returning the refresh, any error, the minor-occupation result
and the full evaluation.

## Lifecycle

`api.schedule_publish._check` calls `refresh_for_assignments` before judging and passes its
`DutyEvidenceGate.unevaluated` map and `known` set to `check_assignments`, which set
`Snapshot.unevaluated_duty` and `Snapshot.known_duty_source`.
`_check` serves draft edits (`api/schedule_edit.edit_assignment`), publication `preflight`/`publish`,
and open-shift claims, so every path that judges an assignment first makes its station evidence
current or learns that it is not.

**Known versus absent source.** For every station/date of the rows the gate (a) refreshes the station
once per in-force version when the session is `app_rw` (nothing is written as read-only `app_ro`), then
(b) reads the persisted state in a savepoint: is the roster schema provisioned, is a live source
version in force, and is there exactly one current producer row for that version and digest whose
header columns (store, completeness, validity) AND facts equal the roster lines? The fact comparison
runs in read-only `app_ro` too, so out-of-band fact drift is never "current".

| State | Judge behavior |
| --- | --- |
| roster schema not provisioned, or no source version in force | **truly absent**: the existing `Register`-only fallback may apply |
| source in force, evidence current, complete, non-empty and every duty/device permitted | **PASS** on the evidence (provenance recorded for persisted assignments) |
| source in force, evidence current, but incomplete, empty (no duty lines) or conflicting with another active row | **FAIL** (a recorded restriction is cited first); never the title fallback |
| source in force, refresh failed (`resolver_failed`, `timeout`, `schema_unavailable` for the write function, `source_changed`, `source_conflict`, `database_error`) | **FAIL** with the typed reason; no title fallback |
| source in force, evidence not current (read-only preflight before materialization, or persisted facts/header drifted from the source) | **FAIL** `evidence_not_current` |
| state unreadable (timeout or other error while checking) | **FAIL** with that reason; never treated as absent |
| provenance write failed, or named another station/date, for a persisted assignment | **FAIL** for that assignment |

The engine applies this in `_minor_duty_verdict` right after the canonical-station guard: an assignment
listed in `unevaluated_duty` FAILs `FED-MINOR-1415-OCCUPATION` with a reason naming the typed cause.
Then the evidence is judged: a restricted or unknown duty FAILs with its citation; complete, consistent,
non-empty, permitted evidence PASSes; otherwise an assignment listed in `known_duty_source` FAILs ("a
known duty source never falls back to the role title"). Only an assignment in neither set reaches the
`Register`-only allow-list. Both are produced only by the trusted gate, never from a request. Refresh failures are returned in
`DutyEvidenceGate.outcomes`, logged and traced; none is discarded and none raises into the judge.

The HTTP publication check (`check_schedule_publication`) runs as read-only `app_ro` in `REPEATABLE
READ`. It writes nothing, but it judges the same known/absent table, so it never reports
`can_publish=True` for a known source that is not current. It can be *more* conservative than
`publish` (which refreshes as `app_rw` first) until a draft edit, publication or assignment refresh has
materialized the evidence; it is never less conservative. A roster change archives evidence
immediately (trigger), and the next check re-produces it. Catalog changes need no re-production: the
engine resolves the catalog at judge time, and provenance records a new catalog digest.

## Failure handling

All failures raise `DutyEvidenceUnavailable(reason)` from a rolled-back savepoint, so the caller's
transaction stays usable and the previous trusted evidence is unchanged:

| Reason | Cause |
| --- | --- |
| `unscoped_session` | not an `app_rw` tenant transaction |
| `schema_unavailable` | roster table, write function or column missing (migration not applied) |
| `timeout` | `statement_timeout` / `lock_timeout` (including during the assignment lookup) |
| `resolver_failed` | the catalog resolution raised |
| `source_changed` | the canonical source changed between read and write, or provenance found evidence not current |
| `source_conflict` | more than one version in force (cannot happen with the exclusion) |
| `database_error` | any other database error (including `0A000` from a non-`READ COMMITTED` caller), or an unreadable tenant timezone |

Every outcome is added as an event (attributes `outcome`, `reason`) on the caller's active
OpenTelemetry span, following the trace-only CS-041 convention, and logged on `coffee.duty_evidence` as `minor_duty_evidence.refresh` (INFO) or
`minor_duty_evidence.refresh_failed` (WARNING). Events carry no duty, employee or tenant data.

Conservative judging: only a truly absent source keeps the `Register`-only allow-list; a known source
that is unevaluated, stale, drifted, conflicting, incomplete or empty FAILs; a recorded restriction or
unknown device denies.

## Acceptance criteria

- **F19.ac37** — The producer derives an assignment's duty evidence only from the canonical, tenant-scoped station duty roster version in force on the assignment's venue-local date; tenant comes from the session and employee, store and station from the canonical assignment row; a missing source, missing station or a station not at the assignment's store writes nothing.
- **F19.ac38** — A request carrying anything other than the canonical assignment identifier (duty, equipment, tenant, employee, station, source, classification or completeness claims) is rejected before any database access, and the database write function accepts no duty content and refuses a digest that does not match the canonical source.
- **F19.ac39** — Every equipment key is resolved through the CS-021j catalog on the assignment date and reported per duty; restricted, unknown or incompatible equipment is persisted and denies at judge time; a mixed cashier/equipment assignment is judged on its actual duty set.
- **F19.ac40** — A refresh is atomic and idempotent: a replay returns `unchanged` with the same evidence, a new source version archives the old row and creates one current row, and concurrent refreshes leave exactly one current producer row (enforced by an exclusion constraint).
- **F19.ac41** — A change to the canonical roster archives the station's current producer evidence in the same transaction; a failed refresh (schema unavailable, timeout, resolver failure, changed source) writes nothing, keeps the previous trusted evidence, raises a typed reason and is logged and recorded as a span event.
- **F19.ac42** — Draft edits, publication checks and claim checks refresh evidence for every assignment station before judging; a refresh failure never raises into the judge, which stays conservative.
- **F19.ac43** — With the real `app_rw` role, one tenant cannot read, write or influence another tenant's roster or evidence; only `station_duty_roster_ops` writes the roster, only the write function writes producer lineage, and `app_rw`, `app_ro` and `minor_duty_ops` cannot write either directly.
- **F19.ac44** — Migration 0058 seeds no roster or evidence, refuses to downgrade while a roster version or producer row exists, round-trips cleanly when empty, and `FED-MINOR-1415-OCCUPATION` stays `VERIFY`.
- **F19.ac45** — A truly absent canonical source (roster schema not provisioned or no version in force) keeps the `Register`-only fallback; a known source never does. A known source whose refresh fails (resolver, timeout, missing write function, changed source, conflict), whose producer evidence is not current, or whose persisted header or facts drifted from the roster FAILs the minor-occupation rule with the typed reason; a known, current source that is incomplete or empty FAILs unless its evidence is complete, non-empty and fully permitted (a recorded restriction is still cited). Assignment judgement, draft edit (422), publish (409), the claim check and read-only `app_ro` preflight (`can_publish=False`, nothing written) agree, verified with real roles for incomplete, complete-empty and incomplete-empty `Register` rosters and an out-of-band fact drift. Refresh failures are returned to the judge, not discarded.
- **F19.ac46** — The write and provenance functions take the shared schedule-evidence lock before reading the source (roster writers take it in their `BEFORE` triggers), refuse callers outside `READ COMMITTED`, and materialize one consistent committed source: a source edit that commits while a refresh waits yields either `source_changed` with nothing current or a row whose validity, digest and facts all belong to the new source (deterministic real-PostgreSQL race tests, both through the producer and through the SQL function alone). The assignment refresh takes the same lock BEFORE reading the assignment (never a row lock after it, matching the shift/assignment/employee/station write triggers), re-reads it, and requires the provenance's evidence, station and date to equal the refreshed ones, so a concurrent `app_rw` station move between two live stations yields evidence and provenance for one station and source (deterministic real-PostgreSQL race).
- **F19.ac47** — `minor_duty_ops` cannot update, archive, delete or change the facts of a producer row, nor add facts to one (restrictive PostgreSQL row policies, verified on persisted rows); its documented manual path for lineage-free rows still inserts, updates and deletes within its tenant; and an idempotent replay re-checks persisted facts and re-materializes a tampered row.
- **F19.ac48** — The assignment identifier is parsed by the draft-edit route's canonical parser (canonical lowercase UUID, canonical signed int32 employee id including negatives; aliases, padding and oversized input are typed rejections); the session check and assignment lookup run inside the savepoint and typed failure mapping, so a statement timeout there is a typed, observable failure that leaves the caller's transaction usable.
- **F19.ac49** — Per-assignment provenance persists tenant, shift/assignment, employee, producer evidence row, station, venue-local date, source version and digest, and for every device the exact CS-021j record in force (`resolved`/`no_record`/`conflict`), idempotently per evidence row, station, exact venue-local date and catalog state (a persisted same-version date change records or reuses the provenance of that exact date, never the previous one); it is recorded on assignment refresh, on publication for every persisted assignment and on claim confirmation. A duty may reference several devices in both the roster and the evidence, and each device is judged.

- **F19.ac50** — On a database still at migration 0057 (no provenance function and no roster tables, so no canonical source can exist), a permitted station-less claim confirms through the pooled gateway exactly as on 0058; a partially provisioned schema or a failed probe stays fail closed (`409`).

## Tests

- `test/test_cs021i_duty_producer.py` (offline, scripted connection): request boundary and forged
  fields, session scope, canonical derivation, typed classification, digest contract, failure
  mapping and observability, lifecycle dedupe/containment, and `_check` ordering.
- `test/test_cs021i_duty_producer_db.py` (disposable PostgreSQL, real `app_rw`): register-only and
  mixed duties end to end, permitted/restricted/unknown equipment, missing/incomplete sources, stale
  invalidation, version change, replay, four concurrent refreshes, the exclusion constraint, forged
  requests and digests, role privileges, cross-tenant isolation, canonical-store binding, resolver
  failure, lock timeout, missing write function, preflight and claim lifecycle, VERIFY status and the
  migration round trip.
- Revalidation regressions (failing first, then fixed): known-source resolver failure through judge,
  publish and draft edit; read-only `app_ro` preflight before and after materialization and with an
  absent source; unprovisioned roster schema; the Codex source-edit race through the producer and
  through the SQL function alone; `READ COMMITTED` refusal; manual-writer UPDATE/DELETE/fact probes on
  persisted producer rows and `pg_policies`; tampered-fact replay; assignment-read statement timeout;
  identifier aliases, signed int32 and 5,000-digit input; provenance (assignment, catalog record,
  unknown device, publication, claim confirmation); multiple devices per duty.
- Second revalidation regressions (Codex 97d0, failing first, then fixed): incomplete, complete-empty
  and incomplete-empty known `Register` rosters through judge, `app_ro` preflight, publish, draft edit
  and the claim check; a restriction in an incomplete roster still cited; the two-station assignment
  move race (`app_rw` shift update holding the evidence lock); a persisted same-version date change and
  its replay; `app_ro` preflight fact drift with nothing written; and the destructive, opt-in
  `test/test_cs021i_claim_compat_db.py` (real 0058 downgrade to 0057 and back, claim confirmation
  through PgBouncer on both; `CS021I_DESTRUCTIVE_SCHEMA_TESTS=1`, disposable database only).
- Shared registries: `test/test_isolation_gate.py` (+4 tenant tables) and
  `test/test_cs078_publish.py::test_migration_round_trip` (+0058 dependent).

## Remaining gaps

- No canonical roster is recorded for any tenant; an operator must record station duty versions
  (with a source reference) before evidence is produced. Until then every install keeps the
  `Register`-only fallback.
- No equipment classification is approved (CS-021j), so every equipment duty denies.
- The CP-SAT solver still uses the role-title path ([[CS-021k]]).
- Read-only preflight cannot materialize evidence, so before the first refresh of a known source it
  reports a blocking `evidence_not_current` issue that `publish` (which refreshes) may clear. This is
  deliberately more conservative, never less.
- A draft edit records provenance for its new row only when the draft is published (the row does not
  exist when it is judged); claims record it right after the insert.
- Promotion of `FED-MINOR-1415-OCCUPATION` remains a separate evidence-matrix decision.
