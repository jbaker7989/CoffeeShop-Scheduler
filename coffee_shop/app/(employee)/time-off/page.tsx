import { TimeOffForm } from "./time-off-form";

export default function TimeOffPage() {
  return (
    <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">My time off</h1>
      <p className="text-sm text-[#55605a]">Request leave and track its approval. Approved leave is honoured the next time your schedule is generated.</p>
      <TimeOffForm />
    </section>
  );
}
