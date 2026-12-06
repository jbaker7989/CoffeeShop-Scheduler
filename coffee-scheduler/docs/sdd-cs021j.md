# SDD CS-021j — Approved, effective-dated equipment classification catalog

Story-specific SDD for [[CS-021j]], split from [[CS-021c]]. It replaces the synthetic in-code
`DEVICES` map with a persisted, tenant-scoped, effective-dated catalog whose records carry legal
provenance and an approval reference. `FED-MINOR-1415-OCCUPATION` **stays `VERIFY`** (F19.ac4): this
story ships the catalog contract and seeds **no** classifications, because no approval record for any
real device exists yet. Activation also needs the trusted duty producer ([[CS-021i]]).

Primary sources: [29 CFR §570.34](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.34)
(permitted occupations; §570.34(i) names "coffee grinders, automatic coffee machines"),
[29 CFR §570.33](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.33)
(prohibited occupations; §570.33(e) power-driven machinery incl. food grinders, food processors and
food mixers), and the [US DOL restaurant fact sheet 2A](https://www.dol.gov/agencies/whd/fact-sheets/2a-child-labor-restaurants).
These name equipment **categories**. Deciding that a particular device key belongs to a category is a
legal judgment that needs a recorded approval; the regulation text alone is not that approval.

## Problem

`compliance/engine.py` cleared `automatic_coffee_machine` and `coffee_grinder_automatic` through a
hard-coded, synthetic `DEVICES` map with no source record, approval or validity period. The map had
no history, so it could not show which classification governed a past shift.

## Contract

```
EquipmentClassification(tenant_id, classification_id, equipment_key, operation_code,
                        classification ∈ {PERMITTED, RESTRICTED}, cfr_citation, source_url,
                        approval_reference, approved_on, effective_from, effective_to|None)
resolve_equipment(catalog, raw_key, on_date) -> EquipmentResolution(status, reason, record|None)
```

- **Key normalization** (`normalize_equipment_key`): strip surrounding ASCII whitespace and fold ASCII
  case. Nothing else. Any non-ASCII character makes the key malformed *before* case folding, because
  Unicode lowering folds compatibility characters into ASCII (U+212A KELVIN SIGN `K` lowers to `k`).
  The result must match `^[a-z0-9]+(_[a-z0-9]+)*$` (≤ 64 chars); hyphens, spaces, dots, aliases and
  non-ASCII letters are not rewritten and make the key malformed.
- **Validity** is half-open `[effective_from, effective_to)`, compared with the shift's venue-local date.
- **Record validity** (checked in Python independently of the database constraints, D3): the row is an
  `EquipmentClassification` with non-empty string ids; a key and operation code that are strings already
  in normalized form (`None` or any other type is malformed); class in
  `{PERMITTED, RESTRICTED}`; citation exactly `29 CFR 570.34(i)` for PERMITTED and `29 CFR 570.33(e)`
  for RESTRICTED — the equipment-specific paragraphs reviewed for this story, so a broad unrelated
  exception such as §570.34(a) office work cannot clear a device; a source URL that fully matches the
  one rule shared with the migration's `minor_equipment_source_url_wellformed` CHECK —
  `^https://(www\.ecfr\.gov|www\.dol\.gov|www\.federalregister\.gov)/[!-~]*$`, i.e. lowercase
  `https`, an allow-listed host with no userinfo or port, then a `/` path of printable, non-space ASCII,
  so any control character (C0 including tab/CR/LF, DEL, C1) or space makes it malformed (`urlsplit`
  alone is not used, because it strips leading C0 controls and embedded tab/CR/LF); approval reference of 1–120 printable ASCII
  characters with no surrounding whitespace (whitespace-only values of any kind are rejected); dates are
  exact `date` values (not `datetime` or strings) and `effective_to > effective_from`. Validation never
  raises: a row of the wrong type, with wrongly typed fields or with unreadable dates is `malformed_record`.
- **Resolution** for one key on one date returns `APPROVED` with the record only when exactly one
  well-formed record for that key is in force and no record for that key is malformed. A row whose
  key cannot be read (not a record, or a non-canonical key) might describe any key, so it fails every
  lookup closed as `malformed_record`; so does a catalog that is not iterable. A shift date that is not
  an exact `date` resolves `not_in_force`. Every other
  case returns `UNKNOWN` with a reason: `malformed_key`, `unknown_key`, `malformed_record`,
  `not_in_force` (expired or future-only) or `conflicting`.
- **Engine use.** `classify_duty(duty, catalog, on)` validates the operation against the existing
  `OPERATIONS` vocabulary (unchanged) and resolves the device only through the catalog. An `UNKNOWN`
  resolution is `UNKNOWN` (deny). An approved `RESTRICTED` device denies with its §570.33 citation. An
  approved `PERMITTED` device clears only the `operation_code` it was approved for. The catalog is
  evidence about a device, not approval of a duty or an employee.
- **Authority.** `Snapshot.equipment_catalog` (appended last, default empty) is filled only by
  `_read_equipment_catalog` from the RLS-scoped table. `Proposal`, duty evidence and request payloads
  have no classification, source or approval field. An empty catalog means every device is `UNKNOWN`.

## Storage (migration `0057`)

`public.minor_equipment_classifications`, tenant-scoped with forced RLS, keyed by
`(tenant_id, classification_id)`. Checks mirror the record-validity rules above: the citation must
equal `29 CFR 570.34(i)` (PERMITTED) or `29 CFR 570.33(e)` (RESTRICTED); the approval reference must
match `^[!-~]([ -~]{0,118}[!-~])?$` (`btrim` alone trims only spaces and would admit a tab- or
newline-only value); and `approved_on`, `effective_from` and `effective_to` must lie in
`0001-01-01..9999-12-31`, the range Python's `date` can load, so an out-of-range date such as year
10000 is refused at write time instead of raising `DataError` when the snapshot is read. Adding
another paragraph is a reviewed change to both `CITATIONS` and the CHECK constraint. A GiST exclusion
constraint rejects two records for the same `(tenant_id, equipment_key)` whose
`daterange(effective_from, effective_to, '[)')` overlap. `app_ro` and `app_rw` may only `SELECT`.
A dedicated `equipment_catalog_ops` role may `INSERT` and may `UPDATE` only `effective_to`. A trigger
lets it close an open version once and refuses any other change, so a correction is a new version
and history is kept. Nobody but the table owner may `DELETE`. The `minor_duty_ops` role has no access.
The schedule-evidence write lock serializes writes with publication checks. The migration seeds no
rows. Downgrade refuses while any record exists.

### Approval and update process

1. Counsel or the compliance owner records the decision in the internal approval system and assigns an
   approval reference. The decision names the device key, the reviewed operation, the class, the CFR
   paragraph and the authoritative source URL.
2. A database operator with `equipment_catalog_ops` inserts the record with that reference and the
   approved effective date.
3. To correct or withdraw a record, the operator sets `effective_to` on the open version and, for a
   correction, inserts a new version starting on that date. Records are never rewritten or deleted.
4. Promotion of `FED-MINOR-1415-OCCUPATION` remains a separate evidence-matrix decision.

## Acceptance criteria

- **F19.ac28** — An approved in-force catalog record resolves its equipment key to its PERMITTED or RESTRICTED class with its citation, source URL and approval reference.
- **F19.ac29** — An unknown key, an expired or future-only record, two in-force records, or a malformed record (including a non-record row, a wrongly typed or `None` field or date, a source URL containing a control character, or a citation outside §570.34(i)/§570.33(e)) resolves the key to UNKNOWN with a typed reason and never raises.
- **F19.ac30** — A catalog record applies on its `effective_from` date and does not apply on its `effective_to` date.
- **F19.ac31** — Key lookup folds only surrounding ASCII whitespace and ASCII case; any other spelling, including a Unicode compatibility character that lowers to ASCII, resolves to UNKNOWN.
- **F19.ac32** — The minor-occupation verdict permits an equipment duty only when the device resolves to a PERMITTED record approved for that operation on the shift date.
- **F19.ac33** — Request, proposal and duty-evidence fields cannot supply a classification, source or approval.
- **F19.ac34** — The catalog table rejects an invalid class, a citation other than §570.34(i) for PERMITTED or §570.33(e) for RESTRICTED, missing or whitespace-only provenance, a source URL that is not printable non-space ASCII on an allow-listed host (including any control character), a date outside years 1–9999, a malformed key and an overlapping effective period.
- **F19.ac35** — Only `equipment_catalog_ops` can add records, and it can only close an open version's `effective_to`.
- **F19.ac36** — Migration 0057 seeds no records, downgrades cleanly when empty and refuses to drop recorded classifications.

## Edge / adversarial cases

Unknown key; key with surrounding whitespace or upper case (matches); hyphen, space, dot, alias or
Cyrillic look-alike (no match); a record ending the day before, on, or after the shift; a record
starting the day after the shift; a closed version followed by a new version on the same date
(exactly one in force); two overlapping in-force records; a malformed record alongside a valid one
(fails closed); a non-record row, wrongly typed field, `datetime`/string date or non-iterable catalog
(fails closed, never raises); a compatibility character such as U+212A in the key (malformed);
PERMITTED with a §570.33 citation; PERMITTED under an unrelated §570.34 paragraph such as (a) office
work, or RESTRICTED under a §570.33 paragraph other than (e); a non-HTTPS or non-government source;
a blank approval, including tab-, newline- or other whitespace-only values; a date in year 10000 or BC;
an approved device used with a different operation; a restricted device; an empty catalog; a request
or evidence field that tries to supply a class or approval; `app_rw` writing with a tenant context;
`minor_duty_ops` writing; the ops role rewriting the class, reopening a closed version or deleting.

## Cross-references

[[CS-021c]] (`docs/sdd-cs021c.md`, migration 0050, BUG-094/095/096); [[CS-021i]] (producer, separate);
[[CS-021k]] (solver, separate); F19.ac4 (stays `VERIFY`); F10.ac15 (role eligibility);
`compliance/equipment_catalog.py`; `compliance/engine.py::classify_duty`;
`db/migrations/versions/0057_cs021j_equipment_catalog.py`; `docs/schema.md` §4.16.

## Tests

- `test/test_cs021j_equipment_catalog.py` (offline): resolver, normalization, boundaries, record
  validation, engine wiring and request-field spoofing (F19.ac28–ac33).
- `test/test_cs021j_equipment_catalog_db.py` (disposable PostgreSQL): constraints, role grants and
  update guard, the real `load_scoped_snapshot` read path, migration round trip (F19.ac32–ac36).
- `test/test_cs021c_minor_duty.py` and `test/test_cs021c_minor_duty_db.py` now supply an explicit
  synthetic test catalog where they expect a device to clear.

## Expected outcome

Device classifications come only from an approved, dated catalog record with its legal source;
everything else is UNKNOWN and cannot widen a 14–15-year-old's eligibility. The rule stays `VERIFY`.

## Remaining evidence gap

No approval reference exists for any device, so the catalog ships empty and every device-bound duty
denies. Before a device can clear, counsel must approve each device key against §570.34(i) or §570.33(e)
— in particular whether an espresso machine is an "automatic coffee machine" — and an operator must
record that approval.
