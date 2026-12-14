import Link from "next/link";
import type { ReactNode } from "react";
import { SessionRecoveryBoundary } from "../session-recovery-boundary";
import { requireArea } from "../auth-session";
import { LogoutButton } from "../logout-button";
import { readClaimNotices, readNotices } from "./me/notifications/read-notices";

export const instant = false;

export default async function EmployeeLayout({ children }: { children: ReactNode }) {
  const me = await requireArea("employee");
  const [notices, claims] = await Promise.all([readNotices(), readClaimNotices()]);
  const unread = [...notices ?? [], ...claims ?? []].filter((notice) => notice.read_at === null).length;

  return (
    <SessionRecoveryBoundary identity={me}><div className="min-h-screen bg-[#f7f5f0] text-[#1f271f]">
      <header className="border-b border-[#dbe0d6] bg-white">
        <div className="mx-auto flex max-w-2xl items-center justify-between gap-4 px-5 py-3">
          <span className="font-bold text-[#284b2e]">Coffee Scheduler</span>
          <LogoutButton />
        </div>
        <nav aria-label="Employee" className="mx-auto flex max-w-2xl flex-wrap gap-x-5 gap-y-2 px-5 pb-3 text-sm">
          <Link className="underline" href="/me/schedule">Schedule</Link>
          <Link className="underline" href="/me/open-shifts">Open shifts</Link>
          <Link className="underline" href="/me/notifications">
            Notifications{unread > 0 && <span className="ml-1 rounded-full bg-[#284b2e] px-2 py-0.5 text-xs text-white">
              {unread}<span className="sr-only"> unread</span>
            </span>}
          </Link>
          <Link className="underline" href="/clock">Time clock</Link>
          <Link className="underline" href="/timesheet">Timesheet</Link>
          <Link className="underline" href="/me/time-off">Time off</Link>
          <Link className="underline" href="/availability">Availability</Link>
          <Link className="underline" href="/me/credentials">Credentials</Link>
          <Link className="underline" href="/me">Profile</Link>
        </nav>
      </header>
      <main className="mx-auto max-w-2xl px-5 py-8">{children}</main>
    </div></SessionRecoveryBoundary>
  );
}
