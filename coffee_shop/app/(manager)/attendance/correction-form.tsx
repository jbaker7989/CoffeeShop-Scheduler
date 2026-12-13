"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import {
  AttendanceRequestError, correctPunch, fetchCorrectionChain, formatHoursMinutes, localTime, previewCorrection,
  type CorrectionPreview, type Punch,
} from "../../attendance-api";

function exactInstant(timestamp: string) {
  const fraction = timestamp.match(/T\d{2}:\d{2}:\d{2}\.(\d+)/)?.[1] ?? "";
  return new Date(timestamp).toISOString().slice(0, 19) + "." + fraction.padEnd(6, "0").slice(0, 6);
}

export function CorrectionReview({ preview, approved }: { preview: CorrectionPreview; approved: boolean }) {
  return (
    <section aria-label={approved ? "Approved correction" : "Correction impact"} className="grid gap-2">
      <p>{approved ? "Approved" : "Review"}: {localTime(preview.original_timestamp, preview.timezone)} → {localTime(preview.proposed_timestamp, preview.timezone)}</p>
      <p>Offsets: {preview.original_timestamp} → {preview.proposed_timestamp} ({preview.timezone})</p>
      {preview.date_movement && <p>The session moves to a different business date.</p>}
      {preview.validation_message && <p role="alert">{preview.validation_message}</p>}
      {preview.projections.map(({ day, location_id, before, after }) => (
        <div key={`${day}:${location_id}`}>
          <p>{day} · {location_id === null ? "Unknown store" : `Store #${location_id}`}</p>
          <p>Actual: {before ? formatHoursMinutes(before.actual_minutes) : "No row"} → {after ? formatHoursMinutes(after.actual_minutes) : "No row"}</p>
          <p>Variance: {before ? formatHoursMinutes(before.variance_minutes) : "No row"} → {after ? formatHoursMinutes(after.variance_minutes) : "No row"}</p>
          <p>Scheduled: {before ? formatHoursMinutes(before.scheduled_minutes) : "No row"} → {after ? formatHoursMinutes(after.scheduled_minutes) : "No row"}</p>
          {(before?.incomplete || after?.incomplete) && <p>Incomplete punches: {before?.incomplete ? "Yes" : "No"} → {after?.incomplete ? "Yes" : "No"}</p>}
        </div>
      ))}
    </section>
  );
}

export function CorrectionForm({ punch }: { punch: Punch }) {
  const router = useRouter();
  const [effective, setEffective] = useState(punch);
  const [timestamp, setTimestamp] = useState(punch.punched_at);
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<CorrectionPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);

  async function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setPreview(null);
    try {
      let current = effective;
      if (needsRead) {
        current = (await fetchCorrectionChain(effective)).effective_punch;
        setEffective(current);
        setNeedsRead(false);
      }
      setPreview(await previewCorrection(current, timestamp, note));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to review correction.");
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!preview || busy || needsRead || saved) return;
    setBusy(true);
    setError("");
    try {
      const replacement = await correctPunch(effective, timestamp, note, preview.review_revision);
      setEffective(replacement);
      setSaved(true);
      router.refresh();
    } catch (cause) {
      setPreview(null);
      if (cause instanceof AttendanceRequestError) {
        setError(cause.message);
        if (cause.code === "attendance_changed") {
          // Read the effective identity before recalculating, retaining typed input.
          setNeedsRead(true);
          try {
            const current = (await fetchCorrectionChain(effective)).effective_punch;
            setEffective(current);
            setNeedsRead(false);
            setPreview(await previewCorrection(current, timestamp, note));
          } catch (readError) {
            setError(readError instanceof Error ? readError.message : "Review the current impact again.");
          }
        }
      } else {
        // A timeout may have happened after commit. No further write is enabled
        // until a fresh read resolves the effective punch and immutable chain.
        setNeedsRead(true);
        setError("Approval response was lost. Read the current punch and correction chain before trying again.");
        try {
          const recovered = await fetchCorrectionChain(effective);
          const current = recovered.effective_punch;
          setEffective(current);
          setNeedsRead(false);
          if (current.id !== effective.id && exactInstant(current.punched_at) === exactInstant(timestamp)
              && current.correction_note === note.trim()) {
            setPreview(preview);
            setSaved(true);
            setError("");
            router.refresh();
          } else {
            setError("Current punch and correction chain read. Review the impact again before approving.");
          }
        } catch {
          setError("Unable to read the correction chain. Retry the read before approving.");
        }
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <details>
      <summary className="cursor-pointer text-[#284b2e] underline">Correct punch</summary>
      <form onSubmit={review} className="my-2 grid gap-2 rounded border border-[#dbe0d6] p-3">
        <p>Saved timestamp: {effective.punched_at}</p>
        <label className="grid gap-1">
          Corrected timestamp with UTC offset
          <input className="rounded border p-2" name="punched_at" value={timestamp}
            onChange={(event) => { setTimestamp(event.target.value); setPreview(null); }}
            disabled={busy || saved} required maxLength={64} />
        </label>
        <label className="grid gap-1">
          Reason
          <textarea className="rounded border p-2" name="note" maxLength={1000} required value={note}
            onChange={(event) => { setNote(event.target.value); setPreview(null); }} disabled={busy || saved} />
        </label>
        <button className="rounded bg-[#284b2e] px-3 py-1 text-white disabled:opacity-50" disabled={busy || saved}>
          {busy ? "Calculating or submitting…" : needsRead ? "Read current punch and review" : "Review correction"}
        </button>
        {preview && <CorrectionReview preview={preview} approved={saved} />}
        {preview && !saved && <button type="button" onClick={approve} disabled={busy || needsRead}
          className="rounded bg-[#284b2e] px-3 py-1 text-white disabled:opacity-50">Approve correction</button>}
        {saved && <p role="status">Correction saved.</p>}
        {error && <p role="alert" className="text-red-800">{error}</p>}
      </form>
    </details>
  );
}
