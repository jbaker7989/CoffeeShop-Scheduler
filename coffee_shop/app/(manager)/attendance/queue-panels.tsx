"use client";

import { displayTimezone, loadAutoLogoutAlerts, loadUnscheduledApprovals } from "../../queue-state";
import { renderQueueStatus } from "../../queue-status";
import { useQueue } from "../../use-queue";
import { AutoLogoutAlerts, type AutoLogoutChange } from "./auto-logout-alerts";
import { UnscheduledApprovals } from "./unscheduled-approvals";

const APPROVALS = "unscheduled clock-in approvals";
const ALERTS = "auto-logout alerts";

// CS-116: the attendance review queues load independently in the browser. Each
// panel has its own loading/access/error/retry state, so one failure never hides
// the other, and retrying never navigates or changes the page's store/day filters.
// Contract for attendance/page.tsx: <AttendanceQueuePanels timezone={tenantTimezone} />.
export function AttendanceQueuePanels({ timezone }: { timezone: string }) {
  const approvals = useQueue(loadUnscheduledApprovals);
  const alerts = useQueue(loadAutoLogoutAlerts);
  const zone = displayTimezone(timezone);

  function decided(id: string) {
    approvals.update((rows) => rows.filter((row) => row.id !== id));
    approvals.reload();
  }

  function changed(change: AutoLogoutChange) {
    if (change.kind === "read") {
      const readAt = new Date().toISOString();
      alerts.update((rows) => rows.map((row) => row.id === change.id ? { ...row, read_at: readAt } : row));
    }
    alerts.reload();
  }

  return (
    <>
      {approvals.state.status === "ready" ? (
        <div className="space-y-2">
          {renderQueueStatus(approvals.state, APPROVALS, approvals.reload, approvals.refreshFailed)}
          <UnscheduledApprovals initial={approvals.state.rows} timezone={zone} onDecided={decided} />
        </div>
      ) : (
        <section aria-labelledby="unscheduled-approvals" className="space-y-3">
          <h2 id="unscheduled-approvals" className="text-lg font-semibold">Unscheduled clock-in approvals</h2>
          {renderQueueStatus(approvals.state, APPROVALS, approvals.retry)}
        </section>
      )}
      {alerts.state.status === "ready" ? (
        <div className="space-y-2">
          {renderQueueStatus(alerts.state, ALERTS, alerts.reload, alerts.refreshFailed)}
          <AutoLogoutAlerts initial={alerts.state.rows} timezone={zone} onChanged={changed} />
        </div>
      ) : (
        <section aria-labelledby="auto-logout-alerts" className="space-y-3">
          <h2 id="auto-logout-alerts" className="text-lg font-semibold">Auto-logout alerts</h2>
          {renderQueueStatus(alerts.state, ALERTS, alerts.retry)}
        </section>
      )}
    </>
  );
}
