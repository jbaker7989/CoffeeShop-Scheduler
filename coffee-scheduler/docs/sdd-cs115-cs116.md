# SDD: CS-115 time-off approvals navigation and CS-116 honest queue states

Stories: CS-115 (P1, XS) and CS-116 (P1, S). Acceptance: `FEATURES.md` F30.ac4–ac14.
Plan: [`plans/CS-115-CS-116-CS-117-BUG-111-development-plan.md`](plans/CS-115-CS-116-CS-117-BUG-111-development-plan.md) §4–§5.

## CS-115 — discoverable time-off approvals

Owners and managers can reach the existing `/time-off` approval queue from the manager shell.

Design:
- `app/(manager)/manager-nav.tsx` is a client component rendered by the server manager layout. The layout
  passes the tenant prefix it derives from the proxy's `x-session-return` header (the public, pre-rewrite path)
  and the pending shift-approval count it already reads.
- Every link is `prefix + page`, so a development tenant path (`/t/<tenant>/…`) keeps its selector instead of
  dropping back to the unprefixed host.
- The active entry is derived from `usePathname()` after removing the same tenant prefix
  (`tenantPrefix()` from CS-113). Both the public (`/t/acme/time-off`) and rewritten (`/time-off`) forms
  therefore resolve to the same active page, so server and client markup agree. The active link carries
  `aria-current="page"`; a nested path (`/time-off/x`) counts as the section, a prefix lookalike
  (`/time-offer`) does not.
- The nav uses the existing wrapping flex row (no fixed width). Links are plain anchors with `href`, reachable
  by Tab in document order, and get a visible `focus-visible` outline. Unavailable sections stay non-focusable
  text.
- Authority is unchanged: the `(manager)` layout's `requireArea("manager")` still redirects staff, and the
  employee nav still points at `/me/time-off`. Navigation is never treated as authorization.

| AC | Assertion | Test |
| --- | --- | --- |
| F30.ac4 | Manager nav has a "Time-off approvals" link to `/time-off` (tenant-prefixed when routed). | `test/manager-nav.test.mts` |
| F30.ac5 | Only the time-off link on `/time-off` (with or without prefix) has `aria-current="page"`. | same |
| F30.ac6 | All destinations are focusable anchors with `href`, in a wrapping responsive container, without `tabindex=-1`. | same |
| F30.ac7 | Staff are redirected out of the manager area and cannot recover into `/time-off`; manager nav never links to employee pages. | same |

## CS-116 — honest queue state

Scope: the manager time-off queue, unscheduled clock-in approvals and auto-logout alerts.

State model (`app/queue-state.ts`):
- `loading` → `ready(rows)` | `denied(401|403)` | `error(network|http|malformed)`.
- Empty is `ready` with zero rows. It is never the initial state, and a missing/non-array envelope or any
  malformed row is `error: malformed` — never coerced to `[]`.
- Row validation covers every field rendering reads: ids, integer employee ids, nullable names, and
  timestamps that `Date.parse` accepts (an invalid timestamp would make `Intl.DateTimeFormat` throw during
  render). Time-off dates must be `YYYY-MM-DD`.
- Requests are same-origin `GET` with explicit `credentials: "same-origin"`, `cache: "no-store"` and a
  15 s timeout composed with the caller's abort signal. They go through `window.fetch`, which
  `SessionRecoveryBoundary` (CS-113) wraps: tenant prefixing and the single bounded renewal on 401 are
  inherited, not duplicated. A 401 that survives recovery is reported as an ended session; a 403 is an access
  failure. Neither offers an automatic retry loop.

Hook (`app/use-queue.ts`): one instance per panel. Each mount/retry/reload starts a generation with its own
`AbortController`; unmount aborts, and a response from an older generation is discarded, so a late or aborted
lookup cannot overwrite newer state. `retry()` (from a failed initial load) returns to `loading`.
`reload()` (after a successful write) keeps the current rows visible on transient failures and records
`refreshFailed` separately, so the write's success notice stays mounted. An authorization denial instead
replaces the ready state, clearing stale rows/actions (BUG-115). Writes are never replayed by recovery or reload.

`SessionRecoveryBoundary` installs its transport in a layout effect before child passive effects issue
initial reads (BUG-116, F70.ac7). Real React DOM tests cover tenant-prefix routing, initial 401 recovery,
StrictMode remount and fetch restoration; server-rendered children remain visible.

Panels:
- `ApprovalQueue` (time-off) — loading/denied/error/empty/rows, accessible retry, decision buttons disabled
  while a decision is pending, failures (including CS-113 `session_recovered`) shown as alerts, decided row
  removed locally before reload.
- `AttendanceQueuePanels({ timezone }: { timezone: string })` exported from
  `app/(manager)/attendance/queue-panels.tsx` — loads unscheduled approvals and auto-logout alerts
  independently in the browser and renders the existing `UnscheduledApprovals` / `AutoLogoutAlerts`
  components on success. One failing panel never hides the other. Retrying one panel does not refetch the
  other and does not navigate, so the page URL's store/day filters are untouched. An invalid IANA timezone
  falls back to UTC (shown with its zone name) instead of throwing during render.
- `UnscheduledApprovals` / `AutoLogoutAlerts` accept an optional change callback. With it they report the
  committed change to the panel (which updates rows and reloads); without it they keep the previous
  `router.refresh()` behavior.

| AC | Assertion | Test |
| --- | --- | --- |
| F30.ac8 | A deferred lookup renders "Loading…" and not the empty message. | `test/queue-panels.test.mts` |
| F30.ac9 | Only `ready([])` renders the empty message. | same |
| F30.ac10 | 401 and 403 render an access/recovery alert. | same |
| F30.ac11 | 500, rejected fetch, invalid JSON, missing/non-array envelope and malformed rows render an alert with Retry. | same |
| F30.ac12 | A failed attendance panel leaves the other panel's rows rendered. | same |
| F30.ac13 | Retry refetches only that panel, clears its error, never navigates. | same |
| F30.ac14 | Unmount aborts, and out-of-order/aborted responses never replace newer state. | same |

Edge/adversarial cases covered: deferred initial load, success with rows, empty success, 401, 403, 500,
rejected fetch, invalid JSON, missing and non-array envelope, malformed row (bad date, wrong id type),
retry success, one failed attendance panel, abort on unmount, out-of-order reload responses, decision
success followed by refresh failure, duplicate clicks while pending, invalid timezone.

Out of scope: `attendance/page.tsx` and `schedule/page.tsx` (CS-117 lane composes the panels), cover and
board panels, any backend change.
