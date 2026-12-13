import {
  firstClockInAt, isAutoLogout, localTime, punchLabels, type AttendanceBoard,
} from "../../attendance-api";
import { AttendanceTable, SessionReviews } from "../../attendance-table";
import { CorrectionForm } from "./correction-form";

type Store = { location_id: number; store_location: string | null };

export function BoardDetails({ board, stores = [] }: { board: AttendanceBoard; stores?: Store[] }) {
  const employees = new Map(board.employees.map((employee) => [
    employee.employee_id, [employee.first_name, employee.last_name].filter(Boolean).join(" "),
  ]));
  const storeNames = new Map(stores.map((item) => [item.location_id, item.store_location]));
  return (
    <>
      <p className="text-sm text-[#55605a]">{board.timezone}</p>
      <AttendanceTable rows={board.rows} employee={(id) => employees.get(id) || `Employee #${id}`}
        store={(locationId) => locationId === null
          ? "Unassigned"
          : storeNames.get(locationId) || `Store #${locationId}`}
        loginTime={(row) => {
          const at = firstClockInAt(row.punches);
          return at ? localTime(at, board.timezone) : "—";
        }}
        details={(row) => <>
          <SessionReviews sessions={row.sessions} timezone={board.timezone} manager />
          <ul className="space-y-1">
          {row.punches.map((punch) => (
            <li key={punch.id}>
              {punchLabels[punch.kind]} · {localTime(punch.punched_at, board.timezone)}
              {punch.corrected_from && <span> · Corrected</span>}
              {isAutoLogout(punch) && <span className="font-semibold text-[#b45309]"> · Auto Logout</span>}
              {punch.shift_id && <CorrectionForm punch={punch} />}
            </li>
          ))}
        </ul></>}
      />
    </>
  );
}
