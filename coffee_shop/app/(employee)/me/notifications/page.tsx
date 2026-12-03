import { requireArea } from "../../../auth-session";
import { Notifications } from "./notice";
import { readClaimNotices, readNotices } from "./read-notices";

export const instant = false;

export default async function NotificationPage() {
  await requireArea("employee");
  const [notices, claims] = await Promise.all([readNotices(), readClaimNotices()]);
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold">Notifications</h1>
      {(notices === null || claims === null) && <p role="status">Could not load all notifications.</p>}
      {(notices || claims) && <Notifications notices={notices ?? []} outcomes={claims ?? []} />}
    </section>
  );
}
