"use client";

import { useEffect, useState } from "react";

type Request = {
  id: string;
  start_date: string;
  end_date: string;
  reason: string | null;
  status: string;
  decision_note: string | null;
};

async function api(path: string, options?: RequestInit): Promise<Response> {
  return fetch(`/api/me/time-off${path}`, { ...options, credentials: "same-origin" });
}

export function TimeOffForm() {
  const [requests, setRequests] = useState<Request[]>([]);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function load() {
    const response = await api("");
    if (response.ok) {
      const body = await response.json();
      setRequests(body.requests ?? []);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/me/time-off", { credentials: "same-origin", signal: controller.signal })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => {
        if (body && !controller.signal.aborted) setRequests(body.requests ?? []);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    const response = await api("", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ start_date: start, end_date: end, reason: reason || null }),
    });
    if (response.ok) {
      setStart("");
      setEnd("");
      setReason("");
      await load();
    } else {
      const body = await response.json().catch(() => null);
      setError(body?.detail?.message ?? "Could not submit the request.");
    }
  }

  async function cancel(id: string) {
    const response = await api(`/${id}/cancel`, { method: "POST" });
    if (response.ok) await load();
  }

  return (
    <div className="space-y-4">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col text-sm">
          From
          <input type="date" required value={start} onChange={(e) => setStart(e.target.value)}
            className="rounded border border-[#dbe0d6] px-2 py-1" />
        </label>
        <label className="flex flex-col text-sm">
          To
          <input type="date" required value={end} onChange={(e) => setEnd(e.target.value)}
            className="rounded border border-[#dbe0d6] px-2 py-1" />
        </label>
        <label className="flex flex-col text-sm">
          Reason (optional)
          <input type="text" value={reason} onChange={(e) => setReason(e.target.value)}
            className="rounded border border-[#dbe0d6] px-2 py-1" />
        </label>
        <button type="submit" className="rounded bg-[#2f6f4f] px-4 py-2 text-white">Request time off</button>
      </form>
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <ul className="space-y-2">
        {requests.map((request) => (
          <li key={request.id} className="flex items-center justify-between rounded border border-[#dbe0d6] px-3 py-2">
            <span>
              {request.start_date} – {request.end_date}
              <span className="ml-2 rounded bg-[#eef2ea] px-2 py-0.5 text-xs uppercase">{request.status}</span>
            </span>
            {request.status === "requested" ? (
              <button onClick={() => cancel(request.id)} className="text-sm text-red-700 underline">Cancel</button>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
