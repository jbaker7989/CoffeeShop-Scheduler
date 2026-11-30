import { fetchGateway } from "../../auth-session";
import { CredentialList } from "../../credential-list";
import type { Credential, ExpiringCredential } from "../../credential-types";
import { CredentialForm } from "./credential-form";
import { ExpiringCredentials } from "./expiring-credentials";

export default async function ManagerCredentials({ searchParams }: {
  searchParams: Promise<{ employee?: string }>;
}) {
  const { employee } = await searchParams;
  const employeeId = typeof employee === "string" && /^-?\d+$/.test(employee) ? Number(employee) : NaN;
  const validEmployeeId = Number.isInteger(employeeId) && employeeId >= -(2 ** 31) && employeeId < 2 ** 31;
  const [list, expiring] = await Promise.all([
    validEmployeeId ? fetchGateway(`/employees/${employeeId}/credentials`) : null,
    fetchGateway("/credentials/expiring?within=30"),
  ]);
  const credentials: Credential[] | null = list?.ok ? (await list.json()).credentials : null;
  const warnings: ExpiringCredential[] | null = expiring.ok ? (await expiring.json()).credentials : null;

  return (
    <div className="space-y-5">
      <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
        <h1 className="text-2xl font-semibold">Employee credentials</h1>
        <form className="flex flex-wrap items-end gap-3">
          <label className="grid gap-1 text-sm font-medium">
            Employee ID
            <input name="employee" type="number" min={-(2 ** 31)} max={2 ** 31 - 1} step={1}
              defaultValue={validEmployeeId ? employeeId : undefined} className="rounded border p-2" required />
          </label>
          <button className="rounded bg-[#284b2e] px-4 py-2 text-white">View credentials</button>
        </form>
        {employee !== undefined && !validEmployeeId && <p role="alert">Enter a valid employee ID.</p>}
        {list && !list.ok && <p role="alert">
          {list.status === 404 ? "Employee was not found." : "Unable to load employee credentials."}
        </p>}
        {credentials && (
          <>
            <CredentialList credentials={credentials} />
            <CredentialForm key={employeeId} employeeId={employeeId} />
          </>
        )}
      </section>
      {warnings ? <ExpiringCredentials credentials={warnings} /> : <p role="alert">Unable to load upcoming expiries.</p>}
    </div>
  );
}
