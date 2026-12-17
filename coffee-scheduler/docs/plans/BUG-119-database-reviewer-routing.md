# BUG-119 — Database enforcement of unscheduled reviewer routing

Priority P2; size M (~3 days). Status: Open. This is a follow-up, outside the completed gateway batch.
See [backlog](../../Backlog.md) and [Codex review evidence](./CS-115-CS-116-CS-117-BUG-111-validation.md).

## Confirmed problem

Migration 0059 grants `app_employee` raw INSERT on `unscheduled_punch_approvals`. Its RLS checks
tenant and employee self-scope, and its reviewer foreign key checks tenant-user existence, but neither
enforces the canonical reviewer role/active/scheduled-day rule. Codex reproduced a pending approval
assigned to a staff user under the actual restricted role on disposable PostgreSQL 16. The fixture
was rolled back. The fixed HTTP punch endpoint rejects this request; this finding concerns direct SQL.

## Design work before implementation

1. Inventory raw grants and write paths on both `time_entries` and `unscheduled_punch_approvals`,
   including gateway capture, correction, automatic closure, replay, review and fixture provisioning.
2. Choose a narrow write primitive or deferred database invariant that can enforce the complete
   punch/approval relationship atomically. Revoking only approval INSERT must not leave an alternative
   direct raw-punch bypass or break scheduled punches.
3. Derive reviewer eligibility from the same canonical scheduled-manager source and the punch's
   server-owned captured timestamp. Preserve BUG-118's tenant-local midnight behavior.
4. Preserve CS-112 pending-only employee creation and audited decision state. An employee must never
   supply approval actor/time/status or route another employee's punch.
5. Keep `SECURITY DEFINER` functions, if chosen, pinned to a safe search path, tenant/employee checks
   and narrow EXECUTE grants. Avoid granting new credential-table reads.
6. Plan existing-row handling separately: legacy missing-approval labels and historical routing are
   evidence, not authorization to silently rewrite old punches or review decisions.

## Acceptance and test-first sequence

- Specify unique F73/F68 acceptance IDs before code changes.
- Commit a restricted-role failing regression reproducing staff/inactive/unknown/foreign reviewer
  inserts, forged punch associations and missing routing for a new unscheduled clock-in.
- Add valid manager/owner, midnight, scheduled-punch, non-clock-in, replay and concurrent-request cases.
- Implement the minimum reversible migration plus gateway adaptation required by the chosen primitive.
- Verify new and existing gateway behavior on a migrated, seeded disposable cluster with real application
  roles. Prove that all rejected paths leave punch, approval and audit counts unchanged.
- Round-trip the migration on a separate disposable cluster; retain review and audit history and prove
  the application role cannot regain an obsolete bypass after re-upgrade.
- Independently execute full attendance/auth/isolation tests, frontend regressions, traceability and
  the full required CI gates before updating this story to Done.

No new migration or grant change for BUG-119 is included in the CS-115/116/117/BUG-111 delivery.
