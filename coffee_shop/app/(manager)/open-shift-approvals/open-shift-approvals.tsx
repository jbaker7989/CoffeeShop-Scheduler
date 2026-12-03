"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { formatShiftTime, OpenShiftError, shiftAction, type ShiftClaim } from "../../open-shift-actions";

export function OpenShiftApprovals({ claims, timezone }: { claims: ShiftClaim[]; timezone: string }) {
  const router = useRouter();
  const active = useRef(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ text: string; error: boolean }>();

  async function decide(id: string, approve: boolean) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      const claim = await shiftAction<ShiftClaim>("/schedule/open-shift-claims/" + id + "/decision", { approve });
      setFeedback({ text: claim.status === "confirmed" ? "Claim approved and schedule published." : "Claim rejected.", error: false });
      router.refresh();
    } catch (error) {
      setFeedback({ text: error instanceof OpenShiftError ? error.message : "Connection lost. Please retry.", error: true });
    } finally {
      active.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      {feedback && <p role={feedback.error ? "alert" : "status"}>{feedback.text}</p>}
      {!claims.length && <p>No claims await approval.</p>}
      <ul className="space-y-3">
        {claims.map((claim) => (
          <li key={claim.id} className="space-y-2 rounded-lg border border-[#dbe0d6] bg-white p-4">
            <p className="font-semibold">Employee {claim.employee_id} · Store {claim.location_id}</p>
            <p>{formatShiftTime(claim.start_at, timezone)} – {formatShiftTime(claim.end_at, timezone)} ({timezone})</p>
            <p>Reservation expires {formatShiftTime(claim.expires_at, timezone)}.</p>
            <div className="flex gap-4">
              <button disabled={busy} type="button" className="rounded bg-[#284b2e] px-3 py-2 text-white disabled:opacity-50"
                onClick={() => void decide(claim.id, true)}>Approve and publish</button>
              <button disabled={busy} type="button" className="underline" onClick={() => void decide(claim.id, false)}>Reject</button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
