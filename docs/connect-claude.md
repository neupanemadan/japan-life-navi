# Connect Claude to your local Japan Life Navi

This guide connects Claude (claude.ai or the Claude desktop app) to the MCP server running on
your laptop, so Claude can call `plan_my_situation`. It takes about 15 minutes.

Claude connects from Anthropic's servers, not from your laptop. So both the API and Keycloak
(the login page) need a public HTTPS address. We use two free Cloudflare quick tunnels; they
need no account, and their addresses change each time you start them.

**While the tunnels run, anyone with the URLs can reach the login page and the API.** Login
is still required for every tool, and the test passwords below are public, so only run the
tunnels while you test, and stop them afterwards (step 7).

## 1. Install cloudflared (once)

```bash
brew install cloudflared
cloudflared --version
```

## 2. Start the app

```bash
make up                      # Postgres, Redis, Ollama, Keycloak, api, worker
make llm                     # once: the local planner model (qwen2.5:7b)
```

If you changed `infra/keycloak/jln-realm.json` since Keycloak last started (Day 21 adds the
`claude-connector` client), re-import the realm first:

```bash
docker compose --profile auth rm -sf keycloak && make up
```

## 3. Open two tunnels

Use two terminal windows and leave them open. Use your own `API_PORT` (8000 by default; check
`.env`):

```bash
cloudflared tunnel --url http://localhost:8010     # window 1: the api
cloudflared tunnel --url http://localhost:8180     # window 2: Keycloak
```

Each prints a line like `https://random-words.trycloudflare.com`. Copy both.

## 4. Point the app at the tunnel URLs

In a third window:

```bash
make connector-on API_URL=https://<api tunnel> AUTH_URL=https://<keycloak tunnel>
```

This restarts Keycloak and the api, so that:
- the login issuer is the Keycloak tunnel URL;
- the MCP resource is `<api tunnel>/mcp`;
- the api accepts that host name.

It prints the URL to give Claude. Check it from outside your laptop:

```bash
curl -s https://<api tunnel>/.well-known/oauth-protected-resource/mcp
# {"resource":"https://<api tunnel>/mcp","authorization_servers":["https://<keycloak tunnel>/realms/jln"],...}
```

## 5. Add the connector in Claude

1. Open https://claude.ai/customize/connectors (or Settings → Connectors in the desktop
   app). Click **+ Add**, then **Add custom connector**.
2. **Name:** `Japan Life Navi (local)`. **URL:** `https://<api tunnel>/mcp`, exactly as
   printed, including `/mcp`.
3. **Sign-in method:** OAuth → **Your own OAuth client**.
   - Client ID: `claude-connector`
   - Client secret: leave empty (it is a public client with PKCE)
4. Click **Connect**. A Keycloak page opens: sign in as `alice` / `alice-local-only`.
5. Back in Claude, the connector shows 6 tools and 1 prompt.

Keycloak also offers automatic registration (DCR), but it refuses anonymous registrations
from unknown hosts. Pick "Your own OAuth client" and use `claude-connector`.

## 6. Try it, and record the GIF

Start a new chat, turn on the connector (the **+** button → Connectors), and ask:

> I leave my company on 31 Jan 2027, go to Nepal for 2 months, and start a new job on
> 1 Mar 2027. What do I need to do, and by when?

Claude calls `plan_my_situation`. When it needs a fact, it asks you; your answer goes to
`answer_plan_question`. The result is a dated list with offices and source links. Every step
shows as "unverified" until the 12 draft rules are reviewed (#30).

You can also pick the prompt **Plan my move between jobs** from the **+** menu.

**GIF:** on macOS press **Shift-Cmd-5**, choose "Record Selected Portion", and record from the
question to the finished plan. Convert it with any GIF tool and save it as
`docs/images/claude-connector.gif`.

To see what happened on the server:

```bash
docker compose exec db psql -U jln -c \
  "select ts, tool, status, latency_ms, client_id from audit_log order by id desc limit 10;"
docker compose exec db psql -U jln -c \
  "select id, client, status, tokens, latency_ms from agent_runs order by created_at desc limit 3;"
```

## 7. Stop

1. Press Ctrl-C in both tunnel windows.
2. Switch back to localhost: `make connector-off`.
3. In Claude, disconnect or remove the connector. The tunnel URLs will not work again anyway.

## If something goes wrong

| What you see | Why | Fix |
|---|---|---|
| Claude: "couldn't connect" before any login page | Wrong URL, or `connector-on` not run with the current tunnel URLs | Check step 4's `curl`; the URL must end in `/mcp` |
| Keycloak: "Invalid parameter: redirect_uri" | The realm was imported before Day 21 | Re-import the realm (step 2) |
| Keycloak: "Client not found" | Same as above | Same as above |
| Login works, then every tool fails with 401 | The token's issuer is not the tunnel URL | Run `make connector-on` again with both URLs |
| `[forbidden] This tool needs the 'plan' scope` | The token has only `read` | Remove the connector and connect again |
| `[unavailable] The planner cannot read the situation` | Ollama or the model is not running | `make up` and `make llm` |
| `[rate_limited]` or `[daily_limit]` | Limits from ADR-014 (30 a minute, 50 questions a day) | Wait, or raise them in `.env` for testing |
