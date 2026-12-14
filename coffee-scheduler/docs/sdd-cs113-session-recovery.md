# CS-113 — active workflow recovery (F61/F70)

## Description
Renew browser sessions without losing the permitted tenant workflow or replaying writes.
The gateway remains the authority for identity and membership. Return destinations use an
explicit page allowlist; query context is data, never a redirect authority.

## Acceptance criteria
- **F70.ac4**: A bookmark with an expired access cookie returns through refresh to its allowlisted tenant page with its store/date/week/filter query intact.
- **F70.ac5**: An invalid, external, encoded-separator, or foreign-tenant destination resolves to the current tenant's permitted landing page.
- **F61.ac9**: An expired write retains the mounted draft for the same user and displays a request to review and submit again.
- **F61.ac10**: Recovery never automatically replays a failed mutation.
- **F61.ac11**: Concurrent failures share one bounded refresh attempt per browser recovery window.
- **F61.ac12**: An unavailable, expired, or revoked refresh ends at tenant sign-in without another refresh loop.
- **F61.ac13**: A changed user, role, employee binding, or tenant discards the mounted draft and incompatible return state.

## Edge and adversarial cases
Missing cookies, network failure, rejected membership, repeated 401 after renewal, simultaneous
writes, development tenant prefixes, hostile URLs, query strings containing URL-shaped values,
and role changes between the failed request and canonical `/me` validation are covered.
No draft is persisted across sign-in; a failed renewal discards it rather than exposing it to
another user. Browser storage contains only refresh coordination timestamps/status, never credentials.

## Cross-references
CS-061a browser-cookie transport; CS-070 tenant authority; BUG-037 bounded renewal;
CS-113 active-workflow audit. No database or mutation endpoint changes.

## Expected outcome
Renewal restores the current permitted workflow and requires explicit resubmission of writes.

## Development-path integration discovered during CS-113
- **F70.ac6**: A validated tenant-prefixed return page dispatches to the corresponding existing Next page without dropping the browser's tenant prefix.
- **F61.ac14**: A development browser login or renewal scopes its refresh cookie to the resolver's canonical tenant-prefixed auth path.

The original development integration only rewrote dashboard pages and emitted a root auth-path
refresh cookie; browsers therefore withheld that cookie from tenant-prefixed refresh requests.
Keep the resolver's validated development prefix in request scope for cookie issuance, route
protected page rewrites after gateway rewrites, and carry the browser prefix into server and
client API requests. Root sign-in/landing requests retain this prefix. Production cookie paths
remain unchanged. This is a CS-113 integration defect; no migration is needed.

- **F61.ac15**: An idempotent API read denied by expired access is retried at most once after same-identity canonical renewal.
Read retries preserve the original request and query context; a second denial ends at sign-in.
A terminal identity-change/failure status cannot be overwritten by a later concurrent success.
