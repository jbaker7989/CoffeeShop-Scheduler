import { fetchGateway, requireArea } from "../../../auth-session";
import type { OwnShiftClaim, ShiftOpening } from "../../../open-shift-actions";
import { EmployeeOpenShiftList } from "./employee-open-shift-list";

export default async function EmployeeOpenShiftsPage() {
  const [identity, openingsResponse, claimsResponse] = await Promise.all([
    requireArea("employee"),
    fetchGateway("/me/open-shifts").catch(() => null),
    fetchGateway("/me/open-shift-claims").catch(() => null),
  ]);
  const openings = openingsResponse?.ok ? (await openingsResponse.json()).open_shifts as ShiftOpening[] : null;
  const claims = claimsResponse?.ok ? (await claimsResponse.json()).claims as OwnShiftClaim[] : null;
  return (
    <section className="space-y-5">
      <h1 className="text-2xl font-semibold">Open shifts</h1>
      {openings && claims
        ? <EmployeeOpenShiftList openings={openings} claims={claims} timezone={identity.timezone ?? "UTC"} />
        : <p role="alert">Unable to load open shifts and claims. Refresh to try again.</p>}
    </section>
  );
}
