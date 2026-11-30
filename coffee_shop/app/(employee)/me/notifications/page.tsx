import { requireArea } from "../../../auth-session";
import { Notifications } from "./notice";
import { readNotices } from "./read-notices";

export const instant = false;

export default async function NotificationPage() {
  await requireArea("employee");
  const notices = await readNotices();
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold">Notifications</h1>
      {notices ? <Notifications notices={notices} /> : <p role="status">Could not load notifications.</p>}
    </section>
  );
}
