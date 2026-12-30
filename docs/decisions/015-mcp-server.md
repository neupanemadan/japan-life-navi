# ADR-015: MCP server at /mcp

- Status: accepted
- Date: 2026-12-30

## Context

Plan §12 and Day 20: the same services as `/api` are offered to MCP clients (Claude and
others) over Streamable HTTP at `/mcp`, with tools `search_official_info`, `ask`,
`get_checklist` and `get_source`, schemas from Pydantic, and authorization per the current
MCP specification. Day 21 adds the planner tool, a prompt, the audit log and the connection
from Claude through a tunnel.

Checked on 30 Dec 2026: the MCP Python SDK is at 2.4.1 (MIT), a new major version. `FastMCP`
is now `MCPServer`, and the SDK speaks protocol version 2026-07-28, where a request is one
self-contained POST, while still serving clients of earlier versions (initialize handshake).
For authorization the server is an OAuth 2.1 resource server: Protected Resource Metadata
(RFC 9728), and `401` with `WWW-Authenticate: Bearer resource_metadata="..."`.

## Decision

**One app.** `MCPServer` is built in `create_app` and mounted at `/` after the REST routers
(ADR-001), so it serves `/mcp` and `/.well-known/oauth-protected-resource/mcp`, while `/api`,
`/health` and `/docs` keep their routes. Its session manager runs in the app's lifespan.

**Stateless, JSON responses.** `stateless_http=True`, `json_response=True`: no server-side
MCP session, so any api container can answer any request behind a load balancer (plan §17).
The planner keeps its own state by `run_id` (ADR-011), so it does not need MCP sessions.

**Tools** call the same code as the REST routes and return the same Pydantic models
(`SearchResponse`, `AskResponse`, the checklist as `EventDetail` plus warnings and disclaimer),
so `tools/list` publishes input and output schemas and REST and MCP cannot drift. All are
marked read-only; `ask` is open-world because it may re-check cited pages on official sites.

| Tool | Scope | Returns |
|---|---|---|
| `search_official_info(query, lang?, topic?, limit?)` | `read` | passages with URL, agency, update and check dates |
| `ask(question, lang?, topic?)` | `read`, daily cap | cited answer, sources, warnings, disclaimer |
| `get_checklist(event, lang?)` | `read` | steps, office, rule in words, source, verified |
| `get_source(document_id)` | `read` | page text (≤ 20,000 characters), dates, a note that it is data |

`get_source` takes the `document_id` that search results and answer sources carry; the plan's
`source_id` would name a link-list row, which has no text of its own.

**Authorization.** The SDK's resource-server support with our verifier (ADR-014) behind a small
adapter:

- no or invalid token: `401` with `resource_metadata` pointing to
  `<PUBLIC_BASE_URL>/.well-known/oauth-protected-resource/mcp`;
- the metadata names the issuer as the authorization server and `read`, `plan` as scopes;
- every MCP request needs `read` (`403 insufficient_scope` otherwise); each tool checks its
  own scope again, then the rate limits and, for `ask`, the daily cap. A refusal there is a
  tool error with the wait time, so the model can tell the user.
- The audience is the same as for `/api` (`japan-life-navi-api`), checked by our verifier;
  the SDK's RFC 8707 resource check is off. `/api` and `/mcp` are one resource server.

**Errors.** Expected failures (unknown event, unknown page, answer model down, limits) are
`ToolError`s with a readable message; bad arguments are rejected by the schema; anything else
is a generic tool error with the trace only in the server log. Never a stack trace to the client.

**Hosts.** The SDK's DNS-rebinding protection stays on. Allowed: localhost and the host of
`PUBLIC_BASE_URL` (a tunnel or the domain); other `Host` headers get `421`.

**Prompt injection.** Tool results carry crawled text as data; the server instructions and
`get_source` say so, and nothing in a page changes what the server does (AGENTS.md rule 8).

## Alternatives

- **A separate MCP service**: a second deployable and a second copy of the services; ADR-001
  chose one app.
- **Stateful sessions**: needed only for server-to-client requests (sampling, elicitation),
  which these tools do not use, and they break behind several containers without sticky
  sessions.
- **The standalone `fastmcp` package (4.x)**: more features, but another dependency on top of
  the official SDK, which now has everything needed here.
- **RFC 8707 audience = the `/mcp` URL**: the strict reading of the spec. Keycloak does not
  bind tokens to a requested resource by default, and the URL changes with each tunnel. To be
  revisited with the production provider (Day 28).
- **Dynamic client registration**: depends on the identity provider (plan §13). Day 21
  documents a manual client for Claude if registration is not available.

## Consequences

- `PUBLIC_BASE_URL` must be the exact URL clients use, or the metadata and challenge point to
  the wrong place. Locally `http://localhost:<API_PORT>`; with a tunnel, the tunnel URL.
- The SDK (2.x) and the protocol change quickly; versions are recorded in the README.
- The plan's ADR numbers shift again: hosting is ADR-016.
