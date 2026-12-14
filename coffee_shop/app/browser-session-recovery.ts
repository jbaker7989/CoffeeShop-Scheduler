"use client";

import { createSessionRenewal, RECOVERY_LOOP_WINDOW_MS, type RecoveryIdentity } from "./session-recovery";

const renewals = new Map<string, () => Promise<boolean | null>>();

// Web Locks serializes rotation across tabs; the short-lived outcome lets a waiting tab
// validate the newly issued cookie without rotating the same refresh family again.
export async function renewBrowserSession(prefix: string, transport: typeof fetch = fetch): Promise<RecoveryIdentity | null> {
  let renew = renewals.get(prefix);
  if (!renew) {
    renew = createSessionRenewal(async () => {
      const rotate = async () => {
        const key = `cs113:renew:${prefix}`;
        try {
          const previous = JSON.parse(localStorage.getItem(key) ?? "null");
          if (previous && Date.now() - previous.at >= 0
            && Date.now() - previous.at < RECOVERY_LOOP_WINDOW_MS) return previous.ok === true;
        } catch { /* Storage is optional; the per-page promise still bounds attempts. */ }
        let ok = false;
        try {
          const response = await transport(`${prefix}/auth/browser/refresh`, {
            method: "POST", credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(10_000),
          });
          ok = response.status === 200;
        } finally {
          try { localStorage.setItem(key, JSON.stringify({ at: Date.now(), ok })); } catch { /* Optional storage. */ }
        }
        return ok;
      };
      const ok = typeof navigator !== "undefined" && navigator.locks
        ? await navigator.locks.request(`cs113:renew:${prefix}`, rotate) : await rotate();
      return ok || null;
    });
    renewals.set(prefix, renew);
  }
  if (!await renew()) return null;
  // Re-read membership for every failure, even when rotation is shared with another caller.
  // A role change during the coordination window must never reuse a cached identity.
  try {
    const response = await transport(`${prefix}/api/me`, {
      credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(10_000),
    });
    if (!response.ok) return null;
    const me = await response.json();
    return typeof me.user_id === "string" && typeof me.tenant_id === "string" && typeof me.role === "string"
      ? me as RecoveryIdentity : null;
  } catch {
    return null;
  }
}
