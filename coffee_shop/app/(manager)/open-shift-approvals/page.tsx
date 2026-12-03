import { requireArea } from "../../auth-session";
import { OpenShiftApprovals } from "./open-shift-approvals";
import { readApprovals } from "./read-approvals";

export default async function OpenShiftApprovalsPage() {
  const [identity, claims] = await Promise.all([
    requireArea("manager"),
    readApprovals(),
  ]);
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold">Open-shift approvals</h1>
      {claims
        ? <OpenShiftApprovals claims={claims} timezone={identity.timezone ?? "UTC"} />
        : <p role="alert">Unable to load pending claims. Refresh to try again.</p>}
    </section>
  );
}
