# tool_xtrace_memory

A RocketRide tool node that gives an agent persistent, shared xTrace memory. Pick it when agents need cross-session context for a user or group, rather than the run-scoped memory used internally by an agent.

## About xTrace Memory

xTrace Memory is a service for storing conversation-derived memory and retrieving relevant context later. It is designed to let separate agents share an organization- or group-scoped memory pool.

## What it does

The node has no data lanes and exposes explicit store and recall operations. `remember` ingests conversation turns and returns the ingest-job state; `recall` searches the configured scope and can return a ready-to-inject context block. Unlike a run-scoped scratchpad, this store is not cleared when a session opens, so agents pointing at the same scope can use the same memories.

## As a tool

The prefix defaults to `xtrace`.

| Function | Description |
|---|---|
| `xtrace.remember` | Ingest conversation turns into shared persistent memory. |
| `xtrace.recall` | Search memory for context relevant to a required query. |

`remember` accepts either `messages` (preferred: objects with `role` and `content`) or one `content` value, plus optional `user_id` and `conv_id`. It returns `success`, `status`, `job_id`, `memories_created`, and `error`; missing content or user scope returns a failed result. `recall` accepts `query`, optional `user_id`, `group_ids`, `mode`, and `limit`, and returns `context`, ranked `results`, `count`, and `error`. A recall with no user, group, agent, or app scope returns an error instead of searching the entire organization.

## Configuration

Choose an xTrace connection for the node first (see Authentication). The remaining defaults work for a basic per-user memory; use the advanced controls only when you need intentional sharing, a narrower scope, or different ingest and recall behavior.

### User id and Group ids (shared memory)

A configured user ID supplies the default owner for both tools. Group IDs are a comma-separated shared scope; use them only when memories should be visible across users or agents. A call can override these values, so keep the configured scope narrow when the same node serves different requests.

### Ingest behavior

Synchronous ingest is on by default, so `remember` waits for extraction to reach a terminal state or the configured 30-second timeout. Turn it off only when the caller can tolerate a pending job. Artifact extraction is off by default; enable it only when that extra extraction is necessary.

### Recall behavior

`compose` is the default recall mode and returns an injected-context block as well as ranked rows. Use `retrieve` when the caller needs only the ranked records. The recall limit defaults to 10 and is clamped from 1 to 100; increase it only when the agent can make use of the additional context.

### Agent and App scope

Optional agent and app IDs are attached at ingest and both narrow recall. Use them to partition one organization memory pool; both values participate in the recall scope.

## Authentication

The node has no API key, org id or base URL field and holds none of them. Its service
declares an `xtrace` credential, so they are held by an **Agent Connections** connection
of the xTrace type: add one in Settings → Agent Connections with your xTrace API key
(`xtk_...`) and the org id it belongs to (`org_...`), both from the Developer Portal at
[app.xtrace.ai](https://app.xtrace.ai) → Settings → API Keys, then choose it for the node
(for yourself, your team or the workspace). The connection's **Region** picks the API:
**Production** (`https://api.production.xtrace.ai`, the default) or **Staging**
(`https://api.staging.xtrace.ai`); its **Custom endpoint**, when filled, names another
deployment and is used in place of the region. The node reaches xTrace
through the egress proxy, which writes the connection's key into the `x-api-key` header
and its org id into `X-Org-Id`; the node's requests carry neither, and
`ROCKETRIDE_XTRACE_APIKEY` is not read. A pipeline started with no connection chosen for
the node is refused with `TASK_AUTH_REQUIRED` naming the node ("no connection chosen").
A pipe saved before connections existed still opens: the `api_key` it stored is dropped
when it is converted, and the `org_id` and `base_url` it stored are named in warnings so
the connection chosen holds that org id and reaches that endpoint: the Production region
for production, the Staging region for staging, and that endpoint as its custom endpoint
for any other: an `https://` endpoint, or a plain `http://` one only at a private address
on a RocketRide server whose `egress.allow_private` is on (see below).

The node no longer honours `HTTPS_PROXY` or `NO_PROXY` in the engine's environment (its
old `requests` calls did): its requests go to the egress proxy only. An operator's
outbound proxy is the egress proxy's setting now, read from the RocketRide server's own
environment.

### What a custom endpoint can no longer reach

The node's old `base_url` was any URL, which the engine reached itself. A custom endpoint
on the connection is reached by the egress proxy instead, under the RocketRide server's
network rules, so two xTrace deployments the node reached before are out of its reach
now, and a third will be when engines run in containers:

- **An xTrace on a public address over plain `http://`.** The egress proxy sends the
  xTrace key across a public network over TLS only. Put TLS (`https://`) in front of the
  xTrace server, or, on a RocketRide server of your own, reach it at its private address
  with `egress.allow_private` on.
- **An xTrace at a loopback or private address where `egress.allow_private` is off** (the
  hosted server, or a server of your own with the setting off): the proxy reaches no
  loopback or private address (`localhost`, `10.x`, `192.168.x`) there, where the old
  engine request reached it. Every engine runs today as a subprocess of the RocketRide
  server, on its machine, so `localhost` still means the machine it meant before; the
  private-address rule applies to it all the same.
- **An xTrace beside the engine, when engines run in containers** (a runtime not built
  yet; today every engine is a subprocess of the server). `localhost` and `127.0.0.1` in
  the custom endpoint will then mean the RocketRide server host, where the proxy runs, not
  the engine's container, so an xTrace running as a sidecar in that container will not be
  reachable at `localhost`: give the connection an address the RocketRide server can
  reach.

These are accepted as stated losses (Rod, 2026-12-05), as the same losses in
`tool_cognee` are; a per-connection switch to reach them is plan row R481.

### Errors

Failed HTTP requests are returned to the tool as failed result objects; idempotent retrieval retries rate limits, server errors, and timeouts, while ingestion avoids ambiguous retries that could duplicate memory. A redirect is not followed. The `error` field names what is wrong and where to fix it, never the key, the org id, a host or xTrace's own text, but for the one exception at the end:

- a key (or org id) xTrace refuses (401 or 403): `xTrace Memory: xTrace refused the key: check the connection chosen for this node in Agent Connections`;
- the egress proxy out of reach: `xTrace Memory: could not reach xTrace (unreachable | timed out | TLS refused): check the connection chosen for this node in Agent Connections`;
- a request the egress proxy refuses itself (no connection, a request its rules do not allow, xTrace out of its reach): `xTrace request refused by the egress proxy: <reason>`, the proxy's own sentence;
- any other status keeps its message, naming the status only: `xtrace_memory: request failed (HTTP <status>): HTTPError`;
- an ingest job xTrace reports as failed (`remember`, `status: failed`): xTrace's own reason for it, sanitized: no URL, host or key, one line, bounded (an org id xTrace writes into it is not recognized as one).

## Upstream docs

- [xTrace Memory documentation](https://docs.mem.xtrace.ai)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `xtrace_memory.agent_id` | `string` | **Agent id**<br/>Optional agent scope stamped on ingested memories and AND-narrowed on recall. | `""` |
| `xtrace_memory.app_id` | `string` | **App id**<br/>Optional app scope stamped on ingested memories and AND-narrowed on recall. | `""` |
| `xtrace_memory.extract_artifacts` | `boolean` | **Extract artifacts**<br/>Opt into artifact extraction (the most expensive stage). Facts and episodes are always extracted. Leave off unless you need it. | `false` |
| `xtrace_memory.group_ids` | `string` | **Group ids (shared memory)**<br/>Optional. Comma-separated group ids (grp_...) to share memory across users/agents. Leave empty for private memory. | `""` |
| `xtrace_memory.ingest_timeout` | `integer` | **Ingest timeout (s)**<br/>Max seconds to wait/poll for an ingest job to reach a terminal state. | `30` |
| `xtrace_memory.search_limit` | `integer` | **Recall limit**<br/>Maximum number of memory rows to retrieve per recall. | `10` |
| `xtrace_memory.search_mode` | `string` | **Recall mode**<br/>'compose' returns a ready-to-inject markdown context block (LLM-selected); 'retrieve' returns ranked rows only. | `"compose"` |
| `xtrace_memory.show_advanced` | `boolean` | **Advanced settings**<br/>Show advanced options. The defaults work for most cases, leave off for a simple setup. | `false` |
| `xtrace_memory.user_id` | `string` | **User id**<br/>Who this memory belongs to (used to store and recall). Can be passed by the agent per call. | `""` |
| `xtrace_memory.wait` | `boolean` | **Synchronous ingest**<br/>When on, ingest waits (up to ~30s) for extraction to finish so the agent gets a terminal result. When off, ingest returns immediately and runs in the background. | `true` |

## Dependencies

- `httpx`
- `tenacity`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_xtrace_memory)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
