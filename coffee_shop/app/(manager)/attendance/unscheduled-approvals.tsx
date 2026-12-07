"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import {
  AttendanceRequestError, type UnscheduledApproval, decideUnscheduledApproval, localTime,
} from "../../attendance-api";

export function UnscheduledApprovals({ initial, timezone }: {
  initial: UnscheduledApproval[];
  timezone: string;
}) {
  const router = useRouter();
  const [pending, setPending] = useState<string>();
  const [error, setError] = useState("");

  async function decide(id: string, decision: "approve" | "reject") {
    setPending(`${id}:${decision}`);
    setError("");
    try {
      await decideUnscheduledApproval(id, decision);
      router.refresh();
    } catch (cause) {
      const code = cause instanceof AttendanceRequestError ? cause.code : undefined;
      const status = cause instanceof AttendanceRequestError ? cause.status : 0;
      if (code === "decision_conflict" || code === "network" || status >= 500) {
        // Reconcile with what the server recorded; the queue item stays until a refresh drops it.
        setError(code === "decision_conflict" && cause instanceof Error
          ? cause.message
          : "We could not confirm the decision. Showing the recorded status.");
        router.refresh();
      } else {
        setError("Unable to update the approval. Try again.");
      }
    } finally {
      setPending(undefined);
    }
  }

  return (
    <section aria-labelledby="unscheduled-approvals" className="space-y-3">
      <h2 id="unscheduled-approvals" className="text-lg font-semibold">Unscheduled clock-in approvals</h2>
      {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
      {initial.length === 0 ? (
        <p className="text-sm text-[#55605a]">No pending requests.</p>
      ) : (
        <ul className="space-y-2">
          {initial.map((request) => (
            <li key={request.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#dbe0d6] bg-white p-4">
              <div>
                <p className="font-semibold">{request.employee_name ?? `Employee #${request.employee_id}`}</p>
                <p className="text-sm text-[#55605a]">
                  Unscheduled clock-in at <time dateTime={request.punched_at}>{localTime(request.punched_at, timezone)}</time>
                </p>
              </div>
              <div className="flex gap-2">
                <button
                  type="button" disabled={pending !== undefined}
                  className="rounded-lg bg-[#284b2e] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
                  onClick={() => void decide(request.id, "approve")}
                >
                  {pending === `${request.id}:approve` ? "Approving…" : "Approve"}
                </button>
                <button
                  type="button" disabled={pending !== undefined}
                  className="rounded-lg border border-[#b45309] px-4 py-2 text-sm font-semibold text-[#b45309] disabled:opacity-50"
                  onClick={() => void decide(request.id, "reject")}
                >
                  {pending === `${request.id}:reject` ? "Rejecting…" : "Reject"}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
