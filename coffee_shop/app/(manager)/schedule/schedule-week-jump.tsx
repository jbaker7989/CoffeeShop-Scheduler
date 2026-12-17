"use client";

import { useRouter } from "next/navigation";
import { weekStartFor } from "../../schedule/grid";

const control = "rounded-md border border-[#cbd4c7] bg-white px-3 py-2 text-sm";

// Native date picker that jumps the weekly schedule to the Mon–Sun week of the chosen date,
// preserving the current store/role/status filters. Server also snaps week_start as a safety net.
export function WeekDateJump({ weekStart, baseParams }: {
  weekStart: string;
  baseParams: Record<string, string>;
}) {
  const router = useRouter();
  return (
    <label className="flex items-center gap-2">
      <span className="font-medium">Jump to:</span>
      <input
        type="date"
        aria-label="Jump to the week of a date"
        className={control}
        value={weekStart}
        onChange={(event) => {
          const start = weekStartFor(event.target.value);
          if (!start) return;
          const params = new URLSearchParams(baseParams);
          params.set("week_start", start);
          // Relative URL keeps the /t/<tenant> development prefix.
          router.push(`?${params}`);
        }}
      />
    </label>
  );
}
