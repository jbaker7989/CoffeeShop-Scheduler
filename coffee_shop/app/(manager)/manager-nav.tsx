"use client";

import { usePathname } from "next/navigation";
import { tenantPrefix } from "../session-recovery";

const destinations = [
  ["/schedule", "Schedule"],
  ["/attendance", "Attendance"],
  ["/time-off", "Time-off approvals"],
  ["/credentials", "Credentials"],
  ["/open-shift-approvals", "Shift approvals"],
] as const;

// The pathname may be the public tenant path or Next's rewritten path; both reduce
// to the same page so server and client agree on the active entry.
function currentPage(pathname: string, prefix: string): string | null {
  const routed = tenantPrefix(pathname);
  if (routed === prefix) return pathname.slice(prefix.length) || "/";
  return routed ? null : pathname;
}

export function ManagerNav({ prefix, pendingShiftApprovals }: { prefix: string; pendingShiftApprovals: number }) {
  const page = currentPage(usePathname() ?? "", prefix);
  return (
    <nav aria-label="Manager navigation" className="order-3 flex w-full flex-wrap gap-1 sm:order-none sm:w-auto">
      {destinations.map(([path, label]) => {
        const active = page !== null && (page === path || page.startsWith(`${path}/`));
        return (
          <a key={path} href={prefix + path} aria-current={active ? "page" : undefined}
            className={`rounded-md px-2.5 py-1.5 text-sm font-medium text-[#284b2e] hover:bg-[#eff4eb] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#284b2e] ${active ? "bg-[#eff4eb] underline underline-offset-4" : ""}`}>
            {label}{path === "/open-shift-approvals" && pendingShiftApprovals > 0 && (
              <span className="ml-1 rounded-full bg-[#284b2e] px-2 py-0.5 text-xs text-white">
                {pendingShiftApprovals >= 100 ? "99+" : pendingShiftApprovals}<span className="sr-only"> pending</span>
              </span>
            )}
          </a>
        );
      })}
      {["Rules", "Forecast"].map((label) => (
        <span className="rounded-md px-2.5 py-1.5 text-sm text-[#778176]" key={label}>{label}</span>
      ))}
    </nav>
  );
}
