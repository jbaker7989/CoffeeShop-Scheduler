"use client";

import { useLayoutEffect, useState, type ReactNode } from "react";
import { createRecoveryFetch, createTenantFetch, tenantPrefix, type RecoveryIdentity, type RecoveryStatus } from "./session-recovery";
import { renewBrowserSession } from "./browser-session-recovery";

export function SessionRecoveryBoundary({ identity, children }: { identity: RecoveryIdentity; children: ReactNode }) {
  const [status, setStatus] = useState<RecoveryStatus | null>(null);
  // BUG-116: React runs children's passive effects before this parent's, so a child
  // that loads on mount would reach the network before a passive install. Layout
  // effects all commit before any passive effect, so the transport is ready for
  // every child effect, and children still render on the server and first paint.
  useLayoutEffect(() => {
    const original = window.fetch;
    const prefix = tenantPrefix(window.location.pathname);
    const transport = createTenantFetch(prefix, window.location.origin, original.bind(window));
    const recover = createRecoveryFetch(transport, () => renewBrowserSession(prefix, transport), identity, (value) => {
      setStatus((current) => current === "discard" ? "discard" : value);
      if (value === "discard") window.location.replace(`${prefix}/login`);
    });
    const wrapped: typeof fetch = (input, init) => {
      const raw = input instanceof Request ? input.url : String(input);
      const url = new URL(raw, window.location.href);
      return url.origin === window.location.origin && (url.pathname.startsWith(`${prefix}/api/`) || url.pathname.startsWith("/api/"))
        ? recover(input, init) : transport(input, init);
    };
    window.fetch = wrapped;
    return () => { if (window.fetch === wrapped) window.fetch = original; };
  }, [identity]);

  return <>
    {status && <p role="status" className="mx-auto max-w-7xl px-5 py-3 text-sm">
      {status === "restoring" ? "Restoring your session. Your draft is still here…"
        : status === "restored" ? "Session restored. You can continue your work."
        : status === "reconfirm" ? "Session restored. Review your draft and submit again to confirm."
          : "Your session changed or ended. Returning to sign-in…"}
    </p>}
    {status !== "discard" && <fieldset disabled={status === "restoring"} className="contents">{children}</fieldset>}
  </>;
}
