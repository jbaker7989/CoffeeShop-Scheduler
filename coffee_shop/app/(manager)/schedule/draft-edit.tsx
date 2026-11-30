"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition, type FormEvent } from "react";
import type { Shift, Station } from "../../schedule/grid";

export type DraftEmployee = { employee_id: number; employee_name: string | null; role: string | null };
type Issue = { group: string; rule_id: string | null; reason: string; hour?: string | null };
type Feedback = { error?: boolean; message: string; issues?: Issue[] };
type EditResponse = {
  warnings?: Issue[];
  detail?: { code?: string; message?: string; issues?: Issue[] } | string | Array<{ msg: string }>;
};
type Action = "add" | "move" | "remove";

const control = "rounded-md border border-[#cbd4c7] bg-white px-3 py-2 text-sm";
const field = "grid min-w-0 gap-1 text-sm font-medium";
const roleOptions = ["Barista", "Register", "Shift lead"];
const assignmentId = (shift: Shift) => `${shift.shift_id}:${shift.employee_id}`;

export async function saveDraftEdit(path: string, revision: number, method: string, body: object | undefined, {
  feedback, refresh, refreshSession,
}: {
  feedback: (value: Feedback) => void; refresh: () => void; refreshSession: () => void;
}) {
  try {
    const response = await fetch(path, {
      method, credentials: "same-origin", cache: "no-store",
      headers: { "If-Match": `"${revision}"`, ...(body && { "Content-Type": "application/json" }) },
      body: body && JSON.stringify(body),
    });
    if (response.status === 401) {
      refreshSession();
      return;
    }
    const result = await response.json() as EditResponse;
    if (!response.ok) {
      const detail = result.detail;
      const message = typeof detail === "string" ? detail
        : Array.isArray(detail) ? detail.map(({ msg }) => msg).join(" ")
        : detail?.message ?? "Could not save the draft edit.";
      feedback({ error: true, message, issues: typeof detail === "object" && !Array.isArray(detail)
        ? detail?.issues : undefined });
      if (response.status === 409 && typeof detail === "object" && !Array.isArray(detail)
        && detail?.code === "stale_version") refresh();
      return;
    }
    feedback({ message: "Draft saved.", issues: result.warnings });
    refresh();
  } catch {
    feedback({ error: true, message: "Could not save the draft edit. Try again." });
  }
}

export function DraftEditFeedback({ feedback }: { feedback?: Feedback }) {
  if (!feedback) return null;
  return (
    <div className={`mt-3 text-sm ${feedback.error ? "text-red-800" : "text-[#364f32]"}`}
      role={feedback.error ? "alert" : "status"}>
      <p>{feedback.message}</p>
      {feedback.issues && feedback.issues.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5">
          {feedback.issues.map((issue, index) => (
            <li key={`${issue.rule_id}:${index}`}>
              <strong>{issue.rule_id ?? issue.group}</strong>
              {issue.hour && <> · <time dateTime={issue.hour}>{issue.hour.slice(0, 16).replace("T", " ")} {issue.hour.slice(19)}</time></>}
              {" · "}{issue.reason}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function localTimestamp(instant: string, formatter: Intl.DateTimeFormat) {
  const parts = Object.fromEntries(formatter.formatToParts(new Date(instant)).map(({ type, value }) => [type, value]));
  const offset = parts.timeZoneName.replace("GMT", "") || "Z";
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}${offset}`;
}

export function DraftEditor({ scheduleId, revision, shifts, employees, stations, week, timezone }: {
  scheduleId: string; revision: number; shifts: Shift[]; employees: DraftEmployee[];
  stations: Station[]; week: string; timezone: string;
}) {
  const router = useRouter();
  const [action, setAction] = useState<Action>("add");
  const [selected, setSelected] = useState("");
  const [employeeId, setEmployeeId] = useState("");
  const [feedback, setFeedback] = useState<Feedback>();
  const [saving, setSaving] = useState(false);
  const [reloading, startReload] = useTransition();
  const shift = shifts.find((item) => assignmentId(item) === selected);
  const employee = employees.find((item) => String(item.employee_id) === employeeId);
  const formatter = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZoneName: "longOffset",
  });

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (action !== "add" && !shift) return;
    const form = new FormData(event.currentTarget);
    let path = `/api/schedule/${encodeURIComponent(scheduleId)}/assignments`;
    if (shift && action !== "add") path += `/${encodeURIComponent(assignmentId(shift))}`;
    const span = { start_at: form.get("start_at"), end_at: form.get("end_at") };
    const body = action === "add"
      ? { ...span, employee_id: employee?.employee_id, role: form.get("role"), station_id: form.get("station_id") || null }
      : action === "move" ? span : undefined;
    const method = { add: "POST", move: "PATCH", remove: "DELETE" }[action];
    setSaving(true);
    setFeedback(undefined);
    await saveDraftEdit(path, revision, method, body, {
      feedback: setFeedback,
      refresh: () => startReload(() => router.refresh()),
      refreshSession: () => router.push("/session-refresh"),
    });
    setSaving(false);
  }

  return (
    <>
      <h2 className="font-semibold">Edit draft</h2>
      <p className="mt-1 text-sm text-[#657064]">Draft revision {revision}</p>
      <form className="mt-3" onSubmit={submit}>
        <fieldset className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" disabled={saving || reloading}>
          <label className={field}>
            Edit
            <select className={control} value={action} onChange={(event) => setAction(event.target.value as Action)}>
              <option value="add">Add assignment</option>
              <option value="move" disabled={!shifts.length}>Move assignment</option>
              <option value="remove" disabled={!shifts.length}>Remove assignment</option>
            </select>
          </label>
          {action === "add" ? (
            <>
              <label className={field}>
                Employee
                <select className={control} required value={employeeId} onChange={(event) => setEmployeeId(event.target.value)}>
                  <option value="">Select employee</option>
                  {employees.map((person) => <option key={person.employee_id} value={person.employee_id}>
                    {person.employee_name ?? `Employee ${person.employee_id}`}
                  </option>)}
                </select>
              </label>
              <label className={field}>
                Role
                <select key={employeeId} className={control} name="role" defaultValue={employee?.role ?? ""} required>
                  <option value="">Select role</option>
                  {roleOptions.map((role) => <option key={role}>{role}</option>)}
                </select>
              </label>
              <label className={field}>
                Station
                <select className={control} name="station_id" defaultValue="">
                  <option value="">Unassigned</option>
                  {stations.map((station) => <option key={station.station_id} value={station.station_id}>
                    {station.station_type ?? station.station_id}
                  </option>)}
                </select>
              </label>
            </>
          ) : (
            <label className={field}>
              Assignment
              <select className={control} required value={shift ? selected : ""} onChange={(event) => setSelected(event.target.value)}>
                <option value="">Select assignment</option>
                {shifts.map((item) => <option key={assignmentId(item)} value={assignmentId(item)}>
                  {item.employee_name ?? `Employee ${item.employee_id}`} · {localTimestamp(item.start_at, formatter)}
                </option>)}
              </select>
            </label>
          )}
          {(action === "add" || (action === "move" && shift)) && (
            <div className="contents" key={`${revision}:${action}:${shift?.shift_id ?? ""}`}>
              <label className={field}>
                Starts (with UTC offset)
                <input className={control} type="text" name="start_at" required maxLength={40}
                  placeholder={`${week}T14:00Z`} defaultValue={action === "move" && shift ? localTimestamp(shift.start_at, formatter) : ""} />
              </label>
              <label className={field}>
                Ends (with UTC offset)
                <input className={control} type="text" name="end_at" required maxLength={40}
                  placeholder={`${week}T18:00Z`} defaultValue={action === "move" && shift ? localTimestamp(shift.end_at, formatter) : ""} />
              </label>
            </div>
          )}
          <button className="self-end justify-self-start rounded-md bg-[#284b2e] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
            type="submit" disabled={action === "add" ? !employee : !shift}>
            {saving || reloading ? "Updating draft…" : action === "remove" ? "Remove assignment" : "Save assignment"}
          </button>
        </fieldset>
      </form>
      <DraftEditFeedback feedback={feedback} />
    </>
  );
}
