import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import { tenantPrefix } from "./session-recovery";
import { loginRedirectForPath, redirectForArea, type ProtectedArea } from "./auth-route";

type Session = {
  tenant_id: string;
  user_id: string;
  role: string;
  employee_id?: number;
  first_name?: string | null;
  last_name?: string | null;
  home_location_id?: number | null;
  timezone?: string;
};

const apiBaseUrl = process.env.API_BASE_URL ?? "http://localhost:8000";

export async function fetchGateway(path: string) {
  const requestHeaders = await headers();
  // Preserve duplicate access-cookie pairs so the gateway can reject ambiguous credentials.
  const accessCookies = requestHeaders.get("cookie")?.split(";")
    .map((pair) => pair.trim())
    .filter((pair) => pair.startsWith("access_token="))
    .join("; ");
  const publicHost = requestHeaders.get("host");
  const upstreamHeaders = new Headers();
  if (accessCookies) upstreamHeaders.set("Cookie", accessCookies);
  if (publicHost) upstreamHeaders.set("X-Forwarded-Host", publicHost);
  const prefix = tenantPrefix(requestHeaders.get("x-session-return") ?? "");
  const response = await fetch(`${apiBaseUrl}${prefix}${path}`, { cache: "no-store", headers: upstreamHeaders });
  if (response.status === 401) {
    const original = requestHeaders.get("x-session-return") ?? "/";
    redirect(loginRedirectForPath(original, false) ?? `${prefix}/session-refresh`);
  }
  return response;
}

export const readSession = cache(async (): Promise<Session> => {
  const response = await fetchGateway("/me");
  if (response.status === 403) {
    const prefix = tenantPrefix((await headers()).get("x-session-return") ?? "");
    redirect(`${prefix}/login`);
  }
  if (!response.ok) throw new Error("Unable to load the current session.");
  return response.json() as Promise<Session>;
});

export async function requireArea(area: ProtectedArea): Promise<Session> {
  const session = await readSession();
  const target = redirectForArea(session, area);
  if (target) {
    const prefix = tenantPrefix((await headers()).get("x-session-return") ?? "");
    redirect(prefix + target);
  }
  return session;
}
