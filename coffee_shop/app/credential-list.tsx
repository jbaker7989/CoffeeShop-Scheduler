import { credentialLabels, type Credential } from "./credential-types";

export function CredentialList({ credentials }: { credentials: Credential[] }) {
  if (!credentials.length) return <p>No credentials on file.</p>;
  return (
    <ul className="divide-y divide-[#dbe0d6]">
      {credentials.map((row) => (
        <li key={row.id} className="space-y-1 py-3 text-sm">
          <p className="font-semibold">{credentialLabels[row.credential_type]}</p>
          <p>Valid from <time dateTime={row.valid_from}>{row.valid_from}</time></p>
          <p>{row.valid_to ? <>Expires <time dateTime={row.valid_to}>{row.valid_to}</time></> : "No expiry date"}</p>
          {row.document_reference && <p className="break-words">Document reference {row.document_reference}</p>}
          {row.warning && <p className="font-medium text-amber-900">{row.warning}</p>}
        </li>
      ))}
    </ul>
  );
}
