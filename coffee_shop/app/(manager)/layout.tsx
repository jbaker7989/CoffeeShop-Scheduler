import { headers } from "next/headers";
import type { ReactNode } from "react";
import { SessionRecoveryBoundary } from "../session-recovery-boundary";
import { requireArea } from "../auth-session";
import { LogoutButton } from "../logout-button";
import { tenantPrefix } from "../session-recovery";
import { ManagerNav } from "./manager-nav";
import { readApprovals } from "./open-shift-approvals/read-approvals";

// Auth-gated shell that reads the CS-061a access-token cookie per request — block, render dynamically.
export const instant = false;

export default async function ManagerLayout({ children }: { children: ReactNode }) {
  const me = await requireArea("manager");
  const pending = (await readApprovals())?.length ?? 0;
  // The proxy records the public (pre-rewrite) path, so tenant-routed links keep their selector.
  const prefix = tenantPrefix((await headers()).get("x-session-return") ?? "");

  return (
    <SessionRecoveryBoundary identity={me}><div className="min-h-screen bg-[#f7f5f0] text-[#1f271f]">
      <header className="border-b border-[#dbe0d6] bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3 sm:px-6 lg:px-8">
          <a className="shrink-0 text-base font-bold tracking-tight text-[#284b2e]" href={`${prefix}/dashboard`}>
            Coffee Scheduler
          </a>
          <ManagerNav prefix={prefix} pendingShiftApprovals={pending} />
          <div className="ml-auto flex min-w-0 items-center gap-3">
            <div className="min-w-0 text-right text-xs leading-4">
              <p className="capitalize truncate font-semibold text-[#354034]">{me.role}</p>
              <p className="truncate font-mono text-[#778176]" title={me.tenant_id}>{me.tenant_id.slice(0, 8)}</p>
            </div>
            <LogoutButton />
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 lg:px-8">{children}</main>
    </div></SessionRecoveryBoundary>
  );
}
