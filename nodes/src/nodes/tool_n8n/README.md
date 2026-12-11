# tool_n8n

A RocketRide node that invokes an n8n webhook from pipeline lanes or gives an
agent controlled access to an n8n instance. Pick it when an existing n8n
workflow is the right automation boundary rather than rebuilding that flow on
the RocketRide canvas.

## About n8n

n8n is a workflow-automation product that connects services and custom logic
through executable workflows. It can expose a workflow through webhooks and a
public API; this node uses those interfaces from RocketRide.

## What it does

Connects a RocketRide pipeline to [n8n](https://n8n.io) workflow automation. It's a **dual node**:

- **Pipeline step** — lane input is POSTed to a workflow's webhook and the workflow's response flows out to the next node.
- **Agent tool** — an agent can trigger workflows and inspect workflows/executions at runtime.

n8n is self-hosted, so you configure your instance's **Base URL** and (for listing/polling) a **public API key**, on the node or in an n8n connection.

## Lanes

**Lanes:**

| Lane in     | Lane out            | Description                                                        |
| ----------- | ------------------- | ------------------------------------------------------------------ |
| `text` | `text` | Sends text to the configured workflow and emits its result |
| `text` | `answers` | Sends text to the configured workflow and emits its result |
| `text` | `table` | Sends text to the configured workflow and emits its result |
| `questions` | `answers` | Sends question text to the workflow and emits its result |
| `questions` | `text` | Sends question text to the workflow and emits its result |
| `questions` | `table` | Sends question text to the workflow and emits its result |
| `documents` | `documents` | Sends documents to the configured workflow and emits its result |
| `documents` | `text` | Sends documents to the configured workflow and emits its result |
| `documents` | `table` | Sends documents to the configured workflow and emits its result |
| `image` | `image` | Sends binary input as multipart and emits returned image data |
| `image` | `text` | Sends binary input as multipart and emits a text result |
| `image` | `answers` | Sends binary input as multipart and emits an answer result |
| `image` | `table` | Sends binary input as multipart and emits a structured result |
| `audio` | `audio` | Sends binary input as multipart and emits returned audio data |
| `audio` | `text` | Sends binary input as multipart and emits a text result |
| `audio` | `answers` | Sends binary input as multipart and emits an answer result |
| `audio` | `table` | Sends binary input as multipart and emits a structured result |
| `video` | `video` | Sends binary input as multipart and emits returned video data |
| `video` | `text` | Sends binary input as multipart and emits a text result |
| `video` | `answers` | Sends binary input as multipart and emits an answer result |
| `video` | `table` | Sends binary input as multipart and emits a structured result |

Structured (`payloadMode: structured`) and binary requests preserve document boundaries/metadata and file bytes; a `table` listener receives structured (dict/list) results.

The accumulated input is sent to the configured **Workflow (webhook path)** as JSON `{"data": "<input>"}`. The webhook response is emitted to whichever output lanes are connected.

## As a tool

Exposes these functions to an agent. Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_n8n_1.trigger_workflow` for a node with id `tool_n8n_1`).

| Function                | Description                                                              |
| ----------------------- | ------------------------------------------------------------------------ |
| `trigger_workflow`  | Trigger a workflow by its webhook path; returns the response             |
| `list_workflows`    | List workflows (id, name, active, webhook paths) — needs API key         |
| `get_workflow`      | Get one workflow by id — needs API key                                   |
| `list_executions`   | List recent executions (status, timestamps) — needs API key              |
| `get_execution`     | Get one execution by id, with data — needs API key                       |
| `activate_workflow` | Activate a workflow (blocked in read-only mode) — needs API key          |
| `deactivate_workflow` | Deactivate a workflow (blocked in read-only mode) — needs API key      |

The agent never chooses the host — every request targets the configured Base URL — and `workflow` arguments are sanitized to a plain webhook path.

Tool calls return a `success` flag and an `error` message on validation or API
failure. `trigger_workflow` uses its optional `workflow` argument or the
configured workflow, and `get_workflow`, `get_execution`,
`activate_workflow`, and `deactivate_workflow` each require an `id`.

## Configuration

Configure the Base URL and the webhook path first. The default synchronous,
simple-payload setup suits a workflow that returns one response; most other
fields can remain at their defaults.

### Payload shape and result mode

Use **structured** payloads when the workflow needs separate document content
and metadata; the default **simple** mode flattens input into one `data`
string for compatibility. **Sync** waits for the webhook response and should
be paired with a response-producing workflow. Choose **async** for a long run:
it polls the public API and therefore requires the API key. Raise the matching
timeout only when the workflow genuinely needs longer than the 30-second sync
or 120-second async defaults.

### Authentication and write access

**Sign in with** chooses where the URL and credentials come from. With **these
settings** (the default, and what a pipeline that names no mode gets) the node
runs on its own Base URL, API key and webhook credential, as it always has.
With **an n8n connection**, chosen in **Settings > Agent Connections**, it uses
the connection: the instance's URL, an optional public API key, and the
webhook credential (basic username and password, header value, or bearer/JWT
token), sent only to the connection's URL. The node's own Base URL is not used
then, and its own API key and webhook credential must be left empty: one set
beside the connection is refused rather than either one silently winning. The
webhook auth mode, its header name, TLS verification and the workflow stay the
node's settings in both modes.

Webhook authentication is independent of the public API key. Match it to the
target Webhook node, supplying the relevant header, basic credentials, or
bearer/JWT token only for its selected mode. When an API key or a webhook
credential is set, an `http://` Base URL (or connection URL) is accepted only for an n8n on this
machine (`localhost`, `127.0.0.1` or `::1`); any other instance needs
`https://`. Keep TLS verification enabled
unless a self-signed local HTTPS instance requires otherwise: the node verifies
certificates against the system's certificate store and the bundled public CA
list, so an instance behind a private CA that the system trusts works with
verification on. Its HTTP session ignores proxy settings, `.netrc`,
`REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` from the engine's environment
(OpenSSL still honours `SSL_CERT_FILE` and `SSL_CERT_DIR` for the system
store), and keeps no cookies between calls. Read-only mode
is on by default; disable it only when the agent is explicitly allowed to
activate or deactivate workflows.

## Notes

### Setup

- **Triggering is webhook-only.** The target workflow needs a **Webhook** trigger node. Manual/cron/event-triggered workflows can't be triggered over HTTP directly — wrap them with a webhook **dispatcher** (Execute Sub-Workflow); see the [n8n integration guide](https://docs.rocketride.ai/connect/n8n).
- **Activate the workflow.** A production webhook (`/webhook/...`) only exists once the workflow is **activated/published** in n8n — otherwise the call 404s and the node tells you to activate it. While editing, set `test_mode` to use the editor's one-shot `/webhook-test/...` route.
- **Return a result.** For `sync` mode, the workflow must end in a **"Respond to Webhook"** node (or set the Webhook node to respond when the last node finishes); otherwise n8n only returns a "workflow started" ack and the node warns you.
- **Docker reachability.** If RocketRide runs in a container, `localhost` points at the container, not your machine. Use `host.docker.internal:5678` (Docker Desktop, or add `extra_hosts: ["host.docker.internal:host-gateway"]` on Linux), or run n8n on the same Docker network and use `n8n:5678`. Either is another machine to the node, so with an API key or a webhook credential set it must be `https://` (put n8n behind TLS); plain `http://` there works only with no credential. The node detects this and suggests the fix.

### Round-trips (n8n → RocketRide)

The reverse direction needs no special node: any RocketRide pipeline with a `webhook`/`chat`/`dropper` source is HTTP-callable from n8n's **HTTP Request** node, enabling RR→n8n→RR round-trips. See the [n8n integration guide](https://docs.rocketride.ai/connect/n8n) and the templates [`examples/n8n-roundtrip.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/n8n-roundtrip.pipe) + [`examples/n8n-call-rocketride.workflow.json`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/n8n-call-rocketride.workflow.json).

### Environment variables

The node reads no environment variable: its base URL and credentials are its own settings, or its n8n connection's (see [Authentication and write access](#authentication-and-write-access)).

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On whichever of `image`, `audio` or `video` the returned mime names:

- `source_mime` — the emitted stream's own mime type; the mime the workflow returned
- `size` — the stream's byte length; always known: the bytes are complete before they are sent
- `origin` — how the stream came about; always `generated`
- `stream_index` — which stream of this object, on this lane, counting from 0; the lane's count. One run emits at most one binary stream, so a number above 0 means this object was flushed more than once

## Upstream docs

- [n8n documentation](https://docs.n8n.io)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `authMode` | `string` | **Sign in with**<br/>Where the n8n URL, API key and webhook credential come from: the settings below, or an n8n connection (Settings > Agent Connections). On a connection the node's own API key and webhook credential must be left empty, and its Base URL is not used. | `"settings"` |
| `baseUrl` | `string` | **n8n Base URL**<br/>Base URL of your n8n instance, e.g. http://localhost:5678 or https://n8n.example.com. With an API key or a webhook credential set, http:// is accepted only for an n8n on this machine; any other address needs https://. If RocketRide runs in Docker, 'localhost' points at the container: reach n8n at https://host.docker.internal:5678 or by its container name over https://. Not used when signing in with an n8n connection: the connection's URL is. | `"http://localhost:5678"` |
| `apiKey` | `string` | **API Key (X-N8N-API-KEY)**<br/>n8n public API key. Needed only to list/inspect workflows and poll executions (async result mode), not for triggering webhooks. Leave it empty when signing in with an n8n connection. |  |
| `workflow` | `string` | **Workflow (webhook path)**<br/>The webhook path the target workflow listens on (set on its Webhook node). Used by the pipeline step and as the default for the trigger tool. | `""` |
| `payloadMode` | `string` | **Payload shape (pipeline step)**<br/>How lane input is sent to the workflow. 'structured' preserves document boundaries + metadata; 'simple' (default) flattens to a single string for back-compat. | `"simple"` |
| `mode` | `string (selector)` | **Result mode**<br/>Sync requires the workflow to end in a 'Respond to Webhook' node. Async polls the execution via the public API (API key required).<br/>One of: `sync`, `async` | `"sync"` |
| `sync.syncTimeout` | `integer` | **Response timeout (seconds)**<br/>Max seconds to wait for the webhook response in sync mode (raise for slow workflows). | `30` |
| `async.asyncTimeout` | `integer` | **Execution timeout (seconds)**<br/>Max seconds to wait for an async execution to finish before raising an error. | `120` |
| `webhookAuth` | `string (selector)` | **Webhook auth**<br/>Authentication on the workflow's Webhook node. Separate from the API key above.<br/>One of: `none`, `header`, `basic`, `bearer`, `jwt` | `"none"` |
| `header.webhookHeaderName` | `string` | **Header name**<br/>Header name (when Webhook auth = Header auth). |  |
| `header.webhookHeaderValue` | `string` | **Header value**<br/>Header value (when Webhook auth = Header auth). Required when signing in with these settings; leave it empty when signing in with an n8n connection. |  |
| `basic.webhookUser` | `string` | **Username**<br/>Username (when Webhook auth = Basic auth). Required when signing in with these settings; leave it empty when signing in with an n8n connection. |  |
| `basic.webhookPassword` | `string` | **Password**<br/>Password (when Webhook auth = Basic auth). Leave it empty when signing in with an n8n connection. |  |
| `bearer.webhookToken` | `string` | **Token**<br/>Token sent as 'Authorization: Bearer <token>' (when Webhook auth = Bearer token or JWT). Required when signing in with these settings; leave it empty when signing in with an n8n connection. |  |
| `jwt.webhookToken` | `string` | **Token**<br/>Token sent as 'Authorization: Bearer <token>' (when Webhook auth = Bearer token or JWT). Required when signing in with these settings; leave it empty when signing in with an n8n connection. |  |
| `verifyTls` | `boolean` | **Verify TLS certificate**<br/>Leave ON. Disable only for a self-signed local n8n served over HTTPS. | `true` |
| `readOnly` | `boolean` | **Read-only mode**<br/>When ON, write operations (activate/deactivate workflow) are blocked. | `true` |

## Dependencies

- `requests` `>=2.34.2`
- `idna` `>=3.10`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_n8n)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
