---
description: "Agent guide to integrations: how MCP clients, webhooks, n8n and other systems reach a running RocketRide pipeline, and how pipelines call out."
---

# RocketRide Integrations Guide

How the outside world reaches RocketRide pipelines — and how pipelines reach out.

Every integration below drives a **running pipeline**: author the `.pipe` file first
(ROCKETRIDE_PIPELINES.md), start it (IDE, SDK, or CLI), then connect the outside system.
Driving pipelines from your own code is covered by ROCKETRIDE_python_API.md /
ROCKETRIDE_typescript_API.md; this guide covers everything that is *not* your own SDK
code.

## Integration map

| You want to... | Mechanism | Section |
|---|---|---|
| Let Claude / Cursor / any MCP client that supports Streamable HTTP build, run and observe pipelines | built-in MCP server (`/mcp` on the engine) | §MCP |
| Keep using the older stdio package | `rocketride-mcp` (deprecated) | §MCP, "Deprecated: the `rocketride-mcp` stdio package" |
| Trigger a pipeline from any external system over HTTP | `webhook` source node + POST | §Webhooks |
| Call a pipeline from an n8n workflow | n8n HTTP Request node → webhook source | §n8n — Calling RocketRide from n8n |
| Trigger an n8n workflow (or any of n8n's 1000+ apps) from a pipeline | `tool_n8n` node | §n8n — Calling n8n from a pipeline |
| Put a Telegram bot in front of a pipeline | `telegram` source node | §Telegram |
| Call an external HTTP API (including your own) mid-pipeline | `tool_http_request` (agent tool) or `tool_n8n` (pipeline step) | §External HTTP APIs |
| Smoke-test a pipeline from CI | `rocketride` CLI + API key secret | §CI smoke tests |

---

## MCP: the built-in MCP server

RocketRide has a built-in MCP server. It uses Streamable HTTP, is stateless, and serves
five tools: `search`, `execute_read`, `execute_write`, `execute_destructive` and
`upload_file`. `search` finds the RocketRide function or published pipe for a task, and
the execute tools run it. Any MCP client that supports Streamable HTTP can connect.

| Where | Address |
|---|---|
| Hosted (RocketRide Cloud) | `https://api.rocketride.ai/mcp` |
| Self-hosted engine, same machine as the client | `http://localhost:5565/mcp` |
| Self-hosted engine, other machines (behind a TLS proxy) | `https://<host>/mcp` |

### Sign in

Two ways to authenticate:

- **Browser OAuth (hosted server).** A client that supports MCP OAuth follows the 401
  response to the sign-in page and completes the login on first connect. A self-hosted
  engine that is not bound to localhost needs `MCP_EXPECTED_AUDIENCE` set before it
  accepts OAuth tokens.
- **API key header.** Send `Authorization: Bearer rr_...` for clients that cannot do OAuth.

### Claude Code

```bash
claude mcp add --transport http rocketride https://api.rocketride.ai/mcp
```

Claude Code then shows the server as needing authentication until you finish the browser
sign-in.

### Claude Desktop and claude.ai

Add a custom connector (Settings, Connectors, Add custom connector) and enter the endpoint
URL. Complete the OAuth flow on first use.

### Cursor

Add to `.cursor/mcp.json` in your workspace. The hosted server needs no key here, because
sign-in happens in the browser:

```json
{
	"mcpServers": {
		"rocketride": {
			"url": "https://api.rocketride.ai/mcp"
		}
	}
}
```

If you need an API key header instead, add a `headers` entry:

```json
{
	"mcpServers": {
		"rocketride": {
			"url": "https://api.rocketride.ai/mcp",
			"headers": { "Authorization": "Bearer rr_..." }
		}
	}
}
```

Keep the key out of files that are committed: put it in your user-level config or in an
environment variable your client expands.

### Self-hosted engine

Point the same client config at your engine: `http://localhost:5565/mcp` (or
`http://127.0.0.1:5565/mcp`) when the engine runs on the same machine as the client, or
`https://<host>/mcp` behind a TLS proxy for any other host. Use plain `http://` only for
`localhost` or `127.0.0.1`, because a Bearer key sent over `http://` to another host is
unencrypted. Three rules apply:

1. On an engine not bound to localhost (the Docker image is one), an API key must start
   with `rr_`. This does not apply on a localhost bind.
2. Set `RR_MCP_ENGINE_URI` on the engine so tool calls reach it. For an engine in Docker on
   the same machine as the client, use `RR_MCP_ENGINE_URI=ws://127.0.0.1:5565`. For an engine
   reached from other machines, put it behind a TLS proxy and use
   `RR_MCP_ENGINE_URI=wss://<public host>`. The MCP server refuses to start if
   `RR_MCP_ENGINE_URI` is an unencrypted address (`ws://` or `http://`) for any host that is
   not a loopback address (`localhost`, `127.0.0.1`, `::1`). A LAN address of the
   engine's own machine is refused too. It is the engine's own setting: `ROCKETRIDE_URI` is
   what a client reads. Engine images before 4.0 read it as `ROCKETRIDE_URI`; on image 3.6.0
   and earlier, with neither it nor `MCP_RESOURCE_IDENTIFIER` set, MCP tool calls connect to
   RocketRide Cloud, where they fail with `Invalid or revoked API key`.
3. `RR_MCP_ENGINE_URI` and `MCP_RESOURCE_IDENTIFIER` are not interchangeable.
   `MCP_RESOURCE_IDENTIFIER` is the public URL of your `/mcp` endpoint. For OAuth sign-in on
   a self-hosted engine it must equal that URL exactly. `MCP_EXPECTED_AUDIENCE` is also
   needed, but only when the engine is not bound to localhost. API key sign-in needs neither
   to sign in.
4. Upload links follow `MCP_RESOURCE_IDENTIFIER`, never `RR_MCP_ENGINE_URI`. The link
   `upload_file` returns (`upload_url`) names the MCP server's own address. With only
   `RR_MCP_ENGINE_URI=wss://<public host>` set, tool calls reach the engine but the link
   still names this machine (for the Docker image, `http://127.0.0.1:5565`), so a client
   elsewhere sends its upload to itself. For clients on other machines also set
   `MCP_RESOURCE_IDENTIFIER=https://<public host>/mcp`, whichever way they sign in, on an
   engine that is not bound to localhost: an engine bound to localhost always names
   `http://127.0.0.1:<port>`.

A reverse proxy in front of an engine bound to localhost makes remote callers look local:
`upload_file` then downloads attached files from any address, private ones included, for anyone
with a valid key. Behind a proxy, run the engine on a bind that is not localhost, so downloads
reach public addresses only. Then limit the engine port to the proxy with a host firewall
or a private network; otherwise clients can reach the engine directly and skip the TLS
proxy and its access rules.

More: https://docs.rocketride.ai/connect/mcp/http/ and
https://docs.rocketride.ai/connect/mcp/http/self-hosting/.

### Deprecated: the `rocketride-mcp` stdio package

The older `rocketride-mcp` package (`pip install rocketride-mcp`, Python 3.10+) is
deprecated; prefer the built-in server above. It runs over stdio, exposes your running
pipelines as tools that take a single `filepath` argument, and is configured only by
environment variables. Full reference: https://docs.rocketride.ai/connect/mcp/stdio/

| Variable | Required | Description |
|---|---|---|
| `ROCKETRIDE_URI` | Yes | WebSocket URI of the engine, e.g. `ws://localhost:5565` |
| `ROCKETRIDE_AUTH` | Yes* | API key / auth token |
| `ROCKETRIDE_APIKEY` | Yes* | Accepted as an alternative to `ROCKETRIDE_AUTH` |
| `MCP_API_KEY` | SSE variant only: optional on localhost, required on any other bind | Bearer token for the SSE server |
| `MCP_ALLOWED_DIR` | SSE variant only: required to enable `run_pipeline` | Directory that `run_pipeline` may read from (disabled when unset) |

*One of `ROCKETRIDE_AUTH` / `ROCKETRIDE_APIKEY` must be set.

Claude Code: `claude mcp add rocketride -e ROCKETRIDE_URI=ws://localhost:5565 -e ROCKETRIDE_APIKEY=<key> -- rocketride-mcp`.

The HTTP/SSE variant is `rocketride-mcp-sse --host <host> --port <port>` (install with
`pip install 'rocketride-mcp[sse]'`). Its `run_pipeline` tool is disabled unless
`MCP_ALLOWED_DIR` is set; every `MCP_API_KEY` holder can read any readable file inside that
directory (symlinks are resolved and paths outside it are rejected), so point it at a
dedicated input directory without `.env` files or secrets. Each tool is named from the top-level `name` of its
pipeline (falling back to the source component id) and described by the top-level
`description`.

---

## Webhooks — Trigger a pipeline over HTTP

Any pipeline whose source is a `webhook` node is HTTP-callable: external systems POST
files or data to its URL and receive the pipeline's response. (`chat` and `dropper`
sources are also HTTP-reachable — they serve browser UIs — but `webhook` is the raw
machine-to-machine intake.)

### The webhook source node

The node has **no configuration** — endpoint URL and credentials are generated when the
pipeline starts:

```json
{
	"id": "webhook_1",
	"provider": "rocketride.webhook",
	"config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }
}
```

Incoming data is routed by content type onto the node's output lanes: `tags`, `text`,
`json`, `audio`, `video`, `image`, `questions`. Wire downstream components from whichever
lanes you need (ROCKETRIDE_PIPELINES.md §Lanes).

### URL and credentials

When the pipeline starts, the source node's **Endpoint Info** panel (on the canvas node and
in the DEVELOPMENT panel) shows:

- **Endpoint URL** — `<server>/webhook/<address>`, the dotted address
  `<developerId>.<pipelineId>.<source>`, e.g.
  `https://api.rocketride.ai/webhook/acme.docBrain.webhook_1`. On a local engine
  `<server>` defaults to `http://localhost:5565`. The path takes the whole address
  grammar: a root pins one rung and never falls through
  (`/webhook/@Production/acme.docBrain.webhook_1`, or
  `/webhook/=team/<tid>/acme.docBrain.webhook_1` for a URL that survives a team
  rename); `/task/data/<address>` is the same door.
- **Address** — the same `developerId.pipelineId.source`; what a key is scoped to.
- **Key for this endpoint** — a **Create API key** button that mints an account key
  scoped to `task.data` on exactly this address, frozen to your home team, shown once.
  It is listed in Settings › Account › API Keys, where you revoke it. An open-source
  server has one key (`RR_APIKEY`) and makes no others, so the panel offers no button there:
  callers send that key, which gives full access to the server, so share it only with systems you
  trust. A local server started without `RR_APIKEY` has no key: callers still send the header, with
  any value but an empty one, and the server listens on loopback only.

The notes carry no credential: the endpoint is reached with an account API key, never a
per-run key.

### Authentication

Every request carries an **account API key** (`rr_...`) in the `Authorization` header
(`Bearer` prefix optional). `?auth=` on the URL is not accepted. Who pays is whose key is
on the request.

| Key | Scope | Use it for |
|---|---|---|
| Endpoint-scoped key (from the panel's Create API key) | `task.data` on one address, one team | handing to external systems that can set a header (n8n, scripts, partners); native GitHub/Stripe webhooks cannot, so they go through a relay that verifies the provider signature and adds the key |
| Account key with an `endpoints` list (Settings › Account › API Keys) | `task.data` on the listed addresses or `developerId.pipelineId.*` | several webhooks of one integration |
| Full account key | your whole account | first-party callers and your own automation |

The server resolves the address through the caller's rungs, one rung at a time: `@me` (a
run of a pipeline the caller sent, such as a Play'd one, or of their personal deployment),
each team in their team order (`@team`), the active organization (`@org`), then the store
(`@public`). On each rung the caller's run there answers as it is, else that rung's
publication starts one, before any later rung is looked at. An address that names a version
(`acme.docBrain:2`) is always answered by a run of that published version, never by a
pipeline the caller sent. A key with an `endpoints` scope is the account's own credential,
so it reaches that account's live run of a pipeline it sent like any other call: stop a
Play'd run before pointing a production webhook at the same pipe. A name nothing publishes
fails with `not_found` listing the rungs tried.

### Calling it

Multipart upload (file plus text fields):

```bash
curl -X POST "$WEBHOOK_URL" \
     -H "Authorization: Bearer $ROCKETRIDE_API_KEY" \
     -F 'file=@document.pdf' \
     -F 'question=What is this about?'
```

Raw body stream (any content type; `Content-Disposition` names the file):

```bash
curl -X POST "$WEBHOOK_URL" \
     -H "Authorization: Bearer $ROCKETRIDE_API_KEY" \
     -H 'Content-Type: application/pdf' \
     -H 'Content-Disposition: attachment; filename=document.pdf' \
     --data-binary @document.pdf
```

Plain text or JSON:

```bash
curl -X POST "$WEBHOOK_URL" \
     -H "Authorization: Bearer $ROCKETRIDE_API_KEY" \
     -H 'Content-Type: application/json' \
     -d '{"customer": "ACME", "total": 129.90}'
```

### Content-Type selects the lane

The `Content-Type` is routing, not decoration: it decides which **lane** the body is
delivered on. The engine picks the lane that both matches the MIME type and has a component
reading it; anything unmatched falls through to the raw/tags lane.

| Send | Lane, when a component reads it |
| --- | --- |
| `application/json` | `json` |
| `text/*` | `text` |
| `image/*`, `video/*`, `audio/*` | `image`, `video`, `audio` |
| `application/rocketride-question+json` | `questions` |
| anything else (e.g. `application/pdf`) | raw, delivered on `tags` — what `parse` reads |

**Match the header to the lane your first component reads.** When nothing reads the chosen
lane the request still succeeds — accepted, counted as completed, answered `200 OK` — and no
component ever sees the body; only `resultTypes` comes back empty. The mismatch is symmetric,
so no single header is right for every pipeline: `text/plain` into a `json`-first pipeline
fails exactly the way `application/json` fails into a `text`-first one.

A body that reaches nobody raises a task warning naming the lane it went to and the lanes the
pipeline reads:

```text
Data sent as "application/json" went to the "raw" lane, which no component in this
pipeline reads, so nothing received it. Lanes this pipeline reads: text.
Send a Content-Type that maps to one of those instead.
```

Read it from `get_task_status(token)['warnings']`, or in the source's errors/warnings pane.
The endpoint panel offers one ready-made example per lane and preselects the lane the running
pipeline reads.

### What comes back

The HTTP response is built by the pipeline's `response_*` nodes — each contributes its
`laneName` as a key in the returned JSON (ROCKETRIDE_PIPELINES.md §Response Nodes and
Result Keys). An ingestion pipeline with no response nodes simply stores its output and
returns without result data. Design the pipeline's response nodes to match what the
calling system expects to parse.

---

## n8n — Bidirectional workflow integration

RocketRide and n8n connect in both directions. The combination matters: RocketRide ships
no built-in SaaS connectors, but n8n has 1000+ (Slack, Gmail, Google Sheets, Notion, S3,
...) behind its own credential vault — so a pipeline can act on almost any app by
triggering an n8n workflow that does the work.

### Calling RocketRide from n8n

Any pipeline with a `webhook` (or `chat`/`dropper`) source is callable with n8n's built-in
**HTTP Request** node — no community node needed:

| Setting | Value |
|---|---|
| Method | `POST` |
| URL | the pipeline's webhook interface URL, `<server>/webhook/<developerId>.<pipelineId>.<source>` (from the source node's Endpoint Info) |
| Header | `Authorization: Bearer rr_...`: an account key, or one scoped to this endpoint (§Authentication) |
| Body | JSON payload (or multipart / raw, as above) |

The pipeline's `response_*` nodes determine what the HTTP Request node receives back, so a
typical n8n workflow is `Webhook trigger -> HTTP Request (RocketRide) -> Respond to
Webhook`. A deployed pipeline that is not running is started by the call; a live run of a
pipeline the key's account sent answers first (§Authentication).

### Calling n8n from a pipeline (`tool_n8n`)

The `tool_n8n` node triggers n8n workflows. It has two faces:

- **Pipeline step** — wire a lane into it; it POSTs the data to the workflow's webhook and
  emits the workflow's response on its output lanes. Deterministic: fires on every item.
- **Agent tool** — attach it to an agent via `control` and the agent gets callable tools
  (`trigger_workflow`, `list_workflows`, `get_workflow`, `list_executions`,
  `get_execution`, `activate_workflow`, `deactivate_workflow`, each called as
  `<nodeId>.<function>`), letting the LLM decide at runtime which automation to fire.

As a pipeline step (adapted from the shipped round-trip template). Pipeline file:

```json
{
	"id": "tool_n8n_1",
	"provider": "rocketride.tool_n8n",
	"config": {
		"connection": "n8n",
		"type": "rocketride.tool_n8n",
		"workflow": "my-workflow-path",
		"mode": "sync"
	},
	"input": [{ "lane": "text", "from": "webhook_1" }]
}
```

The node always takes an n8n connection (type `n8n`, standard name `n8n`), which holds the n8n
URL, the optional public API key (`X-N8N-API-KEY`, needed only for listing, inspecting, polling
and `async` mode), whether its TLS certificate is checked (disable only for a self-signed local
n8n over HTTPS), and the auth the workflow's Webhook node checks: its credential mode, `none` /
`header` (header name and value) / `basic` (user and password) / `bearer` / `jwt` (token). The
node's settings hold none of them.

Key config fields (see the `tool_n8n` schema for the full set):

| Field | Default | Meaning |
|---|---|---|
| `connection` | — | The name of the n8n connection (required) |
| `workflow` | — | The webhook path the target workflow listens on |
| `payloadMode` | `simple` | `simple` sends `{"data": "<text>"}`; `structured` sends `{text, documents:[{content, metadata}]}` preserving document boundaries |
| `mode` | `sync` | `sync` waits for the webhook response; `async` triggers then polls executions via the public API |
| `syncTimeout` / `asyncTimeout` | `30` / `120` | Max seconds to wait (sync 1-3600, async 5-3600) |
| `readOnly` | on | Blocks activate/deactivate operations |

Three rules the target workflow must follow:

1. **Webhook trigger only.** n8n workflows are only invocable over HTTP through a Webhook
   trigger node. Cron/manual/app-event workflows need a thin dispatcher workflow
   (`Webhook -> Execute Sub-Workflow -> Respond to Webhook`) pointing at the target, which
   gets an "Execute Sub-Workflow Trigger" entry point.
2. **Activate the workflow.** The production `/webhook/...` route 404s until the workflow
   is activated/published.
3. **Respond.** In `sync` mode, end with a "Respond to Webhook" node or you only get a
   "workflow started" ack. For long-running or human-in-the-loop workflows (n8n Wait
   node), use `async` mode — a synchronous call would time out waiting for a person.

**Payload contract** (what the n8n workflow receives): `simple` mode puts
`{ "data": "<text>" }` in `$json.body`; `structured` mode puts
`{ "text": ..., "documents": [...] }` there; binary lanes (`image`/`audio`/`video`) arrive
as `multipart/form-data` with files in `$binary` (`image_0`, `audio_0`, ...) and text
fields in `$json.body`, capped at 16 MB (n8n's default payload limit). If the workflow
responds with a binary file, the bytes come back on the matching lane. `async` mode also
injects `_rr_correlation_id` — echo it through so polling can match the run — and async
results carry a `url` deep-link to the execution in n8n's UI.

**Reachability.** Both directions are plain HTTP, so process placement decides the URL:

| RocketRide runs... | n8n URL to set in the n8n connection |
|---|---|
| Locally (native process) | `http://localhost:5678` |
| In Docker | `http://host.docker.internal:5678` (Linux: add the `host-gateway` extra host), or same Docker network + `http://n8n:5678` |
| In the cloud | a publicly reachable n8n URL or tunnel |

The same physics applies in reverse: n8n in Docker calling a native RocketRide must use
`host.docker.internal`, not `localhost`. If n8n itself sits behind Docker or a reverse
proxy, set n8n's `WEBHOOK_URL` env var to its externally reachable URL, or it advertises
webhook URLs nobody can reach. The URL above goes in the n8n connection (Settings > Agent
Connections), beside its public API key and webhook credential. No `${...}` placeholder:
nothing fills one.

**Round-trips** (RocketRide -> n8n -> RocketRide) chain both directions: pipeline A's
`tool_n8n` step triggers a workflow whose HTTP Request node calls pipeline B's webhook;
B's response returns through n8n to A synchronously.

---

## Telegram — A bot in front of a pipeline

The `telegram` source node connects a Telegram bot to a pipeline: incoming messages flow
in on typed lanes, and the pipeline's first answer is automatically sent back to the chat.

### Setup

1. Message `@BotFather` on Telegram, run `/newbot`, and copy the bot token it issues.
2. In Settings > Agent Connections, add a Telegram bot connection (type `telegram`) named
   `Telegram bot`, holding that token. The node's config names it: `"connection": "Telegram
   bot"`. The node holds no token, and nothing fills a `${...}` placeholder
   (ROCKETRIDE_PIPELINES.md §No placeholders: where values go). Telegram lets one listener
   at a time take a bot's updates, so use one connection per pipeline that listens: give each
   its own name.
3. Author the pipeline with a `telegram` source.
4. Make sure the person who runs it (or their team, or the workspace) has an OpenAI connection
   named `OpenAI`: the LLM node (`llm_openai_1` below) names it, and its config holds no key.
   Over MCP, `describe_component` gives the setup steps. Then start the pipeline.

Node configuration (`connection` at the root of `config`; the other fields live under
`config.parameters`):

| Field | Type | Default | Description |
|---|---|---|---|
| `connection` | string | — | The name of the Telegram bot connection that holds the bot token (required) |
| `mode` | string | `polling` | `polling` works anywhere with no public URL; `webhook` needs a public HTTPS endpoint |
| `webhookUrl` | string | — | Public HTTPS URL Telegram POSTs updates to; required in webhook mode |

A complete minimal Q&A bot (`telegram -> question -> llm -> response_answers`; the
`question` node converts the `text` lane to `questions` for the LLM). Pipeline file:

```json
{
	"name": "telegram-support-bot",
	"description": "Answers Telegram messages with GPT-6.2 Sol.",
	"components": [
		{
			"id": "telegram_1",
			"provider": "rocketride.telegram",
			"config": {
				"connection": "Telegram bot",
				"type": "rocketride.telegram",
				"parameters": {
					"mode": "polling"
				}
			}
		},
		{
			"id": "question_1",
			"provider": "rocketride.question",
			"config": {},
			"input": [{ "lane": "text", "from": "telegram_1" }]
		},
		{
			"id": "llm_openai_1",
			"provider": "rocketride.llm_openai",
			"config": { "connection": "OpenAI", "model": "gpt-6.2-sol" },
			"input": [{ "lane": "questions", "from": "question_1" }]
		},
		{
			"id": "response_answers_1",
			"provider": "rocketride.response_answers",
			"config": { "laneName": "answers" },
			"input": [{ "lane": "answers", "from": "llm_openai_1" }]
		}
	],
	"source": "telegram_1",
	"project_id": "REPLACE-WITH-A-FRESH-GUID",
	"viewport": { "x": 0, "y": 0, "zoom": 1 },
	"schema": 2
}
```

The `telegram` schema declares no `mode`, so the top-level `source` names the entry point.
`llm_openai_1` holds no key: it names the `OpenAI` connection, found as the person's own, their
home team's or the workspace's.

### Message routing

Each Telegram message type lands on one output lane:

| Telegram message | Lane | Notes |
|---|---|---|
| Text | `text` | Plain text |
| Photo | `image` | Largest available size is downloaded |
| Audio / voice note | `audio` | MIME type from the message |
| Video | `video` | |
| Document (PDF, Word, ...) | `tags` | Tagged stream — put a `parse` node downstream |

Stickers, locations, polls, and other unsupported types are silently ignored. Both new and
edited messages are processed.

### Replies and limits

The **first answer** in the pipeline response is sent back to the originating chat
automatically; additional answers are discarded, and no reply is sent if the pipeline
produces none — so wire `response_*` nodes so the pipeline actually produces a response.
Replies beyond Telegram's 4096-character limit are truncated with `...`; files above
Telegram's 20 MB bot-API download limit are skipped. The task monitor shows that a bot
token is set and nothing of the token itself.

### Polling vs webhook mode

**Polling** (the default) long-polls the Telegram API from the engine — it works behind
NAT, on laptops, and on RocketRide Cloud, with nothing to expose. Any previously
registered webhook is cleared automatically at startup.

**Webhook** mode is for self-hosted production deployments with a public HTTPS endpoint:
the node registers `webhookUrl` with Telegram along with a random secret, validates every
incoming POST against the `X-Telegram-Bot-Api-Secret-Token` header (wrong or missing
secret gets 403), and deregisters the webhook on shutdown. Your reverse proxy or tunnel
must forward the URL's path to the pipeline's data port. Webhook mode is **self-hosted
only** — cloud tenants cannot expose a pipeline port to Telegram, so use polling there.

---

## External HTTP APIs — Calling out from mid-pipeline

Two mechanisms, one choice: is the call **agent-directed** (an LLM decides when and with
what arguments) or **deterministic** (fires for every item that flows through)?

### Agent-directed: `tool_http_request`

`tool_http_request` is "curl for agents": it exposes a single tool, `http_request`
(the agent calls it as `<nodeId>.http_request`, for example `tool_http_request_1.http_request`),
to any agent it is attached to. It has no data lanes — attach it on the control plane
(ROCKETRIDE_PIPELINES.md §Control Connections & Invoke):

```json
{
	"id": "tool_http_request_1",
	"provider": "rocketride.tool_http_request",
	"config": { "type": "rocketride.tool_http_request" },
	"control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

The agent supplies the request. Required: `url`, `method` (`GET`, `POST`, `PUT`, `PATCH`,
`DELETE`, `HEAD`, `OPTIONS`). Optional parameters cover the common cases: `body_json`
(JSON object/array, serialized automatically and sent as `application/json`),
`bearer_token` (becomes `Authorization: Bearer ...`), `basic_auth` (`{username,
password}`), `headers`, `query_params`, `path_params` (replacements for `:name`
placeholders in the URL), and `timeout` (seconds, default 30, capped at 300). Advanced
`auth` (`none`/`basic`/`bearer`/`api_key`, where `api_key` adds a header or query
parameter) and `body` (`raw`/`form_data`/`x_www_form_urlencoded`) objects exist for the
rest. The tool returns `{status_code, status_text, headers, body, json, elapsed_ms,
content_type}` — `json` is auto-parsed when the response is JSON, otherwise `null`.

**Security guardrails** — all configured on the node, all enforced before every request:

| Config field | Default | Effect |
|---|---|---|
| `allowGET` ... `allowDELETE` | `true` | Per-method toggles |
| `allowHEAD`, `allowOPTIONS` | `false` | Off by default |
| `urlWhitelist` | empty | Rows of `{ "whitelistPattern": "<regex>" }` the final URL must match. **Empty allows ALL public URLs** (a config warning reminds you); with a connection it is optional and only narrows the connection's server |
| `authType` | `none` | `none`: the caller supplies auth per request. `connection`: the credential is the HTTP API connection's, named in `connection` |
| `defaultHeaders` | empty | Rows of `{ "headerName", "headerValue" }` sent with every request; a per-call header of the same name wins. `Authorization`, `Proxy-Authorization`, `Cookie`, `Host`, `Content-Type`, `Content-Length`, `Transfer-Encoding` and the connection's API key header refused. Without a connection, non-empty rows require a whitelist pinning exact https hosts |
| `rateLimitPerSecond` | `10` | Token-bucket per-second cap |
| `rateLimitPerMinute` | `100` | Broader throttle |
| `maxConcurrentRequests` | `5` | In-flight cap |

These live directly in the node's `config`, e.g.
`"config": { "type": "rocketride.tool_http_request", "urlWhitelist": [{ "whitelistPattern": "^https://api\\.example\\.com/" }] }`.
For production, always set `urlWhitelist`; an invalid regex fails config validation
rather than widening the restriction. When a rate limit is hit the call fails immediately
with a retry hint rather than queueing; set all three limits to `0` to disable rate
limiting entirely.

To call an API with a secret, set `authType` to `connection` and name an HTTP API connection
(type `http`, standard name `HTTP API`) in the node's `connection`. The connection holds the
API's URL, `http://` or `https://` (its server, and optionally the path every request stays
under), and the credential (a bearer token, a user name and password, or an API key header);
the node sends it only to that server, over that scheme and port, under that path, and it is not in the browser or the
pipeline file. The node does not give it to the agent, but a response that repeats it is
returned to the agent as it is. The whitelist is optional there and only narrows it. With
`authType` `none` the node takes no connection and names none. Pipeline file:

```json
{
	"id": "tool_http_request_1",
	"provider": "rocketride.tool_http_request",
	"config": {
		"connection": "HTTP API",
		"type": "rocketride.tool_http_request",
		"authType": "connection",
		"urlWhitelist": [{ "whitelistPattern": "^https://api\\.github\\.com(?:/|$)" }],
		"defaultHeaders": [{ "headerName": "Accept", "headerValue": "application/vnd.github+json" }]
	},
	"control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

With a connection, the node rejects per-call `bearer_token`, `basic_auth`, `auth` other
than `{type: none}`, and `Authorization` / `Proxy-Authorization` / `Cookie` / `Host` headers
so the agent cannot swap the credential. To fetch tokened and
anonymous hosts from the same agent, attach two `tool_http_request` nodes; the agent tells
their tools apart by node id. Never hardcode secrets in the pipeline JSON, and do not route them
through the agent's instructions: that puts the secret in the model context.

### Deterministic: `tool_n8n` as a pipeline step

For an HTTP call that must run for every item (no LLM in the loop), wire `tool_n8n` into
the data lanes (§n8n) and let a one-node n8n workflow
(`Webhook -> HTTP Request -> Respond to Webhook`) make the actual API call. You get n8n's
credential vault, retries, and execution log for free, and the pipeline step stays a pure
data transform. This is also the route to any SaaS app n8n has a connector for.

---

## CI smoke tests with the CLI

The TypeScript SDK's npm package `rocketride` installs a `rocketride` CLI — the quickest
way to prove, from CI, that a pipeline still starts, accepts data, and shuts down cleanly
against a real engine.

```bash
npm install -g rocketride     # or npx rocketride for a local install
```

Every command takes `--uri <uri>` (default: `ROCKETRIDE_URI` env var, else
`http://localhost:5565` — note the CLI defaults to the *local* server),
`--apikey <key>` (default: `ROCKETRIDE_APIKEY` env var), and
`--json` for a machine-readable result (one JSON value on stdout, or
written to a file with `--json=<file>`; failures become an `{"error": ...}`
envelope with a non-zero exit — parse that instead of scraping text). A
bare `--json` never takes the next argument as its file.

| Command | What it does | Exit code |
|---|---|---|
| `rocketride start --pipeline <file>` | Starts a pipeline, prints its task token, exits | 0 / 1 |
| `rocketride upload <files...> --pipeline <file>` | Starts the pipeline, uploads the files, **terminates the run** | 0 / 1 |
| `rocketride upload <files...> --token <token>` | Uploads into an already-running task (does not stop it) | 0 / 1 |
| `rocketride list` | One-shot list of your active tasks | 0 / 1 |
| `rocketride stop --token <token>` | Terminates a running task | 0 / 1 |
| `rocketride store <dir/type/write/rm/mkdir/stat>` | Cloud file store operations | 0 / 1 |
| `rocketride app <create/verify/deploy>` | App scaffold / precheck / registry deploy | 0 / 1 |
| `rocketride deploy <add/publish/run/schedule/...>` | Deploy lifecycle one-shots (deployment target) | 0 / 1 |

Every command exits 2 when its command line cannot be parsed (an unknown flag, a flag with no value, a missing or stray argument, a group with no verb). Checks the commands above make after parsing, such as `start` with no pipeline, exit 1. `--help` and `--version` exit 0.

`upload --pipeline` is the CI workhorse: one command exercises connect, auth, pipeline
start, data flow, and teardown, and cleans up after itself. For live monitoring use
the platform's event monitor / server monitor apps — every CLI command is one-shot.

### GitHub Actions example

Store the API key as a repository secret (here `ROCKETRIDE_APIKEY`) and keep a small
fixture file in the repo:

```yaml
name: pipeline-smoke

on:
  push:
    branches: [main]

jobs:
  smoke:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    env:
      ROCKETRIDE_URI: ${{ vars.ROCKETRIDE_URI }}         # e.g. https://rocketride.example.com:5565
      ROCKETRIDE_APIKEY: ${{ secrets.ROCKETRIDE_APIKEY }}
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-node@v4
        with:
          node-version: 20

      - name: Install the RocketRide CLI
        run: npm install -g rocketride

      - name: Smoke-test the ingest pipeline
        run: rocketride upload smoke/sample.pdf --pipeline pipelines/ingest.pipe
```

To smoke-test an **already-running deployment** instead of starting a fresh run, store its
task token as a secret and upload into it (this does not stop the run):

```yaml
      - name: Smoke-test the running deployment
        env:
          ROCKETRIDE_TOKEN: ${{ secrets.ROCKETRIDE_TASK_TOKEN }}
        run: rocketride upload smoke/sample.pdf --token "$ROCKETRIDE_TOKEN"
```

Notes for reliable CI runs:

- **Secrets stay in env vars.** The CLI reads `ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY`,
  `ROCKETRIDE_PIPELINE`, and `ROCKETRIDE_TOKEN` from the environment, so no key needs to
  appear on the command line. Nothing the pipeline needs goes in the job env: its nodes'
  keys are in the connections the pipeline names, found for the account the key belongs to
  (its own, its home team's, its workspace's), and nothing fills a `${ROCKETRIDE_...}`
  placeholder in a pipeline from the job env. A refused start prints one line per node,
  `  <node>: <sentence>`, after the `Error:` line.
- **Exit-code semantics.** The exit code covers connection, auth, pipeline start, and
  teardown failures. Per-file upload failures are reported in the output summary
  (`Failed uploads: N`) but do **not** flip the exit code — keep the fixture small and
  known-good, or grep the log if you need a per-file gate.
- **Output is plain lines.** Every command is one-shot, and the CLI has no monitor command.
  For richer assertions drive the SDK directly (ROCKETRIDE_typescript_API.md §8 Events &
  Monitoring).
- An alternative HTTP-level smoke for an always-on deployment: `curl` its webhook URL with
  an `rr_` key scoped to that endpoint (§Webhooks) and assert on the JSON response.

---

## Cross-references

- **Authoring the pipelines these integrations expose** — ROCKETRIDE_PIPELINES.md
  (file format, lanes, source/response nodes, where values go) and
  ROCKETRIDE_COMPONENT_REFERENCE.md (node catalog; `getService(name)` returns a node's
  schema, and a local checkout copies it to `.rocketride/schema/<name>.json`).
- **Driving pipelines from your own code** — ROCKETRIDE_python_API.md /
  ROCKETRIDE_typescript_API.md, §3 Pipeline Execution and §4 Sending Data; the full CLI
  reference is §15 of the TypeScript doc.
- **Watching integrated pipelines run** — ROCKETRIDE_OBSERVABILITY.md (runtime logs,
  lifecycle events, traces).
- **Workspace setup, `.env` conventions** — ROCKETRIDE_README.md.
