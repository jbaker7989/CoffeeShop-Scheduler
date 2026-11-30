"use client";

import { useEffect, useState } from "react";

type Request = {
  id: string;
  employee_id: number;
  start_date: string;
  end_date: string;
  reason: string | null;
  status: string;
};

export function ApprovalQueue() {
  const [requests, setRequests] = useState<Request[]>([]);
  const [notice, setNotice] = useState<string | null>(null);

  async function load() {
    const response = await fetch("/api/time-off?status_filter=requested", { credentials: "same-origin" });
    if (response.ok) {
      const body = await response.json();
      setRequests(body.requests ?? []);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/time-off?status_filter=requested", { credentials: "same-origin", signal: controller.signal })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => {
        if (body && !controller.signal.aborted) setRequests(body.requests ?? []);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  async function decide(id: string, action: "approve" | "deny") {
    setNotice(null);
    const response = await fetch(`/api/time-off/${id}/${action}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ note: null }),
      credentials: "same-origin",
    });
    if (response.ok) {
      const body = await response.json();
      if (action === "approve" && Array.isArray(body.conflicts) && body.conflicts.length > 0) {
        setNotice(`Approved, but ${body.conflicts.length} published shift(s) now conflict — re-publish the affected week.`);
      }
      await load();
    }
  }

  return (
    <div className="space-y-3">
      {notice ? <p role="status" className="rounded bg-[#fff6e5] px-3 py-2 text-sm">{notice}</p> : null}
      {requests.length === 0 ? <p className="text-sm text-[#55605a]">No pending requests.</p> : null}
      <ul className="space-y-2">
        {requests.map((request) => (
          <li key={request.id} className="flex items-center justify-between rounded border border-[#dbe0d6] px-3 py-2">
            <span>Employee {request.employee_id}: {request.start_date} – {request.end_date}
              {request.reason ? <span className="ml-2 text-[#55605a]">({request.reason})</span> : null}</span>
            <span className="flex gap-2">
              <button onClick={() => decide(request.id, "approve")} className="rounded bg-[#2f6f4f] px-3 py-1 text-sm text-white">Approve</button>
              <button onClick={() => decide(request.id, "deny")} className="rounded border border-[#dbe0d6] px-3 py-1 text-sm">Deny</button>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
