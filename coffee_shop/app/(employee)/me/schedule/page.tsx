import { redirect } from "next/navigation";
import { requireArea } from "../../../auth-session";
import { currentScheduleWeek } from "./schedule-api";
import { ScheduleView } from "./schedule-view";

export const instant = false;

export default async function EmployeeSchedulePage() {
  const { tenant_id, employee_id, timezone } = await requireArea("employee");
  if (employee_id == null) redirect("/login");
  return (
    <ScheduleView
      identity={{ tenantId: tenant_id, employeeId: employee_id }}
      initialWeek={currentScheduleWeek(timezone ?? "UTC")}
    />
  );
}
