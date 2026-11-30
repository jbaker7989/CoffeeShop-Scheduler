import { localTime, punchLabels, type AttendanceBoard } from "../../attendance-api";
import { AttendanceTable } from "../../attendance-table";
import { CorrectionForm } from "./correction-form";

export function BoardDetails({ board }: { board: AttendanceBoard }) {
  const employees = new Map(board.employees.map((employee) => [
    employee.employee_id, [employee.first_name, employee.last_name].filter(Boolean).join(" "),
  ]));
  return (
    <>
      <p className="text-sm text-[#55605a]">{board.timezone}</p>
      <AttendanceTable rows={board.rows} employee={(id) => employees.get(id) || `Employee #${id}`}
        details={(row) => <ul className="space-y-1">
          {row.punches.map((punch) => (
            <li key={punch.id}>
              {punchLabels[punch.kind]} · {localTime(punch.punched_at, board.timezone)}
              {punch.corrected_from && <span> · Corrected</span>}
              {punch.shift_id && <CorrectionForm punch={punch} />}
            </li>
          ))}
        </ul>}
      />
    </>
  );
}
