"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { correctPunch, type Punch } from "../../attendance-api";

export function CorrectionForm({ punch }: { punch: Punch }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await correctPunch(punch, String(values.get("punched_at")), String(values.get("note")));
      setSaved(true);
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to correct punch.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details>
      <summary className="cursor-pointer text-[#284b2e] underline">Correct punch</summary>
      <form onSubmit={submit} className="my-2 grid gap-2 rounded border border-[#dbe0d6] p-3">
        <label className="grid gap-1">
          Corrected timestamp with UTC offset
          <input className="rounded border p-2" name="punched_at" defaultValue={punch.punched_at}
            required maxLength={64} />
        </label>
        <label className="grid gap-1">
          Reason
          <textarea className="rounded border p-2" name="note" maxLength={1000} required />
        </label>
        <button className="rounded bg-[#284b2e] px-3 py-1 text-white disabled:opacity-50" disabled={busy || saved}>
          Save correction
        </button>
        {saved && <p role="status">Correction saved.</p>}
        {error && <p role="alert" className="text-red-800">{error}</p>}
      </form>
    </details>
  );
}
