import type { CoverRequestList } from "../../attendance-api";

const statusLabels = { open: "Cover needed", resolved: "Resolved", cancelled: "Cancelled" };

export function CoverRequests({ data }: { data: CoverRequestList }) {
  const shiftTime = new Intl.DateTimeFormat("en-US", {
    timeZone: data.timezone, month: "short", day: "numeric", year: "numeric",
    hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
  return (
    <section aria-labelledby="cover-requests-title" className="space-y-2 border-t border-[#dbe0d6] pt-4">
      <h2 id="cover-requests-title" className="text-lg font-semibold">No-show cover requests</h2>
      {data.requests.length ? (
        <ul className="divide-y divide-[#dbe0d6]">
          {data.requests.map((request) => (
            <li key={request.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2 text-sm">
              <span className="font-medium">
                {[request.first_name, request.last_name].filter(Boolean).join(" ") || `Employee #${request.employee_id}`}
              </span>
              <span>{request.location_id === null ? "Unassigned" : `Store #${request.location_id}`}</span>
              <time dateTime={request.start_at}>{shiftTime.format(new Date(request.start_at))}</time>
              <span className={request.status === "open" ? "font-medium text-amber-900" : "text-[#465445]"}>
                {statusLabels[request.status]}
                {request.resolution && ` · ${request.resolution === "late_clock_in" ? "Late clock-in" : request.resolution}`}
              </span>
            </li>
          ))}
        </ul>
      ) : <p className="text-sm">No cover requests.</p>}
      {data.truncated && <p className="text-sm">Showing the first {data.requests.length} cover requests.</p>}
    </section>
  );
}
