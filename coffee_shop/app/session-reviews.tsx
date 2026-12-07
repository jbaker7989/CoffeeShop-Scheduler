import { formatHoursMinutes, localTime, reviewLabels, type Variance } from "./attendance-api";

// Each unscheduled session with its own review label beside its recorded minutes (CS-112).
export function SessionReviews({ row, timezone }: { row: Variance; timezone: string }) {
  const reviewed = (row.sessions ?? []).filter((session) => session.review !== null);
  if (!reviewed.length) return null;
  return (
    <ul aria-label="Unscheduled sessions" className="mb-2 space-y-1">
      {reviewed.map((session, index) => (
        <li key={session.clock_in_id ?? `session-${index}`}>
          {session.clock_in_at ? localTime(session.clock_in_at, timezone) : "No clock-in"}
          {" – "}
          {session.clock_out_at ? localTime(session.clock_out_at, timezone) : "No clock-out"}
          {" · "}
          {session.recorded_minutes === null ? "Incomplete" : `${formatHoursMinutes(session.recorded_minutes)} recorded`}
          {" · "}
          <strong>{reviewLabels[session.review!.status]}</strong>
        </li>
      ))}
    </ul>
  );
}
