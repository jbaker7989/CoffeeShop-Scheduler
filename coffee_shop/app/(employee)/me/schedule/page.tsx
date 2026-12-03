import { redirect } from "next/navigation";
import { requireArea } from "../../../auth-session";
import { readNotices } from "../notifications/read-notices";
import { resolveScheduleWeek } from "./schedule-api";
import { ScheduleView } from "./schedule-view";

export const instant = false;

export default async function EmployeeSchedulePage({ searchParams }: {
  searchParams: Promise<{ week?: string | string[] }>;
}) {
  const { tenant_id, employee_id, timezone } = await requireArea("employee");
  if (employee_id == null) redirect("/login");
  const [notices, { week }] = await Promise.all([readNotices(), searchParams]);
  const initialWeek = resolveScheduleWeek(week, timezone ?? "UTC");
  return (
    <ScheduleView
      identity={{ tenantId: tenant_id, employeeId: employee_id }}
      key={initialWeek}
      initialWeek={initialWeek}
      updatedWeeks={notices?.filter((notice) => notice.read_at === null).map((notice) => notice.week_start) ?? []}
    />
  );
}
