import { AvailabilityForm } from "./availability-form";

export default function AvailabilityPage() {
  return (
    <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">My availability</h1>
      <AvailabilityForm />
    </section>
  );
}
