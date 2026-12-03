import { cache } from "react";
import { fetchGateway } from "../../../auth-session";
import type { ClaimNotice, ScheduleNotice } from "./notice";

async function readInbox<T>(path: string): Promise<T[] | null> {
  try {
    const response = await fetchGateway(path);
    if (!response.ok) return null;
    const result = await response.json();
    return Array.isArray(result.notifications) ? result.notifications : null;
  } catch {
    return null;
  }
}

export const readNotices = cache(() => readInbox<ScheduleNotice>("/me/notifications"));
export const readClaimNotices = cache(() => readInbox<ClaimNotice>("/me/open-shift-notifications"));
