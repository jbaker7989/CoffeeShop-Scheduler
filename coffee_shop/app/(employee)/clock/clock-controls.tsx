"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import {
  type ClockData, type Manager, type PunchKind,
  fetchManagers, isAutoLogout, localTime, punchLabels, recordPunch,
} from "../../attendance-api";

const kinds = Object.keys(punchLabels) as PunchKind[];
const button = "rounded-lg border border-[#284b2e] px-4 py-2 font-semibold disabled:opacity-50";
const dialogPrimary = "rounded-lg bg-[#284b2e] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50";
const dialogGhost = "rounded-lg border border-[#cbd4c7] px-4 py-2 text-sm font-semibold";

export function ClockControls({ data }: { data: ClockData }) {
  const router = useRouter();
  const [choice, setChoice] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const retries = useRef(new Map<string, string>());
  const selected = data.shifts.find((row) => row.shift_id === choice);
  const shift = selected?.shift_id ?? (choice === "" || !data.shifts.length ? "" : undefined)
    ?? (data.shifts.length === 1 ? data.shifts[0].shift_id : undefined);

  // Unscheduled clock-in requires an acknowledged warning + a chosen manager approver.
  const [approval, setApproval] = useState<{
    step: "warn" | "select"; managers: Manager[]; loading: boolean; chosen: string; error: string;
  }>();

  async function doPunch(kind: PunchKind, managerId?: string) {
    if (shift === undefined) return;
    const key = `${shift}:${kind}`;
    const requestId = retries.current.get(key) ?? crypto.randomUUID();
    retries.current.set(key, requestId);
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const saved = await recordPunch(kind, shift, requestId, managerId);
      retries.current.delete(key);
      setMessage(
        `${punchLabels[kind]} recorded at ${localTime(saved.punched_at, data.timezone)}.`
        + (managerId ? " Sent to your selected manager for approval." : ""),
      );
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to save punch.");
    } finally {
      setBusy(false);
    }
  }

  function submit(kind: PunchKind) {
    if (shift === undefined) return;
    // Clocking into an UNSCHEDULED shift: warn first, then collect manager approval.
    if (kind === "clock_in" && shift === "") {
      setApproval({ step: "warn", managers: [], loading: false, chosen: "", error: "" });
      return;
    }
    void doPunch(kind);
  }

  async function acknowledgeWarning() {
    setApproval((current) => current && { ...current, step: "select", loading: true, error: "" });
    try {
      const managers = await fetchManagers();
      setApproval((current) => current && { ...current, managers, loading: false });
    } catch {
      setApproval((current) => current && { ...current, loading: false, error: "Unable to load managers." });
    }
  }

  async function confirmUnscheduled() {
    const managerId = approval?.chosen;
    if (!managerId) return;
    setApproval(undefined);
    await doPunch("clock_in", managerId);
  }

  return (
    <div className="space-y-5">
      <label className="block font-medium">
        Shift
        <select className="ml-3 max-w-full rounded border p-2" disabled={busy} value={shift ?? "select-shift"}
          onChange={(event) => setChoice(event.target.value)}>
          {shift === undefined && <option value="select-shift" disabled>Select a shift</option>}
          <option value="">Unscheduled</option>
          {data.shifts.map((row) => <option key={row.shift_id} value={row.shift_id}>
            Store #{row.location_id ?? "—"} · {localTime(row.start_at, data.timezone)} – {localTime(row.end_at, data.timezone)}
          </option>)}
        </select>
      </label>
      <div className="flex flex-wrap gap-2">
        {kinds.map((kind) => (
          <button key={kind} type="button" disabled={busy || shift === undefined} onClick={() => void submit(kind)}
            className={button + (kind.startsWith("clock") ? " bg-[#284b2e] text-white" : "")}>
            {punchLabels[kind]}
          </button>
        ))}
      </div>
      {message && <p role="status">{message}</p>}
      {error && <p role="alert" className="text-red-800">{error}</p>}

      {approval && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          role="dialog" aria-modal="true" aria-labelledby="unscheduled-title"
        >
          <div className="w-full max-w-md space-y-4 rounded-2xl bg-white p-6 shadow-xl">
            {approval.step === "warn" ? (
              <>
                <div className="flex items-start gap-3">
                  <svg aria-hidden="true" className="mt-0.5 h-6 w-6 flex-none text-[#b45309]" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 9v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z" />
                  </svg>
                  <div>
                    <h2 id="unscheduled-title" className="text-lg font-semibold">Unscheduled shift</h2>
                    <p className="mt-1 text-sm text-[#55605a]">
                      This shift is not on your schedule. Clocking in requires manager approval.
                    </p>
                  </div>
                </div>
                <div className="flex justify-end gap-2">
                  <button type="button" className={dialogGhost} onClick={() => setApproval(undefined)}>Cancel</button>
                  <button type="button" className={dialogPrimary} onClick={() => void acknowledgeWarning()}>
                    Acknowledge &amp; continue
                  </button>
                </div>
              </>
            ) : (
              <>
                <h2 id="unscheduled-title" className="text-lg font-semibold">Select a manager for approval</h2>
                {approval.loading ? (
                  <p role="status" className="text-sm">Loading managers…</p>
                ) : approval.error ? (
                  <p role="alert" className="text-sm text-red-800">{approval.error}</p>
                ) : approval.managers.length === 0 ? (
                  <p className="text-sm">No managers are scheduled today to approve this. Contact your manager.</p>
                ) : (
                  <fieldset className="space-y-2">
                    <legend className="sr-only">Managers</legend>
                    {approval.managers.map((manager) => (
                      <label key={manager.id} className="flex items-center gap-3 rounded-lg border border-[#dbe0d6] p-3 text-sm">
                        <input
                          type="radio" name="approver" value={manager.id} checked={approval.chosen === manager.id}
                          onChange={() => setApproval((current) => current && { ...current, chosen: manager.id })}
                        />
                        <span>
                          <span className="font-medium">{manager.email}</span>
                          {" · "}
                          <span className="capitalize text-[#55605a]">{manager.role}</span>
                        </span>
                      </label>
                    ))}
                  </fieldset>
                )}
                <div className="flex justify-end gap-2">
                  <button type="button" className={dialogGhost} onClick={() => setApproval(undefined)}>Cancel</button>
                  <button type="button" className={dialogPrimary} disabled={!approval.chosen || busy} onClick={() => void confirmUnscheduled()}>
                    Clock in
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
      <section aria-labelledby="todays-punches" className="space-y-2">
        <h2 id="todays-punches" className="text-lg font-semibold">Today’s punches</h2>
        <p className="text-sm text-[#55605a]">{data.today} · {data.timezone}</p>
        {data.today_punches.length ? (
          <ul className="divide-y divide-[#dbe0d6]">
            {data.today_punches.map((row) => (
              <li key={row.id} className="flex flex-wrap justify-between gap-2 py-2">
                <span>
                  {punchLabels[row.kind]}{!row.shift_id && " · Unscheduled"}
                  {isAutoLogout(row) && <span className="font-semibold text-[#b45309]"> · Auto Logout</span>}
                </span>
                <time dateTime={row.punched_at}>{localTime(row.punched_at, data.timezone)}</time>
              </li>
            ))}
          </ul>
        ) : <p>No punches today.</p>}
      </section>
    </div>
  );
}
