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

The implementation is plain JSON-RPC 2.0 over `subprocess` (stdio) or `httpx` (the two HTTP transports), with no MCP SDK dependency and no extra packages to install. The HTTP transports share one connection pool per pipeline, built when the pipeline starts and closed when it ends; it keeps no cookies between requests. The node's HTTP client ignores proxy settings and `.netrc` from the engine's environment, but trusts the system's certificate store (through which OpenSSL also honours `SSL_CERT_FILE` and `SSL_CERT_DIR`), so self-hosted servers behind a private CA keep working. A redirect to another host, port or scheme receives none of the node's configured headers, its bearer token or its MCP session id. Each request has a 20-second timeout.

---

## Profiles

The profile is the transport. MCP Client's **Transport** selector defaults to
**HTTP (Streamable HTTP)** (`streamable-http`), marked below. The directory
also registers the Butterbase MCP Client preset, which has no selector: it
pins the transport to `streamable-http`, so it adds no row of its own (see
Notes).

| Profile | Transport | Notes |
|---|---|---|
| STDIO (subprocess) | `stdio` | Launches a command line; `python -m rocketride_mcp` unless changed |
| HTTP (Streamable HTTP) **(default)** | `streamable-http` | Enter endpoint URL |
| Legacy HTTP+SSE | `sse` | Enter SSE endpoint URL |

## Configuration

Choose the transport first, then provide only the connection values it uses.
The default is Streamable HTTP, which needs the server's endpoint URL; choose
STDIO to launch the server as a local subprocess, which starts the RocketRide
MCP server unless the command line is changed.

### Server name

The server name is the middle part of the agent-visible
`<node id>.<serverName>.<toolName>` name. Tools of several MCP Client nodes on one
agent never collide, since each name starts with its node's id, so the default
`mcp` serves for each of them.

### STDIO transport

Launches a local subprocess as the MCP server and speaks JSON-RPC over its stdin/stdout. The subprocess does not inherit the engine's environment. It gets three things, with `PYTHONUNBUFFERED=1` set:

- What the operating system needs to start a process: the executable search path, the home and temp directories, the locale, the Windows system folders, TLS trust and proxy settings, and the `VIRTUAL_ENV`, `LC_*` and `XDG_*` variables.
- The `PYTHON*`, `UV_*` and `PIP_*` variables whose names do not look like secrets. `UV_PUBLISH_TOKEN` or `UV_INDEX_<NAME>_PASSWORD`, for example, does not pass.
- The variables set in **Environment variables**, and, with **Sign in with** set to an MCP server connection, the connection's **Secret environment variables**.

A server that needs anything else gets it only by setting it there: `AWS_PROFILE`, say, or the `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` the RocketRide MCP server (`python -m rocketride_mcp`) reads. No `ROCKETRIDE_*` variable reaches it from the engine: that is the clients' namespace. A value there is written as the server needs it; nothing fills a `${...}` placeholder. A server that stops at start for a missing variable gets an error naming this setting. The engine's own `RR_*` settings, its cloud identity and provider keys (such as `OPENAI_API_KEY`) never reach it. This applies to self-hosted engines only: RocketRide Cloud refuses the STDIO transport.

Most published MCP servers start from a package runner and read their credentials from the environment. For example, the GitHub server takes the command line `npx -y @modelcontextprotocol/server-github` and reads its token from `GITHUB_PERSONAL_ACCESS_TOKEN`. **Environment variables** is for values that are not secret (a log level, a region): it is saved in the pipeline. A key or token goes in an MCP server connection's **Secret environment variables**, one `NAME=value` per line, with **Sign in with** set to that connection; a name set in both takes the connection's value. A variable set here overrides an operating-system variable of the same name. The STDIO transport is not available on RocketRide Cloud; use an HTTP transport there.

Older configs that used separate `command` + `args` fields are still accepted for backwards compatibility.

### Streamable HTTP transport

Connects to a modern Streamable HTTP MCP endpoint (spec 2025-03-26 transport). Handles both plain-JSON and SSE-streamed responses and tracks the `Mcp-Session-Id` returned by the server, which is kept for the caller's later requests (see **Keep session**). The protocol lets a server return no `Mcp-Session-Id`; such a server's sessions are not kept.

### Keep session (minutes)

Streamable HTTP only, default 30, from 0 to 10080 (seven days, the longest node state keeps a value). How long a caller's MCP session, with whatever the server keeps in it, stays theirs after the last request that used it: the node saves its `Mcp-Session-Id` in the caller's node state for that long, and each later request of the caller that sends the server anything rejoins it and starts the time again (a request that only lists the tools while the catalog is fresh sends nothing). Keeping a session needs the server to return an `Mcp-Session-Id` at `initialize`: from a server that returns none the node has no id to save, so each request starts a new session whatever this value is. The server may end a session sooner; the next call on it then gets HTTP 404, and the node makes the call again on a new session, saved in place of the old one when this value is above 0 and the new session has an id. `0` ends the session with each request (a best-effort `DELETE`).

### Legacy HTTP+SSE transport

Connects to an older two-channel MCP server: a long-lived SSE `GET` stream for responses (read on a background thread) plus an `endpoint` event that supplies the session-specific POST URL for requests.

Configuration is validated at save time: `commandLine` is required for `stdio`, `endpoint` for `streamable-http`, and `sse_endpoint` for `sse`.

### Allowed tools

Lists the server's tools the agent may see, by the name the server gives them (`search_issues`, not `mcp.search_issues`). Leave it empty to expose every tool. Use it to keep write or delete tools away from an agent that only needs to read, or to shorten a long catalog. Tools outside the list are left out of the agent's catalog and a call to one is refused as unknown without reaching the server. A listed name the server does not offer is reported in a warning when the agent discovers the server's tools, together with the names it does offer.

The list is a per-call setting: a pipeline can expose it as a parameter, so each call can narrow the server's tools differently. An agent cannot set it.

---

## Authentication

For the HTTP transports (`streamable-http` and `sse`), a bearer token and any header holding a key are an MCP server connection's (see **Agent Connections** below): the node holds none of its own, and sends the connection's token as an `Authorization: Bearer <token>` header, and its secret headers, on every request. The node's own `headers` are for values that are not secret: they are saved in the pipeline and not masked in the configuration panel. A node whose headers name `Authorization`, `Proxy-Authorization`, `Cookie`, `X-API-Key`, `Api-Key` or `X-Auth-Token` (in any letter case) fails to start. That list catches the usual names a key travels under, not every one: a key under another header name belongs in the connection all the same. Without a connection, an endpoint URL with a user name or password before its host fails to start; an `@` in its path (`/@org/server/mcp`) is fine.

The STDIO transport takes its secrets as environment variables: the connection's **Secret environment variables** (see **STDIO transport** above). The node's own **Environment variables** are not masked in the configuration panel. A node fails to start when one of them is named as a secret (its last word `KEY`, `API_KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `PWD`, `PAT` or `CREDENTIALS`, in any letter case) or holds a URL with a user name or password, and when an argument of the command line is such a URL. Other names, other values, and options such as `--api-key=...` on the command line are not looked at: a secret there belongs in the connection all the same.

### Agent Connections

**Sign in with** is `none` (the default: a server that asks for no secret; no connection is asked for), or an **MCP server connection** from Settings → Agent Connections, chosen for the node for yourself, your team or the workspace. For an HTTP transport the connection names the server's URL, `http://` or `https://` (its host, and optionally the path every endpoint stays under, such as `https://mcp.example.com/v1`), and the bearer token the server issued, its **Secret headers** (one `Name: value` per line), or both; a header name the node's own headers also set takes the connection's value, and the connection may not hold both a token and an `Authorization` header. For STDIO it names the **Secret environment variables** the server process reads, and its URL and token are not used. The command line is the pipeline's: the connection cannot hold a STDIO server to one program, so whoever may edit the pipeline decides which process receives those variables.

On a connection the node's endpoint must be on the connection's server and port, over the same scheme, and under its path: a token saved for an `https` server is never sent over `http`, and one saved for an `http` server goes over `http` only. A user name and password written before the host in the connection's URL are not used: they are no part of that comparison, and are never sent. The connection keeps its URL as written, and whoever may see the connection sees it, a login in it included: put the token in the connection's own field. The node's own endpoint may not carry a user name or password on a connection, or the start is refused: the connection's token signs every request. The node fetches the connection when the pipeline starts, keeps it for that caller until the pipeline ends, and holds every request to the connection's origin before it is sent: a redirect off the server, or under another path on it, and a legacy transport's message URL elsewhere, are refused, never followed with the token. A connection's server may be on a private network: the token goes to the connection's host name and nowhere else. A connection may give its server's own CA certificate (a private CA or a self-signed certificate): the node then trusts that CA and the operator's outbound CA only, not the public roots, and a server presenting a public certificate is refused saying so. Without one it trusts the system's store and the operator's CA. The secret headers go with the token, under the same rules.

The **Butterbase** preset always runs on a Butterbase connection: the connection's key, sent only to the production server (`https://api.butterbase.ai`) or to the connection's custom endpoint (an `http://` or `https://` URL), where the node's endpoint must then be, over the same scheme.

---

## Notes

### The caller's session

An MCP session carries whatever the server keeps for it (open browser pages, a working directory, notes in memory), so it is the caller's working area, never shared with another caller of the same pipeline. A request starts its session when it first needs the server, and holds it until it ends:

- **Streamable HTTP**: the session is kept for the caller's later requests by the `Mcp-Session-Id` saved in their node state (key `mcp_client.session.<digest of the endpoint and headers>`), for **Keep session** minutes after the last request that used it. A server may return no `Mcp-Session-Id`; then there is no id to save, and each request starts a new session. Nothing tells the node that a caller has left. When the keep time runs out, the node forgets the saved id: it sends the server nothing and does not end the session there (a kept session is never deleted at a request's end either), so what the session holds on the server is cleaned up by the server's own policy. The server may also end a session sooner, also in the middle of a request; the next call on it then gets HTTP 404 and runs again on a new session, saved in its place when the keep time is above 0. Two first requests of one caller that each start a session keep one: the id saved first wins, and the other request rejoins that session and ends its own on the server, so none is left there that no request will end.
- **STDIO**: the server is a child process of the engine that serves the request. It cannot be reached from another request or engine, so each request that calls a tool spawns its own server and terminates it when the request ends, also when the request failed or was cancelled. Whatever the server held in memory is gone with it. Spawning costs a process start and an `initialize` per request (for a `npx`-launched server, typically one to several seconds); a request that only lists the tools while the catalog is fresh spawns nothing.
- **Legacy HTTP+SSE**: the session lives on its open stream, so, like STDIO, it lasts one request.

The tool catalog is not a caller's: it is read once when the pipeline starts, on a session ended at once, and refreshed through the asking request's session.

### Butterbase preset

`services.butterbase.json` in this directory defines **Butterbase MCP Client**, a branded preset that reuses this node's implementation (not a separate node). It pins the transport to `streamable-http` with endpoint `https://api.butterbase.ai/mcp`, namespaces tools as `butterbase.<tool>` (e.g. `butterbase.init_app`), and sends the Butterbase API key (`bb_sk_...`, created in the Butterbase dashboard) its Butterbase connection holds. Prerequisite: enable Developer Mode on your Butterbase app so the agent can create and modify resources.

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
| `endpoint` | `string` | **Endpoint**<br/>Butterbase MCP Streamable HTTP endpoint. Defaults to the production server. It must be on the Butterbase connection's server. | `"https://api.butterbase.ai/mcp"` |
| `serverName` | `string` | **Server name**<br/>Namespace prefix for the discovered tools: &lt;serverName&gt;.&lt;toolName&gt; (example: butterbase.init_app). | `"butterbase"` |
| `sessionKeepMinutes` | `integer` | **Keep session (minutes)**<br/>How long a caller's Butterbase MCP session stays theirs after their last request: their next request rejoins it by its Mcp-Session-Id. The server may end it sooner, and then the next request starts a new one. 0 ends the session with each request. | `30` |

### MCP Client (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `serverName` | `string` | **Server name**<br/>Namespace prefix for tools: &lt;serverName&gt;.&lt;toolName&gt; (example: local.echo) | `"mcp"` |
| `transport` | `string (selector)` | **Transport**<br/>How to connect to the MCP server<br/>One of: `stdio`, `streamable-http`, `sse` | `"streamable-http"` |
| `stdio.commandLine` | `string` | **Command line**<br/>Command line to launch MCP server (stdio transport). Example: python -m rocketride_mcp. An argument that is a URL with a user name or password is refused: a secret goes in the MCP server connection's secret environment variables (Sign in with). | `"python -m rocketride_mcp"` |
| `stdio.env` | `object` | **Environment variables**<br/>Environment variables for the server process that are not secret, such as a log level or a region. A key or token goes in the MCP server connection's secret environment variables (Sign in with): a variable named as one (its last word key, token, secret, password and the like) or holding a URL with a user name or password is refused here. | `{}` |
| `streamable-http.endpoint` | `string` | **Endpoint**<br/>MCP Streamable HTTP endpoint URL. Example: http(s)://host:port/mcp. A user name or password in it is refused: a server that needs a secret takes an MCP server connection (Sign in with). |  |
| `streamable-http.headers` | `object` | **Headers**<br/>Extra HTTP headers for the HTTP transports, for values that are not secret. A key or token goes in the MCP server connection (Sign in with): Authorization, Proxy-Authorization, Cookie, X-API-Key, Api-Key and X-Auth-Token are refused here. | `{}` |
| `streamable-http.sessionKeepMinutes` | `integer` | **Keep session (minutes)**<br/>How long a caller's MCP session, with whatever the server keeps in it, stays theirs after their last request: their next request rejoins it by its Mcp-Session-Id. The server may end it sooner, and then the next request starts a new one. 0 ends the session with each request. | `30` |
| `sse.sse_endpoint` | `string` | **SSE endpoint (legacy)**<br/>Legacy MCP SSE URL (old transport). Example: `http://127.0.0.1:8000/sse`. A user name or password in it is refused: a server that needs a secret takes an MCP server connection (Sign in with). |  |
| `sse.headers` | `object` | **Headers**<br/>Extra HTTP headers for the HTTP transports, for values that are not secret. A key or token goes in the MCP server connection (Sign in with): Authorization, Proxy-Authorization, Cookie, X-API-Key, Api-Key and X-Auth-Token are refused here. | `{}` |
| `authMode` | `string (selector)` | **Sign in with**<br/>None, for a server that asks for no secret (the default), or an MCP server connection (Settings > Agent Connections). Over HTTP the node sends the connection's token and secret headers only to the connection's server, under its path, and the endpoint must be there. Over STDIO the connection's secret environment variables are given to the server process.<br/>One of: `none`, `connection` | `"none"` |
| `allowedTools` | `array` | **Allowed tools**<br/>Expose only these tools from the server to the agent. Leave empty to expose every tool. |  |
| `allowedTools[].toolName` | `string` | **Tool name**<br/>Name of the tool as the server lists it, without the server name prefix | `""` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_mcp_client)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
