"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import {
  formatShiftTime, OpenShiftError, reviewClaimQuote, shiftAction,
  type OwnShiftClaim, type ShiftClaim, type ShiftOpening, type ShiftPreview,
} from "../../../open-shift-actions";

export function EmployeeOpenShiftList({ openings, claims, timezone }: {
  openings: ShiftOpening[];
  claims: OwnShiftClaim[];
  timezone: string;
}) {
  const router = useRouter();
  const active = useRef(false);
  const attempt = useRef<{ opening: string; quote: string | null; id: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ text: string; error: boolean }>();
  const [selection, setSelection] = useState<{ id: string; preview: ShiftPreview }>();
  const [pendingQuote, setPendingQuote] = useState<{ id: string; preview: ShiftPreview }>();

  async function run(action: () => Promise<void>) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      await action();
    } catch (error) {
      if (error instanceof OpenShiftError && error.code === "new_quote_required") {
        setSelection(undefined);
        setPendingQuote(undefined);
        attempt.current = null;
      }
      setFeedback({ text: error instanceof OpenShiftError ? error.message : "Connection lost. Please retry.", error: true });
    } finally {
      active.current = false;
      setBusy(false);
    }
  }

  async function preview(id: string) {
    const decision = await shiftAction<ShiftPreview>("/me/open-shifts/" + id + "/preview");
    setSelection({ id, preview: decision });
  }

  async function submit(id: string, decision: ShiftPreview) {
    let key = attempt.current;
    if (key?.opening !== id || key.quote !== decision.quote) {
      key = { opening: id, quote: decision.quote, id: crypto.randomUUID() };
      attempt.current = key;
    }
    const result = await shiftAction<ShiftClaim>("/me/open-shifts/" + id + "/claim", { request_id: key.id, quote: key.quote });
    attempt.current = null;
    setSelection(undefined);
    setFeedback({
      error: false, text: result.status === "confirmed" ? "Shift confirmed. Your published schedule has changed." : "Claim sent for approval.",
    });
    router.refresh();
  }

  async function withdraw(id: string) {
    await shiftAction("/me/open-shift-claims/" + id, undefined, "DELETE");
    setPendingQuote(undefined);
    setFeedback({ text: "Claim withdrawn.", error: false });
    router.refresh();
  }

  async function previewPending(id: string) {
    const preview = await reviewClaimQuote(id);
    setPendingQuote({ id, preview });
  }

  async function acknowledgePending(id: string, quote: string | null) {
    await reviewClaimQuote(id, { quote });
    setPendingQuote(undefined);
    setFeedback({ text: "Price acknowledged. Your claim is still pending approval.", error: false });
    router.refresh();
  }

  return (
    <div className="space-y-5">
      {feedback && <p role={feedback.error ? "alert" : "status"}>{feedback.text}</p>}
      <ul className="space-y-3">
        {openings.map((opening) => (
          <li key={opening.id} className="space-y-2 rounded-lg border border-[#dbe0d6] bg-white p-4">
            <h2 className="font-semibold">{opening.role} · Store {opening.location_id}</h2>
            <p>{formatShiftTime(opening.start_at, timezone)} – {formatShiftTime(opening.end_at, timezone)} ({timezone})</p>
            {selection?.id === opening.id ? (
              <>
                {selection.preview.premiums.map(([rule, amount]) => <p key={rule}>{rule}: ${amount} USD</p>)}
                <button type="button" disabled={busy} className="rounded bg-[#284b2e] px-3 py-2 text-white disabled:opacity-50"
                  onClick={() => void run(() => submit(opening.id, selection.preview))}>
                  {selection.preview.quote ? "Acknowledge premium and submit" : opening.mode === "approval" ? "Request approval" : "Claim shift"}
                </button>
              </>
            ) : <button type="button" disabled={busy} className="underline" onClick={() => void run(() => preview(opening.id))}>
              Review shift
            </button>}
          </li>
        ))}
      </ul>
      {!openings.length && <p>No shifts are available.</p>}
      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Your claims</h2>
        <ul className="space-y-2">
          {claims.map((claim) => (
            <li key={claim.id} className="rounded border border-[#dbe0d6] bg-white p-3">
              <p>Store {claim.location_id} · {formatShiftTime(claim.start_at, timezone)} · {claim.status}</p>
              {claim.status === "pending" && <>
                <p>Reservation expires {formatShiftTime(claim.expires_at, timezone)}.</p>
                {pendingQuote?.id === claim.id ? (
                  <>
                    {pendingQuote.preview.premiums.map(([rule, amount]) => <p key={rule}>{rule}: ${amount} USD</p>)}
                    {!pendingQuote.preview.premiums.length && <p>No premium applies to this claim.</p>}
                    <button type="button" disabled={busy} className="mr-4 underline"
                      onClick={() => void run(() => acknowledgePending(claim.id, pendingQuote.preview.quote))}>
                      Acknowledge current price
                    </button>
                  </>
                ) : (
                  <button type="button" disabled={busy} className="mr-4 underline"
                    onClick={() => void run(() => previewPending(claim.id))}>
                    Review current price
                  </button>
                )}
                <button type="button" disabled={busy} className="underline" onClick={() => void run(() => withdraw(claim.id))}>
                  Withdraw claim
                </button>
              </>}
              {claim.status === "confirmed" && (
                <Link href={{ pathname: "/me/schedule", query: { week: claim.week_start } }} className="underline">
                  View published schedule
                </Link>
              )}
            </li>
          ))}
        </ul>
        {!claims.length && <p>No claims yet.</p>}
      </section>
    </div>
  );
}
