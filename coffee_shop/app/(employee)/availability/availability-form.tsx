"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { readAvailability, saveAvailability, type WindowDraft } from "./availability-api";

const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const input = "rounded border border-[#aeb9a9] px-2 py-1";
type DraftRow = WindowDraft & { key: number };

export function AvailabilityForm() {
  const [start, setStart] = useState(() => new Date().toISOString().slice(0, 10));
  const [end, setEnd] = useState("");
  const [rows, setRows] = useState<DraftRow[]>([]);
  const [loadedDate, setLoadedDate] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const nextKey = useRef(0);

  useEffect(() => {
    if (!start) return;
    const controller = new AbortController();
    readAvailability(start, controller.signal).then((draft) => {
      if (controller.signal.aborted) return;
      setRows(draft.rows.map((row) => ({ ...row, key: nextKey.current++ })));
      setEnd(draft.end);
      setLoadedDate(start);
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setError(failure.message);
    });
    return () => controller.abort();
  }, [start]);

  function updateRow(key: number, change: Partial<WindowDraft>) {
    setRows((previous) => previous.map((row) => row.key === key ? { ...row, ...change } : row));
    setNotice("");
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const draft = await saveAvailability(start, end, rows);
      setRows(draft.rows.map((row) => ({ ...row, key: nextKey.current++ })));
      setEnd(draft.end);
      setNotice("Availability saved.");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not save availability.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="space-y-5" onSubmit={submit}>
      <fieldset className="space-y-4" disabled={saving}>
        <div className="flex flex-wrap gap-4">
          <label className="grid gap-1">
            Effective from
            <input className={input} type="date" required value={start} onChange={(event) => {
              setStart(event.target.value);
              setLoadedDate("");
              setError("");
              setNotice("");
            }} />
          </label>
          <label className="grid gap-1">
            Effective until (exclusive)
            <input className={input} type="date" value={end} disabled={loadedDate !== start || !start}
              onChange={(event) => { setEnd(event.target.value); setNotice(""); }} />
          </label>
        </div>
        <p className="text-sm text-[#40503d]">
          Leave the end date blank for an ongoing schedule. Saving replaces availability within these dates.
          For an overnight window, end at 24:00 and add a window starting at 00:00 the next day.
        </p>
        {loadedDate === start && start ? (
          <div className="space-y-2">
            <p className="text-sm text-[#40503d]">
              Leave the whole grid empty to use your existing schedule preferences.
              To mark the entire week unavailable, leave a single window with Available unchecked.
            </p>
            {days.map((label, day) => (
              <fieldset key={label} className="space-y-2 rounded border border-[#dbe0d6] px-3 pb-3">
                <legend className="px-1 font-medium">{label}</legend>
                {rows.filter((row) => row.day === day).map((row) => (
                  <div key={row.key} className="flex flex-wrap items-end gap-3">
                    <label className="grid gap-1 text-sm">
                      Start
                      <input className={`${input} w-20`} required value={row.start} placeholder="HH:MM"
                        onChange={(event) => updateRow(row.key, { start: event.target.value })} />
                    </label>
                    <label className="grid gap-1 text-sm">
                      End
                      <input className={`${input} w-20`} required value={row.end} placeholder="HH:MM"
                        onChange={(event) => updateRow(row.key, { end: event.target.value })} />
                    </label>
                    <label className="flex items-center gap-1 py-1 text-sm">
                      <input type="checkbox" checked={row.available}
                        onChange={(event) => updateRow(row.key, { available: event.target.checked })} />
                      Available
                    </label>
                    <button type="button" className="px-2 py-1 text-sm underline" onClick={() => {
                      setRows(rows.filter((entry) => entry.key !== row.key));
                      setNotice("");
                    }}>Remove window</button>
                  </div>
                ))}
                <button type="button" className="text-sm font-medium text-[#284b2e] underline" onClick={() => {
                  setRows([...rows, { key: nextKey.current++, day, start: "09:00", end: "17:00", available: true }]);
                  setNotice("");
                }}>Add window</button>
              </fieldset>
            ))}
          </div>
        ) : start && !error ? <p role="status">Loading availability…</p> : null}
        <button type="submit" disabled={!start || loadedDate !== start}
          className="rounded bg-[#284b2e] px-4 py-2 font-medium text-white disabled:opacity-60">
          {saving ? "Saving…" : "Save availability"}
        </button>
      </fieldset>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert" className="text-red-800">{error}</p>}
    </form>
  );
}
