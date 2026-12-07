"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { credentialLabels } from "../../credential-types";

export function CredentialForm({ employeeId, employeeLabel }: { employeeId: number; employeeLabel?: string | null }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    setBusy(true);
    setError("");
    setSaved(false);
    try {
      const response = await fetch(`/api/employees/${employeeId}/credentials`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          credential_type: values.get("credential_type"),
          valid_from: values.get("valid_from"),
          valid_to: values.get("valid_to") || null,
          document_reference: values.get("document_reference") || null,
        }),
      });
      if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        throw new Error(typeof detail === "string" ? detail : detail?.[0]?.msg ?? "Unable to add credential.");
      }
      form.reset();
      setSaved(true);
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to add credential.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-3 rounded-lg border border-[#dbe0d6] p-4 sm:grid-cols-2">
      <h3 className="font-semibold sm:col-span-2">
        Add a credential{employeeLabel ? <span className="font-normal text-[#55605a]"> for {employeeLabel}</span> : null}
      </h3>
      <label className="grid gap-1 text-sm">
        Credential type
        <select name="credential_type" className="rounded border p-2">
          {Object.entries(credentialLabels).map(([type, label]) => <option key={type} value={type}>{label}</option>)}
        </select>
      </label>
      <label className="grid gap-1 text-sm">
        Document reference (optional)
        <input name="document_reference" maxLength={1000} className="rounded border p-2" />
      </label>
      <label className="grid gap-1 text-sm">
        Valid from
        <input name="valid_from" type="date" className="rounded border p-2" required />
      </label>
      <label className="grid gap-1 text-sm">
        Expiry date (optional)
        <input name="valid_to" type="date" className="rounded border p-2" aria-describedby="credential-expiry-help" />
      </label>
      <p id="credential-expiry-help" className="text-sm text-[#526052] sm:col-span-2">
        The expiry date is the first day the credential is invalid.
      </p>
      <button type="submit" disabled={busy}
        className="justify-self-start rounded bg-[#284b2e] px-4 py-2 text-white disabled:opacity-50">
        {busy ? "Saving…" : "Add credential"}
      </button>
      {saved && <p role="status">Credential added.</p>}
      {error && <p role="alert" className="text-red-800 sm:col-span-2">{error}</p>}
    </form>
  );
}
