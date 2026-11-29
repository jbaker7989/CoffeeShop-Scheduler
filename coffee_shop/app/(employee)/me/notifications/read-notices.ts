import { cache } from "react";
import { fetchGateway } from "../../../auth-session";
import type { ScheduleNotice } from "./notice";

export const readNotices = cache(async (): Promise<ScheduleNotice[] | null> => {
  try {
    const response = await fetchGateway("/me/notifications");
    if (!response.ok) return null;
    const result = await response.json();
    return result.notifications;
  } catch {
    return null;
  }
});
