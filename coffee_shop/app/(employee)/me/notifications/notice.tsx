"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

export type ScheduleNotice = {
  id: string; schedule_id: string; version: number; location_id: number;
  week_start: string; created_at: string; read_at: string | null;
};

export function NotificationList({ notices, dismiss, pending }: {
  notices: ScheduleNotice[]; dismiss: (id: string) => void; pending?: string;
}) {
  if (!notices.length) return <p className="text-sm">No schedule notifications.</p>;
  return (
    <ul className="space-y-3">
      {notices.map((notice) => (
        <li className="rounded-xl border border-[#dbe0d6] bg-white p-4" key={notice.id}>
          <p className="font-semibold">Schedule version {notice.version} published</p>
          <p className="text-sm">Store #{notice.location_id} · Week of <time dateTime={notice.week_start}>{notice.week_start}</time></p>
          {notice.read_at === null && (
            <button
              type="button" className="mt-2 text-sm text-[#284b2e] underline" disabled={pending !== undefined}
              onClick={() => dismiss(notice.id)}
            >
              {pending === notice.id ? "Marking as read…" : "Mark as read"}
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

export function Notifications({ notices }: { notices: ScheduleNotice[] }) {
  const router = useRouter();
  const [pending, setPending] = useState<string>();
  const [error, setError] = useState(false);

  async function dismiss(id: string) {
    setPending(id);
    setError(false);
    try {
      const response = await fetch(`/api/me/notifications/${encodeURIComponent(id)}/read`, {
        method: "POST", credentials: "same-origin", cache: "no-store",
      });
      if (response.status === 401) router.push("/session-refresh");
      else if (response.ok) router.refresh();
      else setError(true);
    } catch {
      setError(true);
    } finally {
      setPending(undefined);
    }
  }

  return (
    <>
      {error && <p className="text-sm" role="alert">Could not mark the notification as read. Try again.</p>}
      <NotificationList notices={notices} pending={pending} dismiss={dismiss} />
    </>
  );
}
