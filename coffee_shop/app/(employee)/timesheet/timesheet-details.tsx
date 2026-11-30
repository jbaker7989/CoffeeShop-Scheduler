import { localTime, punchLabels, type Timesheet } from "../../attendance-api";
import { AttendanceTable } from "../../attendance-table";

export function TimesheetDetails({ timesheet }: { timesheet: Timesheet }) {
  return (
    <>
      <p className="text-sm text-[#55605a]">{timesheet.timezone}</p>
      <AttendanceTable rows={timesheet.rows} details={(row) => (
        <ul className="whitespace-nowrap">
          {row.punches.map((punch) => <li key={punch.id}>
            {punchLabels[punch.kind]} · {localTime(punch.punched_at, timesheet.timezone)}
          </li>)}
        </ul>
      )} />
    </>
  );
}
