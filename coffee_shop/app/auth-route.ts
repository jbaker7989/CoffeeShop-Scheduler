const PUBLIC_PATH = /^\/(?:login|session-refresh|api|auth|_next)(?:\/|$)/;
const STATIC_ASSET = /\.(?:avif|css|gif|ico|jpe?g|js|map|png|svg|txt|webp|woff2?|xml)$/;

// The manager route group has no URL segment. New pages are gated by default.
export function loginRedirectForPath(pathname: string, hasAccessCookie: boolean): string | null {
  const original = pathname;
  pathname = pathname.split("?")[0];
  const tenantPrefix = pathname.match(/^\/t\/[^/]+(?=\/|$)/)?.[0] ?? "";
  const path = pathname.slice(tenantPrefix.length) || "/";
  if (hasAccessCookie || path === "/" || PUBLIC_PATH.test(path) || STATIC_ASSET.test(path)) {
    return null;
  }
  return `${tenantPrefix}/session-refresh?returnTo=${encodeURIComponent(original)}`;
}

type RoleIdentity = { role: string; employee_id?: number | null };
export type ProtectedArea = "employee" | "manager";

const areaPath = { employee: "/me/schedule", manager: "/dashboard" } as const;

export function landingPathForRole(identity: RoleIdentity): string {
  if (identity.role === "staff" && Number.isInteger(identity.employee_id)) return areaPath.employee;
  if (identity.role === "manager" || identity.role === "owner") return areaPath.manager;
  return "/login";
}

export function redirectForArea(identity: RoleIdentity, area: ProtectedArea): string | null {
  const target = landingPathForRole(identity);
  return target === areaPath[area] ? null : target;
}
