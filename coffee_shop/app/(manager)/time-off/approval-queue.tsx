"use client";

import { useState } from "react";
import { loadTimeOffRequests } from "../../queue-state";
import { renderQueueStatus } from "../../queue-status";
import { useQueue } from "../../use-queue";

const LABEL = "time-off requests";
type Action = "approve" | "deny";

function failureMessage(body: unknown, action: Action): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) return detail;
  const message = (detail as { message?: unknown } | null | undefined)?.message;
  return typeof message === "string" && message ? message : `Unable to ${action} the request. Try again.`;
}

export function ApprovalQueue() {
  const queue = useQueue(loadTimeOffRequests);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState<string>();

  async function decide(id: string, action: Action) {
    if (pending) return;
    setPending(`${id}:${action}`);
    setNotice("");
    setError("");
    try {
      const response = await fetch(`/api/time-off/${encodeURIComponent(id)}/${action}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ note: null }),
        credentials: "same-origin",
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        setError(failureMessage(body, action));
        return;
      }
      const conflicts = action === "approve" && Array.isArray(body?.conflicts) ? body.conflicts.length : 0;
      setNotice(conflicts > 0
        ? `Approved, but ${conflicts} published shift(s) now conflict — re-publish the affected week.`
        : action === "approve" ? "Request approved." : "Request denied.");
      // The decision is committed: drop it locally, then reload. A failed reload is
      // reported separately and never replays the decision.
      queue.update((rows) => rows.filter((row) => row.id !== id));
      queue.reload();
    } catch {
      setError(`Unable to ${action} the request. Try again.`);
    } finally {
      setPending(undefined);
    }
  }

  const { state } = queue;
  return (
    <div className="space-y-3">
      {notice ? <p role="status" className="rounded bg-[#fff6e5] px-3 py-2 text-sm">{notice}</p> : null}
      {error ? <p role="alert" className="rounded bg-red-50 px-3 py-2 text-sm text-red-800">{error}</p> : null}
      {state.status !== "ready" ? renderQueueStatus(state, LABEL, queue.retry) : (
        <>
          {renderQueueStatus(state, LABEL, queue.reload, queue.refreshFailed)}
          {state.rows.length === 0 ? <p className="text-sm text-[#55605a]">No pending requests.</p> : (
            <ul className="space-y-2">
              {state.rows.map((request) => (
                <li key={request.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#dbe0d6] px-3 py-2">
                  <span>{`Employee ${request.employee_id}: ${request.start_date} – ${request.end_date}`}
                    {request.reason ? <span className="ml-2 text-[#55605a]">{`(${request.reason})`}</span> : null}</span>
                  <span className="flex gap-2">
                    <button type="button" disabled={pending !== undefined} onClick={() => void decide(request.id, "approve")}
                      className="rounded bg-[#2f6f4f] px-3 py-1 text-sm text-white disabled:opacity-50">
                      {pending === `${request.id}:approve` ? "Approving…" : "Approve"}
                    </button>
                    <button type="button" disabled={pending !== undefined} onClick={() => void decide(request.id, "deny")}
                      className="rounded border border-[#dbe0d6] px-3 py-1 text-sm disabled:opacity-50">
                      {pending === `${request.id}:deny` ? "Denying…" : "Deny"}
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
