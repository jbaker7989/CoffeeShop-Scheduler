import { ApprovalQueue } from "./approval-queue";

export default function ManagerTimeOffPage() {
  return (
    <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">Time-off requests</h1>
      <p className="text-sm text-[#55605a]">Approve or deny staff leave. An approval that collides with an already-published shift is flagged so you can re-publish.</p>
      <ApprovalQueue />
    </section>
  );
}
