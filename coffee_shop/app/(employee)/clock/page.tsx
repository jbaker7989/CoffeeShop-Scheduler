import { fetchGateway } from "../../auth-session";
import type { ClockData } from "../../attendance-api";
import { ClockControls } from "./clock-controls";

export default async function ClockPage() {
  const response = await fetchGateway("/me/timesheet?clock=true");
  const data: ClockData | null = response.ok ? await response.json() : null;
  return (
    <section className="space-y-5 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">Time clock</h1>
      {data ? <ClockControls data={data} /> : <p role="alert">Unable to load the time clock.</p>}
    </section>
  );
}
