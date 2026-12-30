# ADR-014: Login, scopes and rate limits

- Status: accepted
- Date: 2026-12-30

## Context

Plan §11, §13 and Day 19: the API needs login before the MCP server (Day 20) and the web UI
(Days 23–24) can use it. Every `/api` route has a scope (`read`, `plan`, `admin`), planner runs
must belong to the user who started them, and per-user and per-client rate limits plus a daily
question cap protect the LLM budget. Errors are RFC 9457 problem+json; 429 carries
`Retry-After`.

The production identity provider (Auth0 or Cognito) is a [HUMAN] choice made on Day 28. Until
then everything must run locally without accounts, and the API must not depend on which
provider is chosen.

Versions: PyJWT 2.15 with `cryptography` (MIT / Apache-2.0); Keycloak 26.8.4 (Apache-2.0),
image `quay.io/keycloak/keycloak:26.8.4`.

## Decision

**The API is a resource server only.** It never sees passwords. It accepts
`Authorization: Bearer <JWT>` and checks:

- signature: RS256 only, key chosen by `kid` from the issuer's JWKS; `none` and HS256 are refused;
- `iss` = `OIDC_ISSUER`, `aud` contains `OIDC_AUDIENCE` (`japan-life-navi-api`);
- `exp`, `iat` and `sub` present; 30 s clock leeway.

The JWKS is cached for 10 minutes. A token with an unknown `kid` triggers a refetch, at most
every 30 s, so key rotation works without letting junk tokens hammer the issuer.

**Scopes and roles** come from the standard claims: `scope` (space-separated) and
`realm_access.roles`. `admin` needs both the `admin` scope and the `admin` role, so a client
asking for the scope is not enough.

| Scope | Routes |
|---|---|
| `read` | `/api/search`, `/api/ask`, `/api/life-events*` |
| `plan` | `/api/plan`, `/api/plan/{run_id}/answer`, `GET /api/plan/{run_id}` |
| `admin` (+ role) | `/api/admin/changes` |

`/health` and `/ready` stay open.

**Run ownership**: `agent_runs.user_id` is the token's `sub`. Another user's run is answered
with 404, the same as an unknown run, so run ids cannot be probed.

**Limits** in Redis, checked after the scope:

- token bucket per user (`RATE_LIMIT_PER_MINUTE`, default 30) and per client app
  (`azp`, `CLIENT_RATE_LIMIT_PER_MINUTE`, default 300), refilled continuously, updated in one
  Lua script so concurrent requests cannot overspend;
- daily question cap per user (`DAILY_QUESTION_LIMIT`, default 50): `/api/ask` and starting a
  plan count; answering a planner question does not. The day is the Tokyo day; `Retry-After`
  runs to Tokyo midnight.

If Redis is down the request is refused with 503 (fail closed), because the limits also guard
the LLM budget.

**Errors**: 401 without a token (`WWW-Authenticate: Bearer realm="japan-life-navi"`), 401
`error="invalid_token"`, 403 `error="insufficient_scope", scope="..."` (RFC 6750), 429 with
`Retry-After`, 503 when the keys or the limiter cannot be reached. All problem+json.

**Local identity provider**: Keycloak in Docker Compose (profile `auth`, port 8180), realm `jln`
imported from `infra/keycloak/jln-realm.json`:

- client scopes `read`, `plan` (default) and `admin` (optional);
- an audience mapper adds `japan-life-navi-api`;
- `jln-web`: public client, authorization code + PKCE (S256), for the web UI;
- `jln-dev`: public client with the password grant, for `make token` and curl, local only;
- users `alice` and `maintainer` (role `admin`), passwords public and local only;
- full scope off; the `admin` role is mapped to the clients explicitly.

`KC_HOSTNAME` is `http://localhost:8180`, so tokens name the same issuer whether they were
fetched from the host or inside Compose; the api fetches the JWKS at `http://keycloak:8080`.

**Switch**: `AUTH_ENABLED=false` makes every request a local "dev" user with all scopes (for
quick local work). The app refuses to start with it when `APP_ENV=prod`.

## Alternatives

- **Authlib or python-jose**: more than needed for checking tokens; python-jose is barely
  maintained. PyJWT has a JWKS key type, is small and maintained.
- **Token introspection on every request**: one network call per request and a dependency on
  the issuer being up; JWT checks are local after the JWKS is cached.
- **API keys for MCP clients**: the MCP specification uses OAuth for remote servers; one token
  type keeps one code path (Day 20 adds the protected resource metadata).
- **Auth0 or Cognito now**: needs an account ([HUMAN]) and is not needed to build or test.
  Both issue RS256 JWTs with a JWKS, so moving is a configuration change (issuer, audience,
  JWKS URL), plus a claim adapter if roles come in another claim.
- **Fixed-window counters**: simpler, but allow double bursts at window edges.
- **Fail open when Redis is down**: keeps the site up, but removes the cost guard.

## Consequences

- Every `/api` call needs a token; local curl uses `make token` (README).
- Existing runs keep `user_id = anonymous` and are not visible to logged-in users; the CLI still
  creates `anonymous` runs.
- The production provider must issue `scope` and an audience claim; roles may need an adapter
  (Day 28, hosting ADR).
- Redis becomes required for the API, not only the worker.
- The MCP server (Day 20) reuses the same verifier and scopes.
