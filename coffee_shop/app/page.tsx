import { redirect } from "next/navigation";
import { landingPathForRole } from "./auth-route";
import { readSession } from "./auth-session";

export const instant = false;

export default async function Home() {
  redirect(landingPathForRole(await readSession()));
}
