import Link from "next/link";
import { credentialLabels, type ExpiringCredential } from "../../credential-types";

export function ExpiringCredentials({ credentials }: { credentials: ExpiringCredential[] }) {
  return (
    <section className="space-y-2 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h2 className="text-lg font-semibold">Expiring in the next 30 days</h2>
      {!credentials.length ? <p>No credentials expiring soon.</p> : (
        <ul className="divide-y divide-[#dbe0d6]">
          {credentials.map((row) => {
            const name = [row.first_name, row.last_name].filter(Boolean).join(" ");
            return (
              <li key={row.id} className="space-y-1 py-3 text-sm">
                <Link href={`/credentials?employee=${row.employee_id}`} className="font-semibold underline">
                  {name ? `${name} (#${row.employee_id})` : `Employee #${row.employee_id}`}
                </Link>
                <p>{credentialLabels[row.credential_type]} expires <time dateTime={row.valid_to}>{row.valid_to}</time></p>
                <p className="font-medium text-amber-900">{row.warning}</p>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
