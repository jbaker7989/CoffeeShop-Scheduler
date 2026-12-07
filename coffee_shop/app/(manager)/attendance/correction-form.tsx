"use client";

import { useRouter } from "next/navigation";
import { useReducer, type FormEvent } from "react";
import {
  AttendanceRequestError, correctPunch, formatHoursMinutes, previewCorrection,
  type CorrectionPreview, type CorrectionProjection, type Punch,
} from "../../attendance-api";

function localDateTime(timestamp: string, timezone: string) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
    hour12: true, timeZoneName: "short",
  }).format(new Date(timestamp));
}

function minutes(projection: CorrectionProjection | null, field: "actual_minutes" | "variance_minutes") {
  if (projection === null) return "No attendance row";
  return projection[field] === null ? "Not available" : formatHoursMinutes(projection[field]);
}

// The server's projection of a correction: what the manager reviews and approves (CS-111).
export function CorrectionImpact({ preview, storeName, busy, onApprove }: {
  preview: CorrectionPreview;
  storeName: (locationId: number | null) => string;
  busy: boolean;
  onApprove: () => void;
}) {
  return (
    <section aria-label="Correction impact" className="my-2 grid gap-2 rounded border border-[#dbe0d6] p-3">
      <dl className="grid gap-2 sm:grid-cols-2">
        <div>
          <dt className="font-semibold">Before</dt>
          <dd><time dateTime={preview.original_punched_at}>
            {localDateTime(preview.original_punched_at, preview.timezone)}</time></dd>
        </div>
        <div>
          <dt className="font-semibold">After</dt>
          <dd><time dateTime={preview.proposed_punched_at}>
            {localDateTime(preview.proposed_punched_at, preview.timezone)}</time></dd>
        </div>
      </dl>
      {preview.date_moved && (
        <p className="font-semibold text-amber-900">This correction moves this session to another business date.</p>
      )}
      <ul className="space-y-1">
        {preview.rows.map((row) => (
          <li key={`${row.business_date}:${row.location_id}`}>
            <p className="font-semibold">{row.business_date} · {storeName(row.location_id)}</p>
            <p>Actual {minutes(row.before, "actual_minutes")} → {minutes(row.after, "actual_minutes")}</p>
            <p>Variance {minutes(row.before, "variance_minutes")} → {minutes(row.after, "variance_minutes")}</p>
            {row.after?.incomplete && <p className="text-amber-900">Incomplete punches after this change</p>}
          </li>
        ))}
      </ul>
      {preview.validation ? (
        <p role="alert" className="text-red-800">{preview.validation.message}</p>
      ) : (
        <button type="button" onClick={onApprove} disabled={busy || !preview.revision}
          className="rounded bg-[#284b2e] px-3 py-1 text-white disabled:opacity-50">
          {busy ? "Approving…" : "Approve correction"}
        </button>
      )}
    </section>
  );
}

export type CorrectionState = {
  time: string;
  note: string;
  preview?: CorrectionPreview;
  busy: boolean;
  notice: string;
  lost: boolean;
};

export type CorrectionAction =
  | { type: "edit"; field: "time" | "note"; value: string }
  | { type: "start" }
  | { type: "previewed"; preview: CorrectionPreview }
  | { type: "previewFailed"; error: unknown }
  | { type: "approveFailed"; error: unknown }
  | { type: "reloaded" };

const message = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

// Any edit or failure drops the previous approval action, so Approve always matches a fresh preview.
export function correctionReducer(state: CorrectionState, action: CorrectionAction): CorrectionState {
  switch (action.type) {
    case "edit":
      return { ...state, [action.field]: action.value, preview: undefined, notice: "" };
    case "start":
      return { ...state, busy: true, notice: "" };
    case "previewed":
      return { ...state, busy: false, preview: action.preview };
    case "previewFailed":
      return { ...state, busy: false, preview: undefined, notice: message(action.error, "Unable to review correction.") };
    case "reloaded":
      // The refreshed board shows the punch's current state; a corrected punch is replaced in it.
      return { ...state, lost: false, notice: "" };
    case "approveFailed": {
      const error = action.error;
      const code = error instanceof AttendanceRequestError ? error.code : undefined;
      const status = error instanceof AttendanceRequestError ? error.status : 0;
      if (code === "network" || status >= 500) {
        // The approval may have committed. Only a fresh read of the punch can say, so no retry is offered.
        return { ...state, busy: false, preview: undefined, lost: true,
          notice: "We could not confirm whether the correction was saved. Reload attendance before trying again." };
      }
      if (code === "attendance_changed" || code === "preview_required") {
        return { ...state, busy: false, preview: undefined,
          notice: "Attendance changed since your review. Review the correction again." };
      }
      return { ...state, busy: false, preview: undefined, notice: message(error, "Unable to approve correction.") };
    }
  }
}

export function CorrectionForm({ punch, storeName = (id) => id === null ? "Unassigned" : `Store #${id}` }: {
  punch: Punch;
  storeName?: (locationId: number | null) => string;
}) {
  const router = useRouter();
  const [state, dispatch] = useReducer(correctionReducer, {
    time: punch.punched_at, note: "", busy: false, notice: "", lost: false,
  });
  const { time, note, preview, busy, notice, lost } = state;

  async function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || lost) return;
    dispatch({ type: "start" });
    try {
      dispatch({ type: "previewed", preview: await previewCorrection(punch, time.trim(), note.trim()) });
    } catch (error) {
      dispatch({ type: "previewFailed", error });
    }
  }

  async function approve() {
    if (!preview?.revision || busy || lost) return;
    dispatch({ type: "start" });
    try {
      await correctPunch(punch, time.trim(), note.trim(), preview.revision);
      router.refresh();
    } catch (error) {
      dispatch({ type: "approveFailed", error });
    }
  }

  return (
    <details>
      <summary className="cursor-pointer text-[#284b2e] underline">Correct punch</summary>
      <form onSubmit={review} className="my-2 grid gap-2 rounded border border-[#dbe0d6] p-3">
        <label className="grid gap-1">
          Corrected timestamp with UTC offset
          <input className="rounded border p-2" name="punched_at" value={time} required maxLength={64}
            onChange={(event) => dispatch({ type: "edit", field: "time", value: event.target.value })} />
        </label>
        <label className="grid gap-1">
          Reason
          <textarea className="rounded border p-2" name="note" value={note} maxLength={1000} required
            onChange={(event) => dispatch({ type: "edit", field: "note", value: event.target.value })} />
        </label>
        <button className="rounded border px-3 py-1 disabled:opacity-50" disabled={busy || lost}>
          {busy && !preview ? "Reviewing…" : "Review correction"}
        </button>
      </form>
      {preview && <CorrectionImpact preview={preview} storeName={storeName} busy={busy} onApprove={approve} />}
      {notice && <p role="alert" className="text-red-800">{notice}</p>}
      {lost && (
        <button type="button" className="rounded border px-3 py-1" onClick={() => {
          router.refresh();
          dispatch({ type: "reloaded" });
        }}>
          Reload attendance
        </button>
      )}
    </details>
  );
}
