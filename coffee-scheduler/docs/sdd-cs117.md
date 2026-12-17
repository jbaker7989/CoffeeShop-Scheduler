# SDD — CS-117: validate and recover from invalid store and date filters

Feature: [F31](../FEATURES.md#f31-weekly-schedule-view) (acceptance F31.ac8–ac14) · Backlog: CS-117 ·
Plan: [batch development plan §6](./plans/CS-115-CS-116-CS-117-BUG-111-development-plan.md).

## Problem

`/schedule` and `/attendance` read `location_id`/`store` and `week_start`/`day` straight from the URL. An
unknown, retired or foreign store produced an ordinary empty roster or attendance board, a duplicated query
field was silently treated as missing, and a malformed attendance date produced a generic load failure with
no way to repair it. An old bookmark therefore made an active store look empty.

## Contract

Both pages parse their filters through one shared helper (`coffee_shop/app/filters.ts`) before any affected
gateway read. The server `requireArea("manager")` guard stays the authority; the helper only decides which
reads are safe to issue.

### Field parsing (all filters)

| Supplied value | Result |
| --- | --- |
| Field omitted | **absent** — use the page default (below). |
| Field repeated (`?day=a&day=b`, Next passes an array) | **invalid: duplicate**. Never "first wins", never absent. |
| Field present but empty or whitespace (`?store=`) | **invalid: empty**, except attendance `store=` which is the "All stores" option the form itself submits. |
| Otherwise | candidate string for the field validator. |

### Store (`location_id` on schedule, `store` on attendance)

1. Syntax: `^-?\d{1,10}$` with no surrounding whitespace, inside the gateway's int4 range
   `[-2^31, 2^31)`. Junk, signs-only, whitespace, decimals and exponents are invalid.
2. Membership: the integer must appear in the authenticated tenant's current `/stores` response. Unknown,
   retired and other-tenant IDs are invalid ("not available") and are never offered as an option or sent to
   `/schedule` or `/attendance`.
3. `/stores` is a lookup that can fail: 403, non-2xx, network rejection, malformed JSON, missing or
   non-array `stores`, or a row without an integer `location_id` / string-or-null `store_location` is a
   **store lookup failure**, never "no stores". 401 keeps the CS-113 session-refresh redirect.
4. Defaults: schedule with no store uses the first selectable store (lowest `location_id`); attendance with no
   store means **All stores**.
5. A successful `/stores` response with zero rows is an explicit **no selectable stores** state. Schedule
   issues no roster read; attendance with no store filter may still read the all-stores board.

### Dates (`week_start` on schedule, `day` on attendance)

1. Strict `YYYY-MM-DD` that round-trips as a real calendar date: `2028-02-29` is valid, `2027-02-29`,
   `2027-13-01`, `2027-04-31`, timestamps and padded values are invalid.
2. Bounds match the gateway: years `0002`–`9998` inclusive (`0001-…` and `9999-…` are out of range).
3. Schedule normalizes a valid date to its Monday with `weekStartFor`. A date whose Monday falls before
   `0002-01-01` (`0002-01-01` itself is a Tuesday whose Monday is `0001-12-31`; the first valid week starts `0002-01-07`) is out of range, not silently
   clamped. Previous/Next week links that would leave the range are not rendered.
4. An absent date is left to the backend's tenant-local default; the UI never invents a UTC "today".

### Rendering and recovery

- Each invalid field has a field-adjacent message (`role="alert"`, linked with `aria-describedby`) and a
  recovery form that renders even when no roster/board was fetched. Recovery choices list only selectable
  stores.
- The recovery form submits to the current path (relative action/links) so a `/t/<tenant>/…` development
  prefix is preserved, and it carries the **valid** companion filter plus `role`/`status` as hidden inputs.
  The invalid field itself is not carried forward.
- Invalid store or date suppresses only the affected read: schedule issues no `/schedule` (or dependent
  versions/publish-check/rules) read; attendance issues no `/attendance` board read. Attendance cover
  requests and the queue panels (`AttendanceQueuePanels`, which loads its own queues in the browser) still
  render.
- Attendance server reads are independent: a rejected board, store list or cover-request read renders its own
  alert without cancelling the others. Next.js control-flow errors (redirects) are rethrown.
- A valid filter set whose response has zero rows renders the genuine empty state ("No schedule for this
  week." / "No attendance for this period.") rather than a filter error.

## Acceptance → tests

All tests render the real page modules with a mocked gateway `fetch` (`coffee_shop/test/filters.test.mts`).

| AC | Assertion |
| --- | --- |
| F31.ac8 | Unknown/retired/foreign, zero, negative, junk, whitespace and out-of-range schedule stores render a store error and recovery select of permitted stores only, with no `/schedule` read. |
| F31.ac9 | The same attendance store inputs render a store error and recovery control with no `/attendance` board read, while cover requests and queue panels still render. |
| F31.ac10 | Impossible, non-leap, overflow, out-of-range and timestamp dates render a field-specific date error; leap days and `0002`/`9998` boundaries are accepted; Monday normalization that spills into year 0001 is rejected. |
| F31.ac11 | Correcting one field carries the valid companion filter (and role/status) through hidden inputs and relative tenant-preserving actions. |
| F31.ac12 | Duplicate store/date fields and empty supplied values are rejected as invalid, never treated as absent. |
| F31.ac13 | A valid store/date returning zero rows renders the genuine empty state and no filter error. |
| F31.ac14 | A tenant with zero selectable stores sees an explicit no-stores state; a failed, forbidden or malformed `/stores` lookup renders a lookup error, not no-stores. |
