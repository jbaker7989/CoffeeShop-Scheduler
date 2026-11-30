import { fetchGateway } from "../../auth-session";
import { timesheetPath, type Timesheet } from "../../attendance-api";
import { TimesheetDetails } from "./timesheet-details";

export default async function TimesheetPage({ searchParams }: { searchParams: Promise<{ week?: string }> }) {
  const { week } = await searchParams;
  const response = await fetchGateway(timesheetPath(week));
  const data: Timesheet | null = response.ok ? await response.json() : null;
  return (
    <section className="space-y-5 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">My timesheet</h1>
      <form className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-sm font-medium">
          Week starting
          <input type="date" name="week" defaultValue={data?.week ?? week} className="rounded border p-2" required />
        </label>
        <button className="rounded bg-[#284b2e] px-4 py-2 text-white">View week</button>
      </form>
      {data ? <TimesheetDetails timesheet={data} /> : <p role="alert">Unable to load this timesheet.</p>}
    </section>
  );
}
