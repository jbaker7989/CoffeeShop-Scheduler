import type { ReactNode } from "react";
import { formatHoursMinutes, type Variance } from "./attendance-api";

const cell = "whitespace-nowrap px-3 py-2 text-left";

export function AttendanceTable({ rows, showEmployee = false, loginTime, details }: {
  rows: (Variance & {
    employeeName?: string;
    storeName?: string;
    clockInTime?: string;
    punchDetails?: ReactNode;
  })[];
  showEmployee?: boolean;
  // Server-only callers may still supply renderers (the employee timesheet).
  // Client boundaries must use the resolved row fields instead.
  loginTime?: (row: Variance) => ReactNode;
  details?: (row: Variance) => ReactNode;
}) {
  if (!rows.length) return <p>No attendance for this period.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full divide-y divide-[#dbe0d6] text-sm">
        <thead>
          <tr>
            {showEmployee && <th className={cell} scope="col">Employee</th>}
            {["Date", "Store", "Clock in", "Scheduled", "Actual", "Variance", "Late", "Early leave", "Overtime", "Punches"].map(
              (label) => <th className={cell} key={label} scope="col">{label}</th>,
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-[#dbe0d6]">
          {rows.map((row) => (
            <tr key={`${row.employee_id}:${row.day}:${row.location_id}`} className="align-top">
              {showEmployee && <td className={cell}>{row.employeeName}</td>}
              <th scope="row" className={cell}>{row.day}</th>
              <td className={cell}>
                {row.storeName ?? (row.location_id === null ? "Unassigned" : `Store #${row.location_id}`)}
              </td>
              <td className={cell}>{row.clockInTime ?? (loginTime ? loginTime(row) : "—")}</td>
              {[row.scheduled_minutes, row.actual_minutes, row.variance_minutes, row.late_minutes,
                row.early_leave_minutes, row.overtime_minutes].map((value, index) => (
                <td className={cell} key={index}>{formatHoursMinutes(value)}</td>
              ))}
              <td className="px-3 py-2">
                {row.unscheduled && <p className="text-amber-900">Unscheduled</p>}
                {row.incomplete && <p className="text-amber-900">Incomplete punches</p>}
                {row.punchDetails ?? details?.(row)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
