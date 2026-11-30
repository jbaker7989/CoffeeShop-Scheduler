"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { type ClockData, type PunchKind, localTime, punchLabels, recordPunch } from "../../attendance-api";

const kinds = Object.keys(punchLabels) as PunchKind[];
const button = "rounded-lg border border-[#284b2e] px-4 py-2 font-semibold disabled:opacity-50";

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

  async function submit(kind: PunchKind) {
    if (shift === undefined) return;
    const key = `${shift}:${kind}`;
    const requestId = retries.current.get(key) ?? crypto.randomUUID();
    retries.current.set(key, requestId);
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const saved = await recordPunch(kind, shift, requestId);
      retries.current.delete(key);
      setMessage(`${punchLabels[kind]} recorded at ${localTime(saved.punched_at, data.timezone)}.`);
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to save punch.");
    } finally {
      setBusy(false);
    }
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
      <section aria-labelledby="todays-punches" className="space-y-2">
        <h2 id="todays-punches" className="text-lg font-semibold">Today’s punches</h2>
        <p className="text-sm text-[#55605a]">{data.today} · {data.timezone}</p>
        {data.today_punches.length ? (
          <ul className="divide-y divide-[#dbe0d6]">
            {data.today_punches.map((row) => (
              <li key={row.id} className="flex flex-wrap justify-between gap-2 py-2">
                <span>{punchLabels[row.kind]}{!row.shift_id && " · Unscheduled"}</span>
                <time dateTime={row.punched_at}>{localTime(row.punched_at, data.timezone)}</time>
              </li>
            ))}
          </ul>
        ) : <p>No punches today.</p>}
      </section>
    </div>
  );
}
