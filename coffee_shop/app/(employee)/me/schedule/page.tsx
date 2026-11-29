import { redirect } from "next/navigation";
import { requireArea } from "../../../auth-session";
import { readNotices } from "../notifications/read-notices";
import { currentScheduleWeek } from "./schedule-api";
import { ScheduleView } from "./schedule-view";

export const instant = false;

export default async function EmployeeSchedulePage() {
  const { tenant_id, employee_id, timezone } = await requireArea("employee");
  if (employee_id == null) redirect("/login");
  const notices = await readNotices();
  return (
    <ScheduleView
      identity={{ tenantId: tenant_id, employeeId: employee_id }}
      initialWeek={currentScheduleWeek(timezone ?? "UTC")}
      updatedWeeks={notices?.filter((notice) => notice.read_at === null).map((notice) => notice.week_start) ?? []}
    />
  );
}
