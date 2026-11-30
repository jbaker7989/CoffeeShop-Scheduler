import { fetchGateway } from "../../../auth-session";
import { CredentialList } from "../../../credential-list";
import type { Credential } from "../../../credential-types";

export default async function MyCredentials() {
  const response = await fetchGateway("/me/credentials");
  const credentials: Credential[] | null = response.ok ? (await response.json()).credentials : null;
  return (
    <section className="space-y-4 rounded-2xl border border-[#dbe0d6] bg-white p-5 sm:p-7">
      <h1 className="text-2xl font-semibold">My credentials</h1>
      {credentials ? <CredentialList credentials={credentials} /> : <p role="alert">Unable to load your credentials.</p>}
    </section>
  );
}
