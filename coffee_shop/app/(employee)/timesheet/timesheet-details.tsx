import { firstClockInAt, localTime, punchLabels, type Timesheet } from "../../attendance-api";
import { AttendanceTable } from "../../attendance-table";
import { SessionReviews } from "../../session-reviews";

export function TimesheetDetails({ timesheet }: { timesheet: Timesheet }) {
  return (
    <>
      <p className="text-sm text-[#55605a]">{timesheet.timezone}</p>
      <AttendanceTable rows={timesheet.rows}
        loginTime={(row) => {
          const at = firstClockInAt(row.punches);
          return at ? localTime(at, timesheet.timezone) : "—";
        }}
        details={(row) => (
        <>
        <SessionReviews row={row} timezone={timesheet.timezone} />
        <ul className="whitespace-nowrap">
          {row.punches.map((punch) => <li key={punch.id}>
            {punchLabels[punch.kind]} · {localTime(punch.punched_at, timesheet.timezone)}
          </li>)}
        </ul>
        </>
      )} />
    </>
  );
}
