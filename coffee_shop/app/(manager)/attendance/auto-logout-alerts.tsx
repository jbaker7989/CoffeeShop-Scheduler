"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import {
  type AutoLogoutAlert, localTime, markAutoLogoutAlertRead, runAutoLogout,
} from "../../attendance-api";

export type AutoLogoutChange = { kind: "read"; id: string } | { kind: "sweep" };

// With onChanged, the client queue panel (CS-116) applies the committed change and
// reloads; without it the server-rendered page is refreshed as before.
export function AutoLogoutAlerts({ initial, timezone, onChanged }: {
  initial: AutoLogoutAlert[];
  timezone: string;
  onChanged?: (change: AutoLogoutChange) => void;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<string>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function sweep() {
    setBusy(true); setMessage(""); setError("");
    try {
      const count = await runAutoLogout();
      setMessage(count === 0 ? "No stints needed auto-logout." : `Auto-logged out ${count} employee(s).`);
      if (onChanged) onChanged({ kind: "sweep" });
      else router.refresh();
    } catch {
      setError("Unable to run the auto-logout sweep.");
    } finally {
      setBusy(false);
    }
  }

  async function dismiss(id: string) {
    setPending(id); setMessage(""); setError("");
    try {
      await markAutoLogoutAlertRead(id);
      setMessage("Alert marked as read.");
      if (onChanged) onChanged({ kind: "read", id });
      else router.refresh();
    } catch {
      setError("Unable to update the alert.");
    } finally {
      setPending(undefined);
    }
  }

  const unread = initial.filter((alert) => alert.read_at === null).length;

  return (
    <section aria-labelledby="auto-logout-alerts" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="auto-logout-alerts" className="text-lg font-semibold">
          Auto-logout alerts{unread > 0 && (
            <span className="ml-2 rounded-full bg-[#b45309] px-2 py-0.5 text-xs font-semibold text-white">{unread}</span>
          )}
        </h2>
        <button
          type="button" disabled={busy}
          className="rounded-lg border border-[#284b2e] px-4 py-2 text-sm font-semibold disabled:opacity-50"
          onClick={() => void sweep()}
        >
          {busy ? "Running…" : "Run auto-logout sweep"}
        </button>
      </div>
      {message && <p role="status" className="text-sm text-[#284b2e]">{message}</p>}
      {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
      {initial.length === 0 ? (
        <p className="text-sm text-[#55605a]">No auto-logouts recorded.</p>
      ) : (
        <ul className="space-y-2">
          {initial.map((alert) => (
            <li
              key={alert.id}
              className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4 ${
                alert.read_at === null ? "border-[#f0c89a] bg-[#fdf3e7]" : "border-[#dbe0d6] bg-white"
              }`}
            >
              <div>
                <p className="font-semibold">
                  {alert.employee_name ?? `Employee #${alert.employee_id}`}
                  <span className="ml-2 rounded bg-[#b45309] px-1.5 py-0.5 text-xs font-semibold text-white">Auto Logout</span>
                </p>
                <p className="text-sm text-[#55605a]">
                  Clocked in without clocking out — auto-logged out at{" "}
                  <time dateTime={alert.auto_logout_at}>{localTime(alert.auto_logout_at, timezone)}</time>
                </p>
              </div>
              {alert.read_at === null && (
                <button
                  type="button" disabled={pending !== undefined}
                  className="rounded-lg border border-[#cbd4c7] px-4 py-2 text-sm font-semibold disabled:opacity-50"
                  onClick={() => void dismiss(alert.id)}
                >
                  {pending === alert.id ? "Marking…" : "Mark as read"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
