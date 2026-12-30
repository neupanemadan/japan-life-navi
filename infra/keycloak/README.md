# Local Keycloak realm (ADR-014)

`jln-realm.json` is imported when the `keycloak` service starts (`make up`). It is for local
development and tests only: the users and passwords below are public and must never be used
anywhere else. Production uses a hosted identity provider (decided on Day 28).

| | |
|---|---|
| Realm | `jln`, issuer `http://localhost:8180/realms/jln` (the tunnel URL after `make connector-on`) |
| Scopes | `read` and `plan` by default; `admin` on request (also needs the `admin` role) |
| Audience | `japan-life-navi-api` |
| `jln-web` | Public client for the web app: authorization code + PKCE (S256) |
| `jln-dev` | Public client with the password grant, for `make token` and curl |
| `claude-connector` | Public client for Claude as a custom connector: authorization code + PKCE, redirect `https://claude.ai/api/mcp/auth_callback` (and loopback ports for Claude Code); `read` and `plan` only. See `docs/connect-claude.md` |
| `alice` / `alice-local-only` | A normal user |
| `maintainer` / `maintainer-local-only` | A user with the `admin` role |

The import runs only when the realm does not exist yet. After changing this file, drop the
realm: `docker compose --profile auth rm -sf keycloak && make up`.
