import { headers } from "next/headers";
import { tenantPrefix } from "./session-recovery";
import { redirect } from "next/navigation";
import { landingPathForRole } from "./auth-route";
import { readSession } from "./auth-session";

export const instant = false;

export default async function Home() {
  const prefix = tenantPrefix((await headers()).get("x-session-return") ?? "");
  redirect(prefix + landingPathForRole(await readSession()));
}
