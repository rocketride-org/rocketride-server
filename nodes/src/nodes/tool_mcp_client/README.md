# tool_mcp_client

A RocketRide tool node that connects to an external [Model Context Protocol](https://modelcontextprotocol.io/) server and exposes its tools to AI agents.

## About Model Context Protocol

Model Context Protocol is a protocol for connecting AI applications to tools
and data sources. MCP servers publish their available tools and accept calls
using the protocol; this node makes those published tools available in a
RocketRide agent.

## What it does

Connects to an MCP server over one of three transports (STDIO (local subprocess), Streamable HTTP, or legacy HTTP+SSE), performs the MCP `initialize` handshake, discovers the server's tools via `tools/list` when the pipeline starts, and exposes them to agent nodes. Agents then discover and invoke these tools during their reasoning loop; each call is forwarded to the server as `tools/call` on the caller's own MCP session (see [The caller's session](#the-callers-session)) and the raw MCP result is returned.

This node has no pipeline lanes: it is a control-plane tool node, connected to agents via the `tools` invoke channel.

## As a tool

The node registers exactly the tools returned by the connected server. Each
tool is registered as `<serverName>.<toolName>`, and pipeline agents address it as
`<node id>.<serverName>.<toolName>`, where the node id is this node's id in the
pipeline; `serverName` defaults to `mcp` (or to the node catalog name when present). The argument schema and returned value are
the discovered server contract. Malformed input, an unknown namespace, a
disconnected client, or a server failure raises an error rather than looking
like an empty result.

Tools are namespaced as `<node id>.<serverName>.<toolName>` (e.g. `mcp_client_1.mcp.search_docs` for a node with id `mcp_client_1`), where `serverName` is set in configuration. Tools are discovered at pipeline startup and cached, and the cache is re-read from the server whenever an agent discovers its tools or asks for a tool the cache does not know (at most once per second), so a server that adds or renames tools while the pipeline runs is picked up without a restart. A changed catalog is reported as a pipeline warning naming the added and removed tools. A tool that is still unknown after that refresh is refused with an explicit `ToolUnavailableError` and is never sent to the server, so an agent sees a clear failure rather than a plausible-looking answer.

The implementation is plain JSON-RPC 2.0 over `subprocess` (stdio) or `httpx` (the two HTTP transports), with no MCP SDK dependency and no extra packages to install. The HTTP transports share one connection pool per pipeline, built when the pipeline starts and closed when it ends; it keeps no cookies between requests. The node's HTTP client ignores proxy settings and `.netrc` from the engine's environment, but trusts the system's certificate store (through which OpenSSL also honours `SSL_CERT_FILE` and `SSL_CERT_DIR`), so self-hosted servers behind a private CA keep working. A redirect off the connection's origin is refused before it is sent, so it never receives the connection's headers, its bearer token or the MCP session id. Each request has a 20-second timeout.

---

## Configuration

The node's own settings are only about its use of the server: the **Server
name** its tools are namespaced under, the **Allowed tools**, and how long a
caller's session is kept. Which server it reaches, by which transport, and
every secret are the connection's, so one pipeline serves every caller with
the server their own connection names.

### Transports

The transport is the node's MCP server connection's (see
[Agent Connections](#agent-connections)): its **Transport**, the
connection's credential mode, defaults to **HTTP (Streamable HTTP)**
(`streamableHttp`), and each transport holds its own fields. The directory
also registers the Butterbase MCP Client preset, which takes a Butterbase
connection instead and always uses Streamable HTTP (see Notes).

| Transport | Credential mode | The connection holds |
|---|---|---|
| STDIO (subprocess) | `stdio` | The command line (`python -m rocketride_mcp` unless changed) and the server's environment variables |
| HTTP (Streamable HTTP), the default | `streamableHttp` | The endpoint URL, a bearer token, headers, a CA certificate |
| Legacy HTTP+SSE | `sse` | The SSE URL, a bearer token, headers, a CA certificate |

### Server name

The server name is the middle part of the agent-visible
`<node id>.<serverName>.<toolName>` name. Tools of several MCP Client nodes on one
agent never collide, since each name starts with its node's id, so the default
`mcp` serves for each of them.

### STDIO transport

Launches a local subprocess as the MCP server and speaks JSON-RPC over its stdin/stdout. The subprocess does not inherit the engine's environment. It gets three things, with `PYTHONUNBUFFERED=1` set:

- What the operating system needs to start a process: the executable search path, the home and temp directories, the locale, the Windows system folders, TLS trust and proxy settings, and the `VIRTUAL_ENV`, `LC_*` and `XDG_*` variables.
- The `PYTHON*`, `UV_*` and `PIP_*` variables whose names do not look like secrets. `UV_PUBLISH_TOKEN` or `UV_INDEX_<NAME>_PASSWORD`, for example, does not pass.
- The connection's **Environment variables**, one `NAME=value` per line.

A server that needs anything else gets it only by setting it there: `AWS_PROFILE`, say, or the `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` the RocketRide MCP server (`python -m rocketride_mcp`) reads. No `ROCKETRIDE_*` variable reaches it from the engine: that is the clients' namespace. A value there is written as the server needs it; nothing fills a `${...}` placeholder. A server that stops at start for a missing variable gets an error naming this setting. The engine's own `RR_*` settings, its cloud identity and provider keys (such as `OPENAI_API_KEY`) never reach it. This applies to self-hosted engines only: RocketRide Cloud refuses the STDIO transport.

Most published MCP servers start from a package runner and read their credentials from the environment. For example, the GitHub server takes the command line `npx -y @modelcontextprotocol/server-github` and reads its token from `GITHUB_PERSONAL_ACCESS_TOKEN`: both go in the connection, the command line as written and the token among its **Environment variables**, which are kept secret. A variable set there overrides an operating-system variable of the same name. The STDIO transport is not available on RocketRide Cloud; use an HTTP transport there.

### Streamable HTTP transport

Connects to a modern Streamable HTTP MCP endpoint (spec 2025-03-26 transport). Handles both plain-JSON and SSE-streamed responses and tracks the `Mcp-Session-Id` returned by the server, which is kept for the caller's later requests (see **Keep session**). The protocol lets a server return no `Mcp-Session-Id`; such a server's sessions are not kept.

### Keep session (minutes)

Streamable HTTP only, default 30, from 0 to 10080 (seven days, the longest node state keeps a value). How long a caller's MCP session, with whatever the server keeps in it, stays theirs after the last request that used it: the node saves its `Mcp-Session-Id` in the caller's node state for that long, and each later request of the caller that sends the server anything rejoins it and starts the time again (a request that only lists the tools while the catalog is fresh sends nothing). Keeping a session needs the server to return an `Mcp-Session-Id` at `initialize`: from a server that returns none the node has no id to save, so each request starts a new session whatever this value is. The server may end a session sooner; the next call on it then gets HTTP 404, and the node makes the call again on a new session, saved in place of the old one when this value is above 0 and the new session has an id. `0` ends the session with each request (a best-effort `DELETE`).

### Legacy HTTP+SSE transport

Connects to an older two-channel MCP server: a long-lived SSE `GET` stream for responses (read on a background thread) plus an `endpoint` event that supplies the session-specific POST URL for requests.

The connection is validated when it is saved: the command line is required for `stdio`, and the URL for `streamableHttp` and `sse`.

### Allowed tools

Lists the server's tools the agent may see, by the name the server gives them (`search_issues`, not `mcp.search_issues`). Leave it empty to expose every tool. Use it to keep write or delete tools away from an agent that only needs to read, or to shorten a long catalog. Tools outside the list are left out of the agent's catalog and a call to one is refused as unknown without reaching the server. A listed name the server does not offer is reported in a warning when the agent discovers the server's tools, together with the names it does offer.

The list is a per-call setting: a pipeline can expose it as a parameter, so each call can narrow the server's tools differently. An agent cannot set it.

---

## Authentication

The node holds no secret, and no address, of its own: both are its MCP server connection's (see **Agent Connections** below). For the HTTP transports (`streamableHttp` and `sse`) it sends the connection's bearer token as an `Authorization: Bearer <token>` header, and its **Headers**, on every request. A server that asks for no secret takes a connection with an empty token and no headers. A connection whose URL carries a user name or password before its host fails to start; an `@` in its path (`/@org/server/mcp`) is fine.

The STDIO transport takes its secrets as environment variables: the connection's **Environment variables** (see **STDIO transport** above), kept secret as the token is. A node fails to start when an argument of the connection's command line is a URL with a user name or password. Options such as `--api-key=...` on the command line are not looked at: the command line is shown with the connection's plain fields, so a secret belongs in its environment variables all the same.

### Agent Connections

The node always takes an **MCP server connection** from Settings → Agent Connections, chosen for the node for yourself, your team or the workspace; the pipeline names the connection, never the server. The connection's **Transport** is its credential mode:

- **HTTP (Streamable HTTP)** and **Legacy HTTP+SSE**: the server's URL, `http://` or `https://` (the Streamable HTTP endpoint, such as `https://mcp.example.com/mcp`, or the legacy server's SSE URL, such as `http://127.0.0.1:8000/sse`), the **Bearer token** the server issued, its **Headers** (one `Name: value` per line, a key the server takes in a header among them), or both, and its **CA certificate** if it has its own. The connection may not hold both a token and an `Authorization` header.
- **STDIO (subprocess)**: the **Command line** that starts the server and the **Environment variables** it reads. The connection holds a STDIO server to one program: whoever may edit the connection decides which process receives those variables.

Over HTTP the token and the headers go only to the URL's server and port, over the same scheme, and under the path the URL sits in (`/` for `https://mcp.example.com/mcp`, `/v1` for `https://mcp.example.com/v1/mcp`): a token saved for an `https` server is never sent over `http`, and one saved for an `http` server goes over `http` only. The node fetches the connection when the pipeline starts, keeps it for that caller until the pipeline ends, and holds every request to that origin before it is sent: a redirect off the server, or under another path on it, and a legacy transport's message URL elsewhere, are refused, never followed with the token; the refusal names no URL, since the connection's path can hold its key. A connection's server may be on a private network: the token goes to the connection's host name and nowhere else. A connection may give its server's own CA certificate (a private CA or a self-signed certificate): the node then trusts that CA and the operator's outbound CA only, not the public roots, and a server presenting a public certificate is refused saying so. Without one it trusts the system's store and the operator's CA.

The **Butterbase** preset always runs on a Butterbase connection: it calls `/mcp` on the connection's server, the production server (`https://api.butterbase.ai`) or the connection's custom endpoint (an `http://` or `https://` URL), and sends the connection's key only to that server, over the same scheme, under its path.

---

## Notes

### The caller's session

An MCP session carries whatever the server keeps for it (open browser pages, a working directory, notes in memory), so it is the caller's working area, never shared with another caller of the same pipeline. A request starts its session when it first needs the server, and holds it until it ends:

- **Streamable HTTP**: the session is kept for the caller's later requests by the `Mcp-Session-Id` saved in their node state (key `mcp_client.session.<digest of the connection's endpoint and headers>`), for **Keep session** minutes after the last request that used it. A server may return no `Mcp-Session-Id`; then there is no id to save, and each request starts a new session. Nothing tells the node that a caller has left. When the keep time runs out, the node forgets the saved id: it sends the server nothing and does not end the session there (a kept session is never deleted at a request's end either), so what the session holds on the server is cleaned up by the server's own policy. The server may also end a session sooner, also in the middle of a request; the next call on it then gets HTTP 404 and runs again on a new session, saved in its place when the keep time is above 0. Two first requests of one caller that each start a session keep one: the id saved first wins, and the other request rejoins that session and ends its own on the server, so none is left there that no request will end.
- **STDIO**: the server is a child process of the engine that serves the request. It cannot be reached from another request or engine, so each request that calls a tool spawns its own server and terminates it when the request ends, also when the request failed or was cancelled. Whatever the server held in memory is gone with it. Spawning costs a process start and an `initialize` per request (for a `npx`-launched server, typically one to several seconds); a request that only lists the tools while the catalog is fresh spawns nothing.
- **Legacy HTTP+SSE**: the session lives on its open stream, so, like STDIO, it lasts one request. The stream has no read timeout, so a server that sends nothing between calls keeps the session. When the stream ends inside the request (the server closed it, the connection broke, or a call got no answer within its timeout, as on a connection whose peer is gone), the next call opens a new session; a call waiting on the stream when it ends fails at once and is not sent again, since the server may have run it.

The tool catalog is not a caller's: it is read once when the pipeline starts, on a session ended at once, and refreshed through the asking request's session.

### Butterbase preset

`services.butterbase.json` in this directory defines **Butterbase MCP Client**, a branded preset that reuses this node's implementation (not a separate node). It always speaks Streamable HTTP and calls `/mcp` on its Butterbase connection's server (`https://api.butterbase.ai/mcp` on the production server), namespaces tools as `butterbase.<tool>` (e.g. `butterbase.init_app`), and sends the Butterbase API key (`bb_sk_...`, created in the Butterbase dashboard) its Butterbase connection holds. Prerequisite: enable Developer Mode on your Butterbase app so the agent can create and modify resources.

---

### Runtime behavior

- Protocol versions advertised during `initialize`: `2024-11-05` for STDIO, `2025-11-25` for Streamable HTTP and SSE.
- Tool calls must use the fully namespaced `<node id>.<serverName>.<toolName>` form; a call whose server name differs from this node's `serverName` is rejected.
- At pipeline start the node starts a session of its own, reads the catalog and ends it; a failed handshake or tool discovery fails pipeline startup with a warning. Callers' sessions are started by their requests (see [The caller's session](#the-callers-session)).
- Tool discovery follows `tools/list` pagination: the client requests pages until the server returns no `nextCursor` (missing or `null`), forwarding each cursor unchanged, `""` included (the MCP spec makes it a valid cursor); a server that answers `""` with page one again has ended its list there, and that last request may be one past the page or time limit below. A catalog of more than 100 pages or 5000 entries, a listing still unfinished after 60 seconds, a repeated cursor, a tool name already listed on an earlier page, or a malformed page is refused with an error that names the page; a transport failure on any page (an HTTP timeout or error status, a JSON-RPC error, the stdio server exiting) is reported with the transport's own message. Either way, at startup the pipeline fails with a warning, and on a refresh the previous catalog is kept and a warning is raised. The 60-second check runs before each page request and doesn't cut short a request already in flight, which runs under the transport's own timeout.

---

### Zero-argument tools

Some MCP tools take no arguments (their input schema is empty). Strict reasoning-model agents can silently drop such a tool from their catalog when it is advertised with an empty JSON Schema. To keep these tools usable everywhere, the client normalizes an empty input schema to carry a single optional placeholder argument (`rr_no_args`) before presenting the tool to an agent. RocketRide records which cached tools received that synthesized placeholder and strips it only for those tools before the call, so the MCP server never receives it. A tool that genuinely declares an argument named `rr_no_args` continues to receive that argument unchanged.

---

## Upstream docs

- [Model Context Protocol specification](https://modelcontextprotocol.io/)
- [Butterbase documentation](https://docs.butterbase.ai)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Butterbase MCP Client (`services.butterbase.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `serverName` | `string` | **Server name**<br/>Namespace prefix for the discovered tools: &lt;serverName&gt;.&lt;toolName&gt; (example: butterbase.init_app). | `"butterbase"` |
| `sessionKeepMinutes` | `integer` | **Keep session (minutes)**<br/>How long a caller's Butterbase MCP session stays theirs after their last request: their next request rejoins it by its Mcp-Session-Id. The server may end it sooner, and then the next request starts a new one. 0 ends the session with each request. | `30` |

### MCP Client (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `serverName` | `string` | **Server name**<br/>Namespace prefix for tools: &lt;serverName&gt;.&lt;toolName&gt; (example: local.echo) | `"mcp"` |
| `allowedTools` | `array` | **Allowed tools**<br/>Expose only these tools from the server to the agent. Leave empty to expose every tool. |  |
| `allowedTools[].toolName` | `string` | **Tool name**<br/>Name of the tool as the server lists it, without the server name prefix | `""` |
| `sessionKeepMinutes` | `integer` | **Keep session (minutes)**<br/>Streamable HTTP only: how long a caller's MCP session, with whatever the server keeps in it, stays theirs after their last request: their next request rejoins it by its Mcp-Session-Id. The server may end it sooner, and then the next request starts a new one. 0 ends the session with each request. | `30` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_mcp_client)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
