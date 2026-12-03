import { cache } from "react";
import { fetchGateway } from "../../auth-session";
import type { ShiftClaim } from "../../open-shift-actions";

export const readApprovals = cache(async (): Promise<ShiftClaim[] | null> => {
  const response = await fetchGateway("/schedule/open-shift-claims").catch(() => null);
  if (!response?.ok) return null;
  const body: { claims?: ShiftClaim[] } | null = await response.json().catch(() => null);
  return Array.isArray(body?.claims) ? body.claims : null;
});
