# coffee-scheduler

Repo-wide conventions.

## Stack
- n8n (workflow orchestration / exported workflows in `n8n/`)
- LangGraph (agent orchestration graphs)
- A2A (agent-to-agent protocol; agent cards in `agents/*/agent_card.json`)

## Layer split
- **n8n** — triggers, external I/O, scheduled runs, human-in-the-loop glue.
- **LangGraph** — per-agent reasoning graphs and tool calls.
- **A2A** — contracts between agents (cards, auth, versioning).

## Data rules
- Source data lives in `data/` (roster, labor_rules, labor_standards, weather, school calendar).
- Agents never hardcode legality; see `agents/labor_compliance`.

## Test commands
- `npm test`
- `npm run lint`
- `npx tsc --noEmit`

## Manager UI session and test rules
- The backend remains the authority for token validity, membership, and logout revocation. Cookie presence in middleware is only a navigation hint; never treat it as authentication.
- Keep auth requests same-origin and cookie credentials explicit. Logout must call the server endpoint before redirecting; do not rely on deleting a browser cookie alone to invalidate a session.
- Never place access or refresh tokens in URLs, local storage, or client-visible response data for browser-cookie flows. Preserve fixed redirect targets; do not accept arbitrary `returnTo` URLs without validation.
- Run `npm test`, `npm run lint`, and `npx tsc --noEmit` for UI changes. Report failures and skipped checks explicitly.

<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->
