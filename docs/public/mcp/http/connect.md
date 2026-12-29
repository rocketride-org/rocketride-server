---
title: Connect a Client
sidebar_position: 1
description: Connect Claude, Cursor, VS Code or another MCP client to the RocketRide HTTP MCP server, with endpoint, authentication and OAuth details.
---

# Connect a Client

The endpoint is the same for every client:

```text
https://api.rocketride.ai/mcp
```

(Self-hosted: `http://<host>:5565/mcp` — see
[Self-hosting](/connect/mcp/http/self-hosting).)

## Setup

### Claude

In claude.ai and Claude Desktop, add RocketRide as a connector with the
endpoint URL. Claude Code signed in with the same claude.ai account already has
it: run `/mcp` and look for RocketRide. In an organization, use that one, so
your owner's tool settings apply. A RocketRide server you added in Claude Code
earlier hides that connector: find its name with `claude mcp list` and run
`claude mcp remove <name>` in each project where you added it (with
`--scope local`, `project` or `user` for each scope it is in). Only if you
cannot use a claude.ai connector, run
`claude mcp add --transport http rocketride --scope user https://api.rocketride.ai/mcp`.
[Set up Claude](/connect/mcp/http/claude) has the steps for each plan,
organization setup and sign-in fixes.

Run `/mcp` in Claude Code to sign in.

A team that cannot use a claude.ai connector can share the server by
committing a `.mcp.json` at the project root instead. Don't do this in an
organization that has the RocketRide connector: like any server added in
Claude Code, the project server hides the connector in that project, and your
owner's tool settings no longer apply there.

```json
{
	"mcpServers": {
		"rocketride": {
			"type": "http",
			"url": "https://api.rocketride.ai/mcp"
		}
	}
}
```

Claude Code lists it as a project server. Each teammate approves it once and
signs in with `/mcp`, so sign-ins stay per person.

### Cursor

[<img src="https://cursor.com/deeplink/mcp-install-dark.svg#gh-light-mode-only" alt="Add RocketRide to Cursor" width="126" height="28" />](https://cursor.com/install-mcp?name=rocketride&config=eyJ1cmwiOiJodHRwczovL2FwaS5yb2NrZXRyaWRlLmFpL21jcCJ9)
[<img src="https://cursor.com/deeplink/mcp-install-light.svg#gh-dark-mode-only" alt="Add RocketRide to Cursor" width="126" height="28" />](https://cursor.com/install-mcp?name=rocketride&config=eyJ1cmwiOiJodHRwczovL2FwaS5yb2NrZXRyaWRlLmFpL21jcCJ9)

1. Click **Add to Cursor** and confirm the install in Cursor. If the button
   does not open Cursor, use the
   [app link](cursor://anysphere.cursor-deeplink/mcp/install?name=rocketride&config=eyJ1cmwiOiJodHRwczovL2FwaS5yb2NrZXRyaWRlLmFpL21jcCJ9).
2. In Cursor, open **Customize > MCPs**, find `rocketride`, and turn it on if it
   is off. Sign in from there. The sign-in page opens in your browser, and you
   can create a RocketRide account on it. No key is needed.
3. Ask Cursor's agent "Which RocketRide components can I use?" It should call
   `search`, then `execute_read` with the `list_components` function, and list
   them.

If your team's admin limits which MCP servers you can use, see **Cursor
Enterprise** below.

**By hand.** Put this in `~/.cursor/mcp.json` for every project, or in
`.cursor/mcp.json` for one project:

```json
{
  "mcpServers": {
    "rocketride": {
      "url": "https://api.rocketride.ai/mcp"
    }
  }
}
```

Save the file, restart Cursor, and sign in the same way.

**Cursor CLI.** Cursor's CLI docs now point to the Grok Build CLI (`grok`).
It also loads a project's `.cursor/mcp.json`, so a project config from above
works as it is. Otherwise, add the server directly:

```bash
grok mcp add --transport http rocketride https://api.rocketride.ai/mcp
```

The sign-in opens in your browser the first time a RocketRide tool runs; in
the `/mcps` screen, `i` starts it by hand. To check, run
`grok mcp doctor rocketride`. On a machine with no browser, skip this command
and use the key form below.

With the older Cursor CLI (`agent`), run `agent mcp enable rocketride` and
`agent mcp login rocketride` after creating `~/.cursor/mcp.json`.

**No browser.** Use a RocketRide API key instead. On any computer with a
browser, create one on the **API Keys** page of your account in the RocketRide
web app. Then add a `headers` entry on the machine with no browser:

```json
{
  "mcpServers": {
    "rocketride": {
      "url": "https://api.rocketride.ai/mcp",
      "headers": {
        "Authorization": "Bearer rr_..."
      }
    }
  }
}
```

Keep the key out of files you commit. Put it in `~/.cursor/mcp.json`, or read
it from an environment variable with `"Bearer ${env:ROCKETRIDE_APIKEY}"`.
Cursor reads the variable when it starts, so restart Cursor after you set it.
The `${env:...}` form is Cursor's only. For the Grok CLI, add the server with
the header instead, in single quotes so Grok expands the variable, not your
shell (if you already added `rocketride` without it, run
`grok mcp remove rocketride` first):

```bash
grok mcp add --transport http rocketride https://api.rocketride.ai/mcp \
  --header 'Authorization: Bearer ${ROCKETRIDE_APIKEY}'
```

Grok reads the variable each time it starts, so set `ROCKETRIDE_APIKEY` in your
shell profile (for example `export ROCKETRIDE_APIKEY=rr_...` in `~/.zshrc`).

**Which variables you need.** For the hosted server, none beyond the key: send
it as the `Authorization: Bearer rr_...` header, from `ROCKETRIDE_APIKEY` where
your client supports reading a variable (Cursor and Grok above). The RocketRide
SDKs and CLI use `ROCKETRIDE_URI` for the engine address and `ROCKETRIDE_APIKEY`
for the key. The CLI's deploy commands use `ROCKETRIDE_DEPLOY_URI` and
`ROCKETRIDE_DEPLOY_APIKEY` instead and do not fall back to the first pair, so set
both pairs if you deploy from the CLI. There is no Anthropic or other model-provider variable to set for
MCP: a pipeline's model key is a connection. The model node names it in its
config (`"connection": "Anthropic"`), and you add one by that name in Settings >
Agent Connections.

**Cloud agents.** Cursor's hosted cloud agents do not read
`~/.cursor/mcp.json`. Add the server at
[cursor.com/agents](https://cursor.com/agents) and sign in there too. Cloud
agents keep their own sign-in.

**Cursor Enterprise.** If your team uses Cursor's
[MCP allowlist](https://cursor.com/docs/mcp#mcp-allowlist), an admin first adds
a URL entry for `https://api.rocketride.ai/mcp` under **Team Settings > MCP
Configuration**. Until then, Cursor blocks the server for members, unless the
admin also lets members add their own MCP servers.

### VS Code

Command Palette → **MCP: Add Server** → **HTTP** → enter the endpoint URL.

### Other clients

Any Streamable-HTTP MCP client works — current and older MCP protocol revisions
are negotiated on the same endpoint, so no version configuration is needed.
Clients on protocol 2026-07-28 can also get the server's own question before
destructive calls, MCP tasks for long pipe runs, and file transfers. Older
clients get the same tools. Their calls run without the server's question, a
long pipe run answers "running" after 45 seconds, and files go through an
upload link (see [Tools](/connect/mcp/http/tools#when-the-server-asks-first)).

## Authentication

Two credential shapes are accepted; everything else is rejected at the `/mcp`
boundary:

| Credential | Who uses it | How |
| --- | --- | --- |
| **OAuth access token** | Claude, ChatGPT, Cursor, VS Code, and other clients that sign in through the browser | Automatic. The client discovers the login flow from the endpoint itself (below) |
| **RocketRide API key** (`rr_...`) | Scripts, CI jobs, and any client that cannot open a browser | `Authorization: Bearer rr_...` |

PKCE exchange codes (`cd_`) are refused outright: one is minted for a single
OAuth exchange and consumed by it, so it identifies no caller and never grants
access to `/mcp`.

### How the OAuth flow bootstraps

OAuth clients need no pre-configuration beyond the URL:

1. The client `POST`s to `/mcp` with no credentials and receives a `401` whose
   `WWW-Authenticate` header names the resource-metadata URL.
2. `GET` that URL → the RFC 9728 document, which names the authorization
   server (`https://auth.rocketride.ai`).
3. The client fetches the authorization server's RFC 8414 metadata and runs a
   standard authorization-code + PKCE login.
4. It calls `/mcp` again with `Authorization: Bearer <access_token>`.

Users without a RocketRide account can sign up from the login screen and
continue through the same flow. On the hosted server (RocketRide Cloud), dynamic client registration is on at
`https://api.rocketride.ai/oauth/register`, so a client that supports dynamic
client registration registers itself the first time it connects, and you do
not need to request a client id. If your client cannot register itself,
[contact us](https://discord.gg/PMXrtenMsY) for a client id or use an API key
header instead.
Every client is a public client that uses PKCE; no client secret is issued.

Every request acts as the account behind the presented credential: tools see
that caller's own file store, deployments, connections, and run logs.

## Transport details

- **Streamable HTTP, stateless.** Each POST is independent — there is no
  `Mcp-Session-Id`, so load balancers need no sticky sessions.
- **Responses may stream.** Replies arrive as SSE frames inside the POST
  response; clients must accept both `application/json` and
  `text/event-stream` (every compliant Streamable-HTTP client does).
- **Not served:** the legacy HTTP+SSE transport (no separate `/sse` endpoint)
  and WebSocket upgrades on `/mcp` (refused with close code 1008). There is no
  event replay (`Last-Event-ID`) — the server keeps no session state to replay.
- **Rate limits per account.** One signed-in account may send 3,000 requests
  a minute to `/mcp`, and make 600 tool calls a minute. All of an account's API
  keys and OAuth tokens share one count. A request over the limit gets HTTP 429
  with `Retry-After` in seconds. A tool call over it does not run and returns
  `error_type: "RateLimited"` with the seconds to wait in `retry_after`. The
  limits are far above heavy use, several agents at once included; they stop a
  runaway loop. Counts are kept per engine process, and a request that fails
  sign-in is refused before it is counted.

## FAQ

**I get a 401 — is something broken?**
No — that is the discovery flow. A compliant client follows the
`WWW-Authenticate` header on the 401 to the OAuth metadata and starts the
login. If your client cannot do OAuth, use an API key header instead.

**Where do I get an OAuth client id?**
You do not need to ask for one on the hosted server (RocketRide Cloud). Compliant clients register automatically at
`https://api.rocketride.ai/oauth/register`. If registration fails with an
invalid redirect error, your client uses a callback address we have not added
yet: [contact us](https://discord.gg/PMXrtenMsY) with the redirect address, or
connect with an API key header instead.
