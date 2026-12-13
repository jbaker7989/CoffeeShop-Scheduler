// CS-113: only allowlisted internal pages can survive a renewal boundary.
export const RETRY_TARGET = "/dashboard";
export const LOGIN_TARGET = "/login";
export const RECOVERY_LOOP_WINDOW_MS = 15_000;
export type SessionRecoveryAction = "retry" | "login";
export type RecoveryIdentity = {
  user_id: string; tenant_id: string; role: string; employee_id?: number | null;
};
export type RecoveryStatus = "restoring" | "restored" | "reconfirm" | "discard";

export function decideSessionRecovery(status: number, attempted: boolean): SessionRecoveryAction {
  return status === 200 && !attempted ? "retry" : "login";
}

const employeePages = ["/me", "/me/schedule", "/me/credentials", "/me/notifications",
  "/me/open-shifts", "/me/time-off", "/clock", "/timesheet", "/availability"];
const managerPages = ["/dashboard", "/schedule", "/attendance", "/credentials",
  "/open-shift-approvals", "/time-off"];

export function tenantPrefix(path: string): string {
  return path.match(/^\/t\/[a-z0-9][a-z0-9-]*(?=\/|$)/)?.[0] ?? "";
}

export function recoveryDestination(raw: string | null, prefix: string, me: RecoveryIdentity): string {
  const staff = me.role === "staff" && Number.isInteger(me.employee_id);
  const manager = me.role === "manager" || me.role === "owner";
  const fallback = prefix + (staff ? "/me/schedule" : manager ? RETRY_TARGET : LOGIN_TARGET);
  if (!raw || raw.length > 4096 || /[\\#\r\n]/.test(raw)) return fallback;
  const [path] = raw.split("?");
  if (tenantPrefix(path) !== prefix) return fallback;
  const page = path.slice(prefix.length);
  return (staff ? employeePages : manager ? managerPages : []).includes(page) ? raw : fallback;
}

// A completed attempt remains shared for the window, including failures. Retrying a write
// later is a fresh user action; recovery itself never calls its mutation again.
export function createSessionRenewal<T = RecoveryIdentity>(load: () => Promise<T | null>, now = Date.now) {
  let pending: Promise<T | null> | undefined;
  let started = -Infinity;
  return () => {
    if (!pending || now() - started >= RECOVERY_LOOP_WINDOW_MS) {
      started = now();
      pending = Promise.resolve().then(load).catch(() => null);
    }
    return pending;
  };
}

export function sameRecoveryIdentity(a: RecoveryIdentity, b: RecoveryIdentity): boolean {
  return a.user_id === b.user_id && a.tenant_id === b.tenant_id && a.role === b.role
    && (a.employee_id ?? null) === (b.employee_id ?? null);
}

export function createRecoveryFetch(
  transport: typeof fetch, renew: () => Promise<RecoveryIdentity | null>,
  before: RecoveryIdentity, status: (value: RecoveryStatus) => void,
): typeof fetch {
  let awaitingReconfirmation = false;
  return async (input, init) => {
    const response = await transport(input, init);
    const method = (init?.method ?? (input instanceof Request ? input.method : "GET")).toUpperCase();
    const raw = input instanceof Request ? input.url : String(input);
    if (response.ok && awaitingReconfirmation && method !== "GET" && method !== "HEAD") {
      awaitingReconfirmation = false;
      status("restored");
    }
    // The browser adapter passes only same-origin API requests. Sign-out never renews a session.
    if (response.status !== 401 || !raw.includes("/api/")
      || raw.split("?")[0].endsWith("/api/auth/logout")) return response;
    status("restoring");
    const after = await renew();
    if (!after || !sameRecoveryIdentity(before, after)) {
      status("discard");
      return response;
    }
    if (method === "GET" || method === "HEAD") {
      try {
        const retried = await transport(input, init);
        status(retried.status === 401 || retried.status === 403 ? "discard" : "restored");
        return retried;
      } catch (error) {
        status("discard");
        throw error;
      }
    }
    awaitingReconfirmation = true;
    status("reconfirm");
    return Response.json({ detail: {
      code: "session_recovered", message: "Session restored. Review your draft and submit again to confirm.",
    } }, { status: 409 });
  };
}

// Development tenant selectors stay on the public request, including existing clients
// whose API paths are relative to the origin. External services are never rewritten.
export function createTenantFetch(prefix: string, origin: string, transport: typeof fetch): typeof fetch {
  return (input, init) => {
    const url = new URL(input instanceof Request ? input.url : String(input), origin);
    if (prefix && url.origin === origin && url.pathname.startsWith("/api/")) {
      url.pathname = prefix + url.pathname;
      return transport(input instanceof Request ? new Request(url, input) : url, init);
    }
    return transport(input, init);
  };
}
