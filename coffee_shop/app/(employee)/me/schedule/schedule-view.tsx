"use client";

import { useEffect, useState } from "react";
import { weekNav, weekStartFor } from "../../../schedule/grid";
import { readSchedule, type ScheduleIdentity, type ScheduleResult } from "./schedule-api";
import { ScheduleWeek } from "./schedule-week";

const button = "rounded-md border border-[#cbd4c7] bg-white px-3 py-2 text-sm";

function LoadedWeek({ tenantId, employeeId, weekStart }: ScheduleIdentity & { weekStart: string }) {
  const [result, setResult] = useState<ScheduleResult>();

  useEffect(() => {
    const controller = new AbortController();
    void readSchedule({ tenantId, employeeId }, weekStart, controller.signal).then((week) => {
      if (!controller.signal.aborted) setResult(week);
    });
    return () => controller.abort();
  }, [tenantId, employeeId, weekStart]);

  return result
    ? <ScheduleWeek weekStart={weekStart} result={result} />
    : <p role="status" className="text-sm">Loading schedule…</p>;
}

export function ScheduleView({ identity, initialWeek, updatedWeeks }: {
  identity: ScheduleIdentity; initialWeek: string; updatedWeeks: string[];
}) {
  const [week, setWeek] = useState(initialWeek);
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold">My schedule</h1>
      {updatedWeeks.includes(week) && (
        <p role="status" className="rounded-lg bg-[#e4eee0] px-4 py-3 text-sm text-[#284b2e]">
          Schedule updated. New version published.
        </p>
      )}
      <nav aria-label="Schedule weeks" className="flex flex-wrap items-center gap-3">
        <button type="button" className={button} onClick={() => setWeek((current) => weekNav(current, -1))}>
          Previous week
        </button>
        <time dateTime={week} className="text-sm font-semibold">{week}</time>
        <button type="button" className={button} onClick={() => setWeek((current) => weekNav(current, 1))}>
          Next week
        </button>
        <label className="flex items-center gap-2 text-sm">
          <span className="font-medium">Jump to:</span>
          <input
            type="date"
            aria-label="Jump to the week of a date"
            className={button}
            value={week}
            onChange={(event) => {
              const start = weekStartFor(event.target.value);
              if (start) setWeek(start);
            }}
          />
        </label>
      </nav>
      <LoadedWeek key={`${identity.tenantId}:${identity.employeeId}:${week}`} {...identity} weekStart={week} />
    </section>
  );
}
