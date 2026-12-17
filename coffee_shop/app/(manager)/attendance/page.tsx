import { fetchGateway, requireArea } from "../../auth-session";
import { attendancePath, type AttendanceBoard, type CoverRequestList } from "../../attendance-api";
import {
  MAX_DATE, MIN_DATE, currentQueryHref, loadStores, parseDay, parseStore, settle, type SearchParams,
} from "../../filters";
import { BoardDetails } from "./board-details";
import { CoverRequests } from "./cover-requests";
import { AttendanceQueuePanels } from "./queue-panels";

// A non-2xx or wrongly shaped body is a failed load, never an empty board or list.
async function readGateway<T>(path: string, valid: (body: unknown) => boolean): Promise<T> {
  const response = await fetchGateway(path);
  if (!response.ok) throw new Error(`Gateway read failed with ${response.status}.`);
  const body: unknown = await response.json();
  if (!valid(body)) throw new Error("Gateway returned an unexpected response.");
  return body as T;
}
const isBoard = (body: unknown) => {
  const board = body as AttendanceBoard;
  return typeof body === "object" && body !== null && typeof board.day === "string"
    && typeof board.timezone === "string" && Array.isArray(board.rows) && Array.isArray(board.employees);
};
const isCoverList = (body: unknown) => {
  const list = body as CoverRequestList;
  return typeof body === "object" && body !== null && Array.isArray(list.requests)
    && typeof list.timezone === "string" && typeof list.truncated === "boolean";
};

// Session, store and attendance reads are resolved per request, as on the schedule page — block, render dynamically.
export const instant = false;

export default async function AttendancePage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const session = await requireArea("manager");
  const query = await searchParams;
  // Cover requests are not filtered by store/day, so they load regardless of the filters.
  const [storeLookup, coverRequests] = await Promise.all([
    loadStores(fetchGateway),
    settle(() => readGateway<CoverRequestList>("/attendance/cover-requests", isCoverList)),
  ]);
  const stores = storeLookup.ok ? storeLookup.stores : null;
  const storeField = parseStore(query, "store", stores, { emptyMeansAll: true });
  const dayField = parseDay(query, "day");
  // An absent day is left to the gateway's tenant-local default. A supplied store that cannot be
  // checked against the store list (lookup failed) is not read, so it cannot pose as an empty board.
  const boardReadable = storeField.state !== "invalid" && storeField.state !== "unverified"
    && dayField.state !== "invalid";
  const board = boardReadable ? await settle(() => readGateway<AttendanceBoard>(attendancePath(
    dayField.state === "valid" ? dayField.value : undefined,
    storeField.state === "valid" ? String(storeField.value) : undefined,
  ), isBoard)) : null;
  const timezone = board?.timezone ?? coverRequests?.timezone ?? session.timezone ?? "UTC";

  return (
    <section className="space-y-5 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">Attendance</h1>
      {/* No action: submitting to the current path keeps the /t/<tenant> prefix. A valid companion
          field stays filled in while the invalid one is cleared for correction. */}
      <form method="get" aria-label="Attendance filters" className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-sm font-medium">
          Business day
          <input type="date" name="day" min={MIN_DATE} max={MAX_DATE} required className="rounded border p-2"
            defaultValue={board?.day ?? (dayField.state === "valid" ? dayField.value : undefined)}
            aria-invalid={dayField.state === "invalid" || undefined}
            aria-describedby={dayField.state === "invalid" ? "day-filter-error" : undefined} />
          {dayField.state === "invalid" && (
            <span id="day-filter-error" role="alert" className="text-sm font-normal text-red-800">{dayField.message}</span>
          )}
        </label>
        <label className="grid gap-1 text-sm font-medium">
          Store
          <select name="store" className="rounded border p-2"
            defaultValue={storeField.state === "valid" ? String(storeField.value) : ""}
            aria-invalid={storeField.state === "invalid" || undefined}
            aria-describedby={storeField.state === "invalid" ? "store-filter-error" : undefined}>
            <option value="">All stores</option>
            {(stores ?? []).map((item) => (
              <option key={item.location_id} value={item.location_id}>
                {item.store_location || `Store #${item.location_id}`}
              </option>
            ))}
          </select>
          {storeField.state === "invalid" && (
            <span id="store-filter-error" role="alert" className="text-sm font-normal text-red-800">{storeField.message}</span>
          )}
        </label>
        <button className="rounded bg-[#284b2e] px-4 py-2 text-white">View day</button>
      </form>
      {!storeLookup.ok && (
        <p id="stores-error" role="alert">
          {storeLookup.message}
          {storeField.state === "unverified" && " Attendance for the selected store is shown once the store list loads."}
          {" "}<a className="underline" href={currentQueryHref(query)}>Try again</a>
        </p>
      )}
      {stores?.length === 0 && (
        <p id="no-stores" className="text-sm">No stores are available for this account.</p>
      )}
      {boardReadable && (board ? <BoardDetails board={board} stores={stores ?? []} />
        : <p role="alert">Unable to load attendance.</p>)}
      <AttendanceQueuePanels timezone={timezone} />
      {coverRequests ? <CoverRequests data={coverRequests} /> : <p role="alert">Unable to load cover requests.</p>}
    </section>
  );
}
