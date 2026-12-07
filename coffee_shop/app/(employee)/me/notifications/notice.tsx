"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

export type ScheduleNotice = {
  id: string; schedule_id: string; version: number; location_id: number;
  week_start: string; created_at: string; read_at: string | null;
};

export type ClaimNotice = {
  id: string; outcome: "rejected" | "withdrawn" | "expired"; created_at: string; read_at: string | null;
};

type NoticeKind = "schedule" | "claim";

// Closed envelope for unread, open envelope for read (Heroicons solid — filled, balanced).
function EnvelopeIcon({ read }: { read: boolean }) {
  return (
    <svg
      role="img"
      aria-label={read ? "Read" : "Unread"}
      className={`mt-0.5 h-5 w-5 flex-none ${read ? "text-[#9aa497]" : "text-[#284b2e]"}`}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden={false}
    >
      {read ? (
        <>
          <path d="M19.5 22.5a3 3 0 0 0 3-3v-8.174l-6.879 4.022 3.485 1.876a.75.75 0 0 1-.712 1.321l-5.683-3.06a1.5 1.5 0 0 0-1.422 0l-5.683 3.06a.75.75 0 0 1-.712-1.32l3.485-1.877L1.5 11.326V19.5a3 3 0 0 0 3 3h15Z" />
          <path d="M1.5 9.589v-.745a3 3 0 0 1 1.578-2.642l7.5-4.038a3 3 0 0 1 2.844 0l7.5 4.038A3 3 0 0 1 22.5 8.844v.745l-8.426 4.926-.652-.351a3 3 0 0 0-2.844 0l-.652.351L1.5 9.589Z" />
        </>
      ) : (
        <>
          <path d="M1.5 8.67v8.58a3 3 0 0 0 3 3h15a3 3 0 0 0 3-3V8.67l-8.928 5.493a3 3 0 0 1-3.144 0L1.5 8.67Z" />
          <path d="M22.5 6.908V6.75a3 3 0 0 0-3-3h-15a3 3 0 0 0-3 3v.158l9.714 5.978a1.5 1.5 0 0 0 1.572 0L22.5 6.908Z" />
        </>
      )}
    </svg>
  );
}

export function NotificationList({ notices, outcomes = [], dismiss, pending }: {
  notices: ScheduleNotice[]; outcomes?: ClaimNotice[];
  dismiss: (id: string, kind: NoticeKind) => void; pending?: string;
}) {
  const items = [
    ...notices.map((notice) => ({ kind: "schedule" as const, notice })),
    ...outcomes.map((notice) => ({ kind: "claim" as const, notice })),
  ].sort((left, right) => Date.parse(right.notice.created_at) - Date.parse(left.notice.created_at));
  if (!items.length) return <p className="text-sm">No notifications.</p>;
  return (
    <ul className="space-y-3">
      {items.map((item) => {
        const id = `${item.kind}:${item.notice.id}`;
        return (
          <li className="flex items-start gap-3 rounded-xl border border-[#dbe0d6] bg-white p-4" key={id}>
            <EnvelopeIcon read={item.notice.read_at !== null} />
            <div className="min-w-0 flex-1">
              {item.kind === "schedule" ? (
                <>
                  <p className="font-semibold">Schedule version {item.notice.version} published</p>
                  <p className="text-sm">
                    Store #{item.notice.location_id} · Week of <time dateTime={item.notice.week_start}>{item.notice.week_start}</time>
                  </p>
                </>
              ) : (
                <>
                  <p className="font-semibold">Open-shift claim {item.notice.outcome}</p>
                  <a className="text-sm underline" href="/me/open-shifts">View your claims</a>
                </>
              )}
              {item.notice.read_at === null && (
                <button
                  type="button" className="mt-2 text-sm text-[#284b2e] underline" disabled={pending !== undefined}
                  onClick={() => dismiss(item.notice.id, item.kind)}
                >
                  {pending === id ? "Marking as read…" : "Mark as read"}
                </button>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function Notifications({ notices, outcomes }: { notices: ScheduleNotice[]; outcomes: ClaimNotice[] }) {
  const router = useRouter();
  const [pending, setPending] = useState<string>();
  const [error, setError] = useState(false);

  async function dismiss(id: string, kind: NoticeKind) {
    setPending(`${kind}:${id}`);
    setError(false);
    try {
      const inbox = kind === "claim" ? "open-shift-notifications" : "notifications";
      const response = await fetch(`/api/me/${inbox}/${encodeURIComponent(id)}/read`, {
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
      <NotificationList notices={notices} outcomes={outcomes} pending={pending} dismiss={dismiss} />
    </>
  );
}
