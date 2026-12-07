import { fetchGateway } from "../../auth-session";
import { CredentialList } from "../../credential-list";
import type { Credential, ExpiringCredential } from "../../credential-types";
import { CredentialForm } from "./credential-form";
import { EmployeePicker } from "./employee-picker";
import { ExpiringCredentials } from "./expiring-credentials";

type Roster = { employee_id: number; first_name: string | null; last_name: string | null };

export default async function ManagerCredentials({ searchParams }: {
  searchParams: Promise<{ employee?: string }>;
}) {
  const { employee } = await searchParams;
  // Employee IDs are non-negative; a negative or malformed selection is rejected.
  const requested = typeof employee === "string" && /^\d+$/.test(employee) ? Number(employee) : NaN;
  const requestedValid = Number.isInteger(requested) && requested >= 0 && requested < 2 ** 31;

  const roster = await fetchGateway("/employees");
  const employees: Roster[] = roster.ok ? (await roster.json()).employees : [];
  // The roster arrives ascending by employee_id, so the first entry is the lowest ID.
  const lowestId = employees[0]?.employee_id;
  // Default to the lowest employee ID when no valid employee is selected.
  const employeeId = requestedValid ? requested : lowestId ?? NaN;
  const validEmployeeId = Number.isInteger(employeeId) && employeeId >= 0 && employeeId < 2 ** 31;

  const [list, expiring] = await Promise.all([
    validEmployeeId ? fetchGateway(`/employees/${employeeId}/credentials`) : null,
    fetchGateway("/credentials/expiring?within=30"),
  ]);
  const credentials: Credential[] | null = list?.ok ? (await list.json()).credentials : null;
  const warnings: ExpiringCredential[] | null = expiring.ok ? (await expiring.json()).credentials : null;
  const selected = employees.find((person) => person.employee_id === employeeId);
  const selectedLabel = selected
    ? `#${selected.employee_id} · ${[selected.first_name, selected.last_name].filter(Boolean).join(" ") || "—"}`
    : null;

  return (
    <div className="space-y-5">
      <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
        <h1 className="text-2xl font-semibold">Employee credentials</h1>
        <div className="flex flex-wrap items-end gap-3">
          <EmployeePicker employees={employees} selected={validEmployeeId ? employeeId : null} />
        </div>
        {!roster.ok && <p role="alert">Unable to load the employee roster.</p>}
        {employee !== undefined && !requestedValid && <p role="alert">Enter a valid employee ID.</p>}
        {list && !list.ok && <p role="alert">
          {list.status === 404 ? "Employee was not found." : "Unable to load employee credentials."}
        </p>}
        {credentials && (
          <>
            {selectedLabel && (
              <p className="text-sm font-medium text-[#55605a]">Showing credentials for <span className="text-foreground">{selectedLabel}</span></p>
            )}
            <CredentialList credentials={credentials} />
            <CredentialForm key={employeeId} employeeId={employeeId} employeeLabel={selectedLabel} />
          </>
        )}
      </section>
      {warnings ? <ExpiringCredentials credentials={warnings} /> : <p role="alert">Unable to load upcoming expiries.</p>}
    </div>
  );
}
