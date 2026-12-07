"use client";

import { useRouter } from "next/navigation";

type Person = { employee_id: number; first_name: string | null; last_name: string | null };

// Selecting an employee loads their credentials immediately, so the "Add a credential" form always
// targets the employee shown — no separate "view" step to get out of sync.
export function EmployeePicker({ employees, selected }: {
  employees: Person[];
  selected: number | null;
}) {
  const router = useRouter();
  return (
    <label className="grid gap-1 text-sm font-medium">
      Employee
      <select
        className="rounded border p-2"
        value={selected ?? ""}
        disabled={employees.length === 0}
        onChange={(event) => {
          if (event.target.value) router.push(`/credentials?employee=${encodeURIComponent(event.target.value)}`);
        }}
      >
        {employees.length === 0 && <option value="" disabled>No employees</option>}
        {employees.map((person) => (
          <option key={person.employee_id} value={person.employee_id}>
            #{person.employee_id} · {[person.first_name, person.last_name].filter(Boolean).join(" ") || "—"}
          </option>
        ))}
      </select>
    </label>
  );
}
