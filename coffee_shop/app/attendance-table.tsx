import type { ReactNode } from "react";
import { formatHoursMinutes, localTime, type SessionReview, type Variance } from "./attendance-api";

const cell = "whitespace-nowrap px-3 py-2 text-left";

export function AttendanceTable({ rows, employee, store, loginTime, details }: {
  rows: Variance[];
  employee?: (id: number) => string;
  store?: (locationId: number | null) => ReactNode;
  loginTime?: (row: Variance) => ReactNode;
  details: (row: Variance) => ReactNode;
}) {
  if (!rows.length) return <p>No attendance for this period.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full divide-y divide-[#dbe0d6] text-sm">
        <thead>
          <tr>
            {employee && <th className={cell} scope="col">Employee</th>}
            {["Date", "Store", "Clock in", "Scheduled", "Recorded time", "Variance", "Late", "Early leave", "Overtime", "Punches"].map(
              (label) => <th className={cell} key={label} scope="col">{label}</th>,
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-[#dbe0d6]">
          {rows.map((row) => (
            <tr key={`${row.employee_id}:${row.day}:${row.location_id}`} className="align-top">
              {employee && <td className={cell}>{employee(row.employee_id)}</td>}
              <th scope="row" className={cell}>{row.day}</th>
              <td className={cell}>
                {store ? store(row.location_id) : row.location_id === null ? "Unassigned" : `Store #${row.location_id}`}
              </td>
              <td className={cell}>{loginTime ? loginTime(row) : "—"}</td>
              {[row.scheduled_minutes, row.actual_minutes, row.variance_minutes, row.late_minutes,
                row.early_leave_minutes, row.overtime_minutes].map((value, index) => (
                <td className={cell} key={index}>{formatHoursMinutes(value)}</td>
              ))}
              <td className="px-3 py-2">
                {row.unscheduled && <p className="text-amber-900">Unscheduled</p>}
                {row.incomplete && <p className="text-amber-900">Incomplete punches</p>}
                {details(row)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SessionReviews({ sessions = [], timezone, manager = false }: {
  sessions?: SessionReview[];
  timezone: string;
  manager?: boolean;
}) {
  if (!sessions.length) return null;
  return <ul className="space-y-1" aria-label="Unscheduled session reviews">
    {sessions.map((session, index) => <li key={session.clock_in_id ?? `incomplete-${index}`}
      data-clock-in-id={session.clock_in_id ?? undefined}>
      {session.clock_in ? localTime(session.clock_in, timezone) : "Missing clock-in"}
      {" · "}{session.review_label}{" · "}
      {session.recorded_minutes === null ? "Incomplete — recorded time unavailable" : formatHoursMinutes(session.recorded_minutes)}
      {session.incomplete && session.recorded_minutes !== null && " · Incomplete punches"}
      {session.review_origin === "business_date_mismatch" && " · Business date mismatch"}
      {manager && session.decided_at && <span>
        {" · Decided "}{localTime(session.decided_at, timezone)}
        {session.decided_by ? ` by ${session.decided_by}` : " · Decision actor unavailable"}
      </span>}
    </li>)}
  </ul>;
}
