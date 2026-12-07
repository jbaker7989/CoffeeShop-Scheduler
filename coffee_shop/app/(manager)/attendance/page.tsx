import { fetchGateway } from "../../auth-session";
import {
  attendancePath, type AttendanceBoard, type AutoLogoutAlert, type CoverRequestList,
  type UnscheduledApproval,
} from "../../attendance-api";
import { AutoLogoutAlerts } from "./auto-logout-alerts";
import { BoardDetails } from "./board-details";
import { CoverRequests } from "./cover-requests";
import { UnscheduledApprovals } from "./unscheduled-approvals";

type Store = { location_id: number; store_location: string | null };

export default async function AttendancePage({ searchParams }: {
  searchParams: Promise<{ day?: string; store?: string }>;
}) {
  const { day, store } = await searchParams;
  const [attendance, locations, cover, approvals, autoLogout] = await Promise.all([
    fetchGateway(attendancePath(day, store)), fetchGateway("/stores"), fetchGateway("/attendance/cover-requests"),
    fetchGateway("/attendance/unscheduled-approvals"), fetchGateway("/attendance/auto-logout-alerts"),
  ]);
  const board: AttendanceBoard | null = attendance.ok ? await attendance.json() : null;
  const stores: Store[] = locations.ok ? (await locations.json()).stores : [];
  const coverRequests: CoverRequestList | null = cover.ok ? await cover.json() : null;
  const unscheduledApprovals: UnscheduledApproval[] = approvals.ok ? (await approvals.json()).approvals : [];
  const autoLogoutAlerts: AutoLogoutAlert[] = autoLogout.ok ? (await autoLogout.json()).alerts : [];
  return (
    <section className="space-y-5 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">Attendance</h1>
      <form className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-sm font-medium">
          Business day
          <input type="date" name="day" defaultValue={board?.day ?? day} className="rounded border p-2" required />
        </label>
        <label className="grid gap-1 text-sm font-medium">
          Store
          <select name="store" defaultValue={store ?? ""} className="rounded border p-2">
            <option value="">All stores</option>
            {stores.map((item) => (
              <option key={item.location_id} value={item.location_id}>
                {item.store_location || `Store #${item.location_id}`}
              </option>
            ))}
          </select>
        </label>
        <button className="rounded bg-[#284b2e] px-4 py-2 text-white">View day</button>
      </form>
      {!locations.ok && <p role="alert">Unable to load the store list.</p>}
      {board ? <BoardDetails board={board} stores={stores} /> : <p role="alert">Unable to load attendance.</p>}
      <UnscheduledApprovals initial={unscheduledApprovals} timezone={board?.timezone ?? "UTC"} />
      <AutoLogoutAlerts initial={autoLogoutAlerts} timezone={board?.timezone ?? "UTC"} />
      {coverRequests ? <CoverRequests data={coverRequests} /> : <p role="alert">Unable to load cover requests.</p>}
    </section>
  );
}
