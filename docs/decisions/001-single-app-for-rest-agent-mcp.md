# ADR-001: One backend app for REST, agent and MCP

- Status: Accepted
- Date: 2026-12-11

## Context

Japan Life Navi has three ways in: the REST API used by the web UI (`/api`), the Situation Planner agent, and the remote MCP server used by AI clients (`/mcp`). All three need the same things: retrieval, cited answers, the deadline engine, auth (OAuth 2.1 JWT with scopes), rate limits, audit logging and the database.

This is a one-person project with a fixed timeline (v1.0 by 2027-01-10) and a small AWS budget (about $60–90/month).

## Decision

Build **one FastAPI application** (`backend/app`) that serves:

- `/api/*`: REST routers
- `/mcp`: the MCP server (Streamable HTTP), mounted in the same app
- the LangGraph planner as an in-process library that REST and MCP both call

The same image runs as two ECS services: `api` (this app) and `worker` (ingestion jobs with a different entrypoint).

## Alternatives considered

1. **Separate services** for REST, agent and MCP. Each could scale and deploy on its own, but auth, config and observability would be duplicated, there would be more network hops and failure modes, and it would cost more on ECS. That isn't justified at this scale.
2. **A standalone MCP server that calls the REST API.** It keeps MCP thin, but adds a second auth hop, doubles latency, and splits audit logging across two services.

## Consequences

- One codebase, one image, one auth and rate-limit layer, shared tracing and logs.
- REST and MCP are thin adapters over the same core functions, so behaviour stays consistent and is tested once.
- A heavy agent run could slow REST requests. This is limited by the agent budgets (max tool calls, cost, 60 s) and CPU autoscaling on `api`.
- If MCP traffic grows a lot, `/mcp` can move into its own ECS service from the same image without changing code.
