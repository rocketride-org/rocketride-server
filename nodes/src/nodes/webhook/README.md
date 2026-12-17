# webhook

A RocketRide source-node directory offering raw HTTP intake, browser chat and upload interfaces, a tool-only endpoint, and the entry point of an agent; choose the service that matches how a client should enter the pipeline.

## What it does

The directory provides five endpoint services that share a long-running, engine-provided web server: Webhook, Chat, Dropper, Tools, and Agent. Choose **Webhook** for programmatic HTTP intake, **Chat** for browser-submitted questions, **Dropper** for browser file uploads, **Tools** when an application needs to call connected tools without adding an agent or data lane, and **Agent** when a caller or a schedule should send a prompt and get the pipeline's answer back. Each service is a source, so it starts work rather than consuming a preceding pipeline lane.

Four of them declare `sourceKind: request` — their callers start them, so they take no schedule. **Agent** declares `dispatched`: the start carries the work, so the same deployment answers a question asked now and one asked every morning by a schedule.

## Connections

### Tools (`tools://`)

| Connection | Required | Description |
| --- | --- | --- |
| `tool` | no | Tool nodes hosted by this endpoint through the control-plane invoke channel. |

The Tools service has no data outputs. It keeps the endpoint alive so a client can reach the connected tools directly.

### Agent (`agent_source://`)

| Connection | Required | Description |
| --- | --- | --- |
| `onComplete` | no | One node's `onComplete` call, invoked with `{params, results}` once the run has produced its output. |
| `onError` | no | One node's `onError` call, invoked with `{params, error}` instead, when the object failed or a node threw. |

These are delivery slots, not the agent's toolbox: the source invokes them itself after the run, over the same pipe, between its flush pass and its close pass. A connected node declares the slot among its classes and implements the call of that name (`onComplete(envelope)`, `onError(envelope)`), reached only through the slot's connection; it may declare both or only one. The call is not a tool, so no model sees it or can decide to send mail in the middle of a run.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `_source` | `questions` | **Chat** emits each browser-submitted message as a question. |
| `_source` | `tags` | **Dropper** emits uploaded files as tagged data. |
| `_source` | — | **Tools** is an invoke host and emits no data lane. |
| `_source` | `tags` | **Webhook** can emit tagged input. |
| `_source` | `text` | **Webhook** can emit text input. |
| `_source` | `json` | **Webhook** can emit JSON input. |
| `_source` | `audio` | **Webhook** can emit audio input. |
| `_source` | `video` | **Webhook** can emit video input. |
| `_source` | `image` | **Webhook** can emit image input. |
| `_source` | `questions` | **Webhook** can emit question input. |
| `_source` | `questions` | **Agent** emits the start's payload as a question. |
| `_source` | `text` | **Agent** emits the start's payload as text. |

## Configuration

None of the five exposes node-specific settings beyond the standard source properties. Select the service whose interaction model fits the caller, then wire its declared output lane to the downstream node that handles that data type.

**Agent** holds no prompt field on purpose: the prompt rides the start — a caller's payload, or the one its schedule stores — so one published agent runs with every caller's own question and nothing of theirs is stored in the shared artifact. Its delivery contract is the call named after each slot (`onComplete(envelope)`, `onError(envelope)`) on the node wired to it, so there is no method or argument field either. See [Agent](agent/README.md).

### Endpoint service

Use **Webhook** when another system can send an HTTP request, **Chat** when people should enter questions in a web UI, and **Dropper** when people should upload files in a web UI. Use **Tools** only to host invoke-connected tool nodes for direct client calls: it intentionally has neither a user-facing URL nor a data lane. Use **Agent** when the run itself is one question and one answer, and when the same pipeline must also run on a schedule.

## Authentication

On startup, Webhook, Chat, and Dropper publish an interface URL plus a public authorization key and private token in the monitor information. Agent publishes no URL: it is reached by address, like Tools. The Chat and Dropper button URLs include the public authorization key as the `auth` query parameter; Tools does not publish a user-facing URL. Treat the private token as a secret and restrict access to monitor information that contains it.

## Notes

### Calling it from code

To send data to a running pipeline from Python or TypeScript instead of over HTTP, use the SDK's `send()`; see [What send() returns](/quickstart/sdk-integration#what-send-returns) for the result shape and how a node failure is reported. To call the endpoint over HTTP, see the [Webhook Pipeline](/examples/webhook-pipeline) example.

### Shared server lifecycle

The source observes engine cancellation on explicit termination and idle-TTL expiry, so the task can run connected nodes' `endGlobal()` cleanup even when no request has arrived. Cleanup must finish within the supervisor's graceful-stop deadline; forced termination cannot guarantee resource release.

The endpoint registers its target with the shared web server initialized by `ai.node` and waits until shutdown. It does not create a server itself. If that shared server is unavailable, startup raises an explanatory error; run these services through the RocketRide pipeline process that provides it. The published interface is reachable only where deployment networking, firewalls, and reverse proxies permit access.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Chat (`services.chat.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `Pipe.source.parameters` |  |  |  |

### Dropper (`services.dropper.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `Pipe.source.parameters` |  |  |  |

### Tools (`services.tools.json`)

_No configuration fields._

### Webhook (`services.webhook.json`)

_No configuration fields._

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/webhook)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
