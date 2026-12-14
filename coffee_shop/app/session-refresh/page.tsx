"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { RECOVERY_LOOP_WINDOW_MS, recoveryDestination, tenantPrefix } from "../session-recovery";
import { renewBrowserSession } from "../browser-session-recovery";

const navigationAttempts = new Map<string, number>();

export default function SessionRefreshPage() {
  const router = useRouter();
  const started = useRef(false);
  const [message, setMessage] = useState("Restoring your session…");

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    async function recover() {
      const prefix = tenantPrefix(window.location.pathname);
      const key = `cs113:navigation:${prefix}`;
      const last = navigationAttempts.get(prefix);
      let attempted = last !== undefined && Date.now() - last < RECOVERY_LOOP_WINDOW_MS;
      navigationAttempts.set(prefix, Date.now());
      try {
        const previous = sessionStorage.getItem(key);
        attempted ||= previous !== null && Date.now() - Number(previous) < RECOVERY_LOOP_WINDOW_MS;
        sessionStorage.setItem(key, String(Date.now()));
      } catch { /* In-memory renewal also bounds retries when storage is disabled. */ }
      const me = attempted ? null : await renewBrowserSession(prefix);
      if (me) {
        setMessage("Session restored. Returning to your work…");
        const requested = new URLSearchParams(window.location.search).get("returnTo");
        router.replace(recoveryDestination(requested, prefix, me));
        return;
      }
      setMessage("Your session ended. Returning to sign-in…");
      router.replace(`${prefix}/login`);
    }
    void recover();
  }, [router]);

  return <main className="grid min-h-screen place-items-center bg-[#f7f5f0] px-5 py-10 text-[#1f271f]">
    <p aria-live="polite" className="text-sm text-[#657064]">{message}</p>
  </main>;
}
