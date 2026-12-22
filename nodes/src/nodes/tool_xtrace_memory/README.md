# tool_xtrace_memory

A RocketRide tool node that gives an agent persistent, shared xTrace memory. Pick it when agents need cross-session context for a user or group, rather than the run-scoped memory used internally by an agent.

## About xTrace Memory

xTrace Memory is a service for storing conversation-derived memory and retrieving relevant context later. It is designed to let separate agents share an organization- or group-scoped memory pool.

## What it does

The node has no data lanes and exposes explicit store and recall operations. `remember` ingests conversation turns and returns the ingest-job state; `recall` searches the configured scope and can return a ready-to-inject context block. Unlike a run-scoped scratchpad, this store is not cleared when a session opens, so agents pointing at the same scope can use the same memories.

## As a tool

Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_xtrace_memory_1.remember` for a node with id `tool_xtrace_memory_1`).

| Function | Description |
|---|---|
| `remember` | Ingest conversation turns into shared persistent memory. |
| `recall` | Search memory for context relevant to a required query. |

`remember` accepts either `messages` (preferred: objects with `role` and `content`) or one `content` value, plus an optional `conv_id`. It returns `success`, `status`, `job_id`, `memories_created`, and `error`; missing content, or a call with no caller (a run started by no person), returns a failed result. `recall` accepts `query`, optional `mode`, and `limit`, and returns `context`, ranked `results`, `count`, and `error`. A recall searches the caller's own memory under their user id and, when the node sets Group ids, the groups' memory with no user filter, shared by everyone who calls the node; the two searches are merged into one list, highest score first, each memory once, up to the recall limit, and their context blocks are joined. Both are narrowed by the node's agent and app ids when set; a recall never searches the entire organization. The user id is the caller's, set by the server for each call, and the group ids are the node's setting: neither a call nor the agent can set either, and a tool call that names either is refused.

## Configuration

Choose an xTrace connection for the node first (see Authentication). The remaining defaults work for a basic per-user memory; use the advanced controls only when you need intentional sharing, a narrower scope, or different ingest and recall behavior.

### User id and Group ids (shared memory)

The memory belongs to the person calling the agent: both tools store and recall under their user id, which the server sets for each call. It is not a setting: neither the node, a call's settings nor the agent's tool arguments can name another user, and a tool call that names a user id is refused. A call with no caller (a run started by no person) stores nothing, and recalls only from the node's group ids. A pipeline saved with a User id on the node is refused at validate, at publish and when it starts ("\"user_id\" must be empty: xTrace Memory no longer takes a User id, since each caller's memory is kept under their own user; remove the setting"): remove that setting. One saved with the old setting empty (`"user_id": ""`), or without it, starts as before.

Group IDs are the node's setting: a comma-separated scope for memory shared by everyone who calls the node. What a caller remembers on a node with Group ids is stored with those groups, so every caller of the node recalls it; what a caller remembers on a node with none stays theirs alone. Use them only when memories should be visible across users or agents. Neither a call's settings nor the agent's tool arguments can change them, and a tool call that names them is refused.

### Ingest behavior

Synchronous ingest is on by default, so `remember` waits for extraction to reach a terminal state or the configured 30-second timeout. Turn it off only when the caller can tolerate a pending job. Artifact extraction is off by default; enable it only when that extra extraction is necessary.

### Recall behavior

`compose` is the default recall mode and returns an injected-context block as well as ranked rows. Use `retrieve` when the caller needs only the ranked records. The recall limit defaults to 10 and is clamped from 1 to 100; increase it only when the agent can make use of the additional context.

### Agent and App scope

Optional agent and app IDs are attached at ingest and both narrow recall. Use them to partition one organization memory pool within a user or group scope. Both are the node's settings, and neither is a scope by itself: on a call with no caller and a node with no Group ids, recall answers that a scope is needed and sends nothing.

## Authentication

The node has no API key, org id or base URL field and holds none of them. Its service
declares an `xtrace` credential, so they are held by an **Agent Connections** connection
of the xTrace type: add one in Settings → Agent Connections with your xTrace API key
(`xtk_...`) and the org id it belongs to (`org_...`), both from the Developer Portal at
[app.xtrace.ai](https://app.xtrace.ai) → Settings → API Keys, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The connection's **Region** picks the API:
**Production** (`https://api.production.xtrace.ai`, the default) or **Staging**
(`https://api.staging.xtrace.ai`); its **Custom endpoint**, when filled, names another
deployment and is used in place of the region. A deployment behind a private CA, or with a
self-signed certificate, takes that CA's PEM certificate in the connection's **CA
certificate**, trusted beside the usual roots and the server's outbound CA, never instead
of them, and used only with a Custom endpoint. The node fetches its key when the
pipeline starts; `ROCKETRIDE_XTRACE_APIKEY` is not read. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

### Errors

Failed HTTP requests are returned to the tool as failed result objects; idempotent retrieval retries rate limits, server errors, and timeouts, while ingestion avoids ambiguous retries that could duplicate memory. A redirect is not followed. The `error` field names what is wrong and where to fix it, never the key, the org id, a host or xTrace's own text, but for the one exception at the end:

- a key (or org id) xTrace refuses (401 or 403): `xTrace Memory: xTrace refused the key: check the connection chosen for this node in Agent Connections`;
- xTrace out of reach: `xTrace Memory: could not reach xTrace (unreachable | timed out | TLS refused): check the connection chosen for this node in Agent Connections`;
- any other status keeps its message, naming the status only: `xtrace_memory: request failed (HTTP <status>): HTTPError`;
- an ingest job xTrace reports as failed (`remember`, `status: failed`): xTrace's own reason for it, sanitized: no URL, host or key, one line, bounded (an org id xTrace writes into it is not recognized as one).

## Upstream docs

- [xTrace Memory documentation](https://docs.mem.xtrace.ai)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `xtrace_memory.agent_id` | `string` | **Agent id**<br/>Optional agent scope stamped on ingested memories and AND-narrowed on recall. The node's setting; it narrows a user or group scope and is never a whole scope by itself. | `""` |
| `xtrace_memory.app_id` | `string` | **App id**<br/>Optional app scope stamped on ingested memories and AND-narrowed on recall. The node's setting; it narrows a user or group scope and is never a whole scope by itself. | `""` |
| `xtrace_memory.extract_artifacts` | `boolean` | **Extract artifacts**<br/>Opt into artifact extraction (the most expensive stage). Facts and episodes are always extracted. Leave off unless you need it. | `false` |
| `xtrace_memory.group_ids` | `string` | **Group ids (shared memory)**<br/>Optional. Comma-separated group ids (grp_...) for memory shared by everyone who calls this node. Leave empty for memory private to each caller. The node's setting: neither a call nor the agent can name another group. | `""` |
| `xtrace_memory.ingest_timeout` | `integer` | **Ingest timeout (s)**<br/>Max seconds to wait/poll for an ingest job to reach a terminal state. | `30` |
| `xtrace_memory.search_limit` | `integer` | **Recall limit**<br/>Maximum number of memory rows to retrieve per recall. | `10` |
| `xtrace_memory.search_mode` | `string` | **Recall mode**<br/>'compose' returns a ready-to-inject markdown context block (LLM-selected); 'retrieve' returns ranked rows only. | `"compose"` |
| `xtrace_memory.show_advanced` | `boolean` | **Advanced settings**<br/>Show advanced options. The defaults work for most cases, leave off for a simple setup. | `false` |
| `xtrace_memory.wait` | `boolean` | **Synchronous ingest**<br/>When on, ingest waits (up to ~30s) for extraction to finish so the agent gets a terminal result. When off, ingest returns immediately and runs in the background. | `true` |

## Dependencies

- `httpx`
- `tenacity`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_xtrace_memory)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
