# ADR-016: Web app: stack, login, languages and the streamed Ask page

- Status: accepted
- Date: 2027-01-02 (Day 23)

## Context

Plan §14 asks for a web app with these pages: Login, Ask, Plan, Sources and About. It must
be in English and Japanese, accessible, and have loading, error and empty states. The plan's
stack is React + TypeScript + Vite, TanStack Query, shadcn/ui and an OIDC client with PKCE.
Day 23 builds the setup, login and the Ask page with a "streamed answer".

Three facts shaped the choices:
- The answer pipeline checks every claim against its sources after the model writes, and
  drops unsupported claims (ADR-009).
- TypeScript 7 (the native compiler) is current.
- The API is a separate origin from the web app in production.

## Decision

**Stack (versions checked 2 Jan 2027):**

| Part | Choice |
|---|---|
| Build | Vite 8.4 |
| UI | React 19.3 |
| Type check | TypeScript 7.1 (`tsc --noEmit`) |
| Data | TanStack Query 5.109 |
| Login | `react-oidc-context` 3.3 on `oidc-client-ts` 3.5 |
| Pages | React Router 8.5 |
| Styling | Tailwind CSS 4.3 |
| Tests | Vitest 5.1, Testing Library, jsdom |

Everything is pinned exactly in `frontend/package.json`, and `npm audit` is clean.

**No ESLint for now.** `typescript-eslint` supports TypeScript only below 6.1. Type checking
with `noUnused*` and `noUncheckedIndexedAccess` covers the main risks. We add a linter when
one supports TypeScript 7.

**Components written in the repo.** The few parts needed now (buttons, cards, badges,
alerts) are small Tailwind components in `src/components`, written in the shadcn/ui style:
the code lives in the repo, with no component library at runtime. The shadcn/ui CLI can add
harder parts, such as dialogs, when a page needs them.

**Languages.** The UI text is a typed dictionary (`src/i18n/messages.ts`):
- Japanese must have every English key, or `tsc` fails.
- The choice is saved in the browser, and `<html lang>` follows it.
- Dates are shown in Tokyo time.
- Questions are sent in the UI language.

The dictionary avoids an i18n library: two languages and no plural rules don't need one.

**Login.**
- Authorization code + PKCE with the public client `jln-web` (ADR-014).
- Tokens are kept in `sessionStorage` (this tab only) and renewed with the refresh token.
- The code and state are removed from the address bar after sign-in.
- Production sets `VITE_OIDC_AUTHORITY` and `VITE_OIDC_CLIENT_ID` at build time.

**Streaming progress, not words.** `POST /api/ask/stream` sends Server-Sent Events:
- a `stage` event when each step starts: `searching`, `writing` (with the passage count) and
  `checking` (with the claim count, only when the citation check is on);
- then one `answer` event, with the same body as `POST /api/ask`, or one `error` event in
  problem form.

Streaming the model's words would show claims that the check may then remove. So the page
shows what the system is doing, and shows the answer only after it is checked.
- The request is a POST with a bearer token, which `EventSource` cannot send, so the web
  app reads the stream with `fetch`.
- The stream opens its own database session, because a streamed body outlives the
  request's dependencies.
- If the client goes away, the work is cancelled.

**One origin locally.** The Vite dev server (port 3000, the client's redirect URI) proxies
`/api` to the backend, so no CORS is needed. Production will serve the app and the API
behind one CloudFront domain, or add CORS; that is decided with hosting (ADR-017).

**Sample pages for local use.** `make sample-data` loads the test pages into an empty dev
database, so login → ask → cited answer can be tried before the real link list (#22).
- It refuses to run in production, or when real sources exist.
- The sample URLs are made up, so the fetcher refuses them (`is_fetchable_url`): the daily
  crawl and the freshness re-check never request them.

## Alternatives

- **Stream the model's words.** This feels faster, but unchecked claims would appear and
  then vanish. It could be added later for the draft only, clearly marked as unchecked.
- **WebSockets.** Two-way, which this doesn't need; SSE works through proxies and load
  balancers as plain HTTP.
- **TypeScript 6.0 with ESLint.** This gives a linter today, but starts the project on the
  old compiler.
- **i18next / react-i18next.** More features (plurals, lazy loading) than two fixed
  dictionaries need.
- **Tokens in memory only.** Safer against XSS, but a reload means a new sign-in. We keep
  `sessionStorage` and add a strict Content Security Policy with hosting (M4).

## Consequences

- `/api/ask` and `/api/ask/stream` share the same limits and the daily cap (both count as a
  question).
- The web app has its own CI job: type check, tests, production build.
- The hosting ADR becomes ADR-017.
- A Content Security Policy and the production origin setup are open items for M4.
