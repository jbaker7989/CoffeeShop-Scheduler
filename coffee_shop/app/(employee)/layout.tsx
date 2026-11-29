import Link from "next/link";
import type { ReactNode } from "react";
import { requireArea } from "../auth-session";
import { LogoutButton } from "../logout-button";

export const instant = false;

export default async function EmployeeLayout({ children }: { children: ReactNode }) {
  await requireArea("employee");

  return (
    <div className="min-h-screen bg-[#f7f5f0] text-[#1f271f]">
      <header className="border-b border-[#dbe0d6] bg-white">
        <div className="mx-auto flex max-w-2xl items-center justify-between gap-4 px-5 py-3">
          <span className="font-bold text-[#284b2e]">Coffee Scheduler</span>
          <LogoutButton />
        </div>
        <nav aria-label="Employee" className="mx-auto flex max-w-2xl flex-wrap gap-x-5 gap-y-2 px-5 pb-3 text-sm">
          <Link className="underline" href="/me/schedule">Schedule</Link>
          <Link className="underline" href="/availability">Availability</Link>
          <Link className="underline" href="/me">Profile</Link>
        </nav>
      </header>
      <main className="mx-auto max-w-2xl px-5 py-8">{children}</main>
    </div>
  );
}
