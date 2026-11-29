import Link from "next/link";
import { requireArea } from "../../auth-session";

export const instant = false;

export default async function EmployeeHome() {
  const employee = await requireArea("employee");
  const name = [employee.first_name, employee.last_name].filter(Boolean).join(" ");

  return (
    <section className="rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">{name || "Employee profile"}</h1>
      <p className="mt-2 text-sm text-[#657064]">
        {employee.home_location_id == null ? "No home store assigned" : `Home store #${employee.home_location_id}`}
      </p>
      <Link className="mt-4 inline-block font-medium text-[#284b2e] underline" href="/availability">
        Edit availability
      </Link>
    </section>
  );
}
