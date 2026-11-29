import { buildWeekGrid, dayparts, weekDays } from "../../../schedule/grid";
import type { ScheduleResult } from "./schedule-api";

const heading = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", weekday: "short", month: "short", day: "numeric",
});

export function ScheduleWeek({ weekStart, result }: { weekStart: string; result: ScheduleResult }) {
  const grid = result.kind === "unavailable" ? {} : buildWeekGrid(result.payload.shifts, result.payload.timezone);

  return (
    <>
      {result.kind === "cached" && (
        <p role="status" className="rounded-lg bg-amber-100 px-4 py-3 text-sm text-amber-950">
          Showing cached schedule. Last updated{" "}
          <time dateTime={result.updatedAt}>
            {new Intl.DateTimeFormat("en-US", {
              timeZone: result.payload.timezone, dateStyle: "medium", timeStyle: "short",
            }).format(new Date(result.updatedAt))}
          </time>.
        </p>
      )}
      {result.kind === "unavailable" && <p role="status" className="text-sm">Could not load this week’s schedule.</p>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {weekDays(weekStart).map((day) => (
          <article className="rounded-xl border border-[#dbe0d6] bg-white p-4" key={day}>
            <h2 className="font-semibold">
              <time dateTime={day}>{heading.format(new Date(`${day}T00:00:00Z`))}</time>
            </h2>
            {grid[day] ? (
              <ul className="mt-2 space-y-2">
                {dayparts.flatMap((daypart) => grid[day][daypart] ?? []).map((shift) => (
                  <li className="rounded-lg border border-[#e5e9e2] p-2 text-sm" key={shift.shift_id}>
                    <p className="font-semibold">{shift.startTime}–{shift.endTime}{shift.endDay !== day && ` (${shift.endDay})`}</p>
                    <p>{shift.location_id === null ? "Store unrecorded" : `Store #${shift.location_id}`}</p>
                    <p>{shift.role ?? "Role unrecorded"} · {shift.station_id ?? "Unassigned station"}</p>
                    <p className="text-[#657064]">
                      Meal break {shift.is_meal_break_covered === null ? "unrecorded"
                        : shift.is_meal_break_covered ? "covered" : "uncovered"}
                    </p>
                  </li>
                ))}
              </ul>
            ) : <p className="mt-2 text-sm text-[#657064]">No shifts</p>}
          </article>
        ))}
      </div>
    </>
  );
}
