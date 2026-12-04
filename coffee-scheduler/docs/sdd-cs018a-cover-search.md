# SDD CS-018a — Find eligible, legal cover (F14 read-only cover search)

Story-specific SDD for CS-018a. The F14 umbrella entry in `FEATURES.md` carries no numbered
acceptance criteria, so — per `test/SKILL.md` and the shared development plan — the criteria that
gate this slice are defined here and referenced by tests as `spec: F14.acN`. This slice is
**read-only**: it ranks replacements for one already-published assignment and returns a deterministic
shortlist plus bounded exclusion codes. Approval, schedule mutation, staff outreach (CS-018b/F15/SMS)
and protected-leave handling are **out of scope** and owned by a later action.

## Description

A manager who loses a worker on a published, future shift needs a ranked, legal list of replacements.
The service loads the target assignment and the tenant's candidates in one tenant-scoped read-only
transaction, applies the **existing** lawful eligibility evaluator used by the open-shift claim path
(`api/open_shift_claims.eligible`) so cover never diverges from what publication/claims would allow,
and returns a deterministic shortlist. The absent worker's assignment on the target shift is removed
before candidate crew/coverage is judged, so coverage is evaluated for the proposed replacement. No
posting is created and no quote is signed to answer a search.

## Acceptance criteria

- **F14.ac1** — A manager-authorized read-only session (`app_ro`, tenant from the authenticated
  context) returns a shortlist for a published, future, tenant-owned shift, containing at least the
  one positive candidate who satisfies every eligibility and coverage rule.
- **F14.ac2** — When the same `shift_id` exists under two tenants, a search run in one tenant's session
  resolves only that tenant's shift and never evaluates or returns the other tenant's employees.
- **F14.ac3** — A shift that is missing, soft-deleted, superseded, not `published`, or whose interval
  has already started is refused with a typed `PublicationError`, not an empty shortlist.
- **F14.ac4** — Result objects expose only `employee_id`, bounded typed match-signal codes, and bounded
  typed exclusion-reason codes; they carry no leave reason, no pay value, no protected status, and no
  credential contents.
- **F14.ac5** — A candidate with an approved time-off request overlapping the interval is excluded with
  reason code `availability`.
- **F14.ac6** — A candidate whose explicit availability windows do not cover the interval is excluded
  with reason `availability`, while an otherwise-identical candidate whose windows do cover it is
  eligible.
- **F14.ac7** — A candidate whose other published assignment overlaps the interval or violates the
  minimum-rest buffer is excluded with reason `rest_or_overlap`.
- **F14.ac8** — A candidate who is a minor on any day of the interval and has no valid
  `minor_work_permit` credential for that day is excluded with reason `minor_work_permit`.
- **F14.ac9** — A candidate whose role, skill, or location does not fit the shift is excluded with
  reason `staff_eligibility`, and the wrong-location case is not inferred from a request field.
- **F14.ac10** — The absent worker is never a candidate, and their assignment on the target shift is
  removed from the crew before any candidate is judged (so a candidate that only fits once the absent
  worker is gone is found).
- **F14.ac11** — A candidate whose addition would leave a store-hour short of a hard coverage rule
  (min-crew, FPC, key-holder) is excluded with reason `compliance`; a candidate that keeps coverage
  satisfied is eligible.
- **F14.ac12** — Eligible candidates are ordered by the documented precedence
  (home-location before cross-location, then higher `skill_level`, then fewer scheduled hours in the
  target week, then ascending `employee_id`); the order does not depend on the order candidates are
  evaluated in.
- **F14.ac13** — The evaluated candidate set is capped by `candidate_cap` and the shortlist by `limit`;
  when more candidates exist than the cap the result sets `truncated` true; when none are eligible the
  shortlist is empty and every evaluated candidate appears with a reason code.
- **F14.ac14** — Repeating the identical search returns an identical result, and the search runs on a
  `REPEATABLE READ READ ONLY` `app_ro` path: any attempted write inside the session is rejected and the
  schedules, assignments, postings, claims and audit tables are left untouched.
- **F14.ac15** — The application adapter (`GatewayDatabase.find_cover`) accepts a validated
  manager/owner principal and returns the shortlist, but refuses a staff principal and a
  principal whose tenant differs from the requested tenant with a 403-coded `PublicationError`,
  and rejects an out-of-range `limit`/`candidate_cap` — every denial and rejection happening
  before any database connection is opened (`app_ro` alone is not manager authorization).
- **F14.ac16** — A candidate whose complete published hours in the tenant-local week plus the
  exact vacancy interval would exceed their stored `employees.max_hours_week` is excluded with
  reason `weekly_hours`; a candidate at exact fit or with spare headroom and a candidate with a
  null (absent) maximum remain eligible, while a non-positive (malformed) maximum fails closed
  (BUG-093). The statutory rules stay in the shared evaluator; this is the roster cap it omits.
- **F14.ac17** — The weekly-maximum headroom counts the candidate's published hours for the week
  across every one of the tenant's stores, so hours already scheduled in another store reduce the
  headroom available for the target shift (cross-store), and the check adds no per-candidate query.
- **F14.ac18** — Weekly-maximum hours are counted by the candidate's actual overlap with the
  tenant-local week interval, not the schedule's `week_start` label: a shift stored under the prior
  week that spills past local Monday 00:00 contributes its in-week hour (excluding the candidate
  when that hour plus the vacancy exceeds the cap), a shift ending exactly at local Monday 00:00
  contributes nothing to the new week, and each week interval's length is the exact elapsed time,
  including DST transitions (BUG-093 acceptance).
- **F14.ac19** — A target vacancy that spans the Sunday/Monday boundary is an unsupported boundary:
  it is refused fail-closed by the existing workweek validation (`_validate_time`) before the
  weekly-maximum check, so cover never shortlists against a cross-week target.

## Ranking precedence (F14.ac12)

Typed, total, deterministic. Lower tuple sorts first:

1. `0` if the candidate's `home_location_id` equals the target location, else `1`.
2. `-skill_level` (higher skill first; `NULL` skill treated as `0`).
3. scheduled hours already held by the candidate in the target tenant-week (fewer first), as a
   `Decimal`.
4. ascending `employee_id` (stable final tie-break; employee ids are unique per tenant).

## Reason and signal codes (bounded, F14.ac4)

Exclusion reasons are the top-level `code` raised by the shared evaluator and are safe to surface:
`staff_eligibility`, `availability`, `minor_work_permit`, `rest_or_overlap`, `station_unavailable`,
`station_occupied`, `compliance`, `compliance_unavailable`, `quote_unavailable`, plus `weekly_hours`
for the roster weekly-maximum cap this service adds on top of the shared evaluator. The underlying issue
list (which can name other employees or pay) is never returned. Match signals are the capability tags
`home_location`, `cross_location`, `key_holder`, `food_protection`.

## Edge / adversarial cases

- Same `shift_id` across tenants; cross-tenant candidate leakage (F14.ac2).
- Absent worker not actually assigned to the target shift → typed refusal.
- Shift already started / superseded / soft-deleted / draft (F14.ac3).
- Availability window exactly abutting the interval endpoint (no gap) is eligible; a one-minute gap is
  not (F14.ac6).
- Out-of-range `limit`/`candidate_cap`, boolean passed where an int is required → rejected before I/O.
- A write attempted on the read-only session is rejected (F14.ac14).

## Cross-references

- CS-018a, F14 (call-out/swap), F32 (call-out approval UI), F75/CS-079 (open-shift claims — shared
  `eligible` evaluator), F10 (compliance engine), F60 (RLS), F61 (auth/RBAC).
- Reused symbols: `api/open_shift_claims.eligible`, `api/open_shift_claims._candidate`,
  `api/open_shifts._vacancy`, `api/open_shifts._validate_time`, `api/schedule_publish._assignments`,
  `api/schedule_publish.PublicationError`.

## Expected outcome

A read-only, tenant-scoped service returns a deterministic, legally-filtered cover shortlist with
bounded reason codes, reusing the canonical eligibility evaluator and leaving all state untouched.
