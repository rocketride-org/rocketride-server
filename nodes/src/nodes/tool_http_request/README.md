# tool_http_request

A RocketRide tool node that lets an AI agent make guarded HTTP requests to public API endpoints.

## About HTTP

HTTP is the request-and-response protocol used by web APIs. An HTTP request names a URL,
method, headers, credentials, and optional body, while a response carries status, headers,
and content.

## What it does

This node provides one controlled HTTP client for an agent and has no pipeline lanes. Pick
it when the agent must call a public API endpoint directly; use a product-specific tool when
that service already has a dedicated node and richer operations. Method switches, URL
patterns, the network boundary, and rate limits are enforced before every request.
Credentials come per call, from the node configuration, or from an HTTP API connection the
node holds, so a configured secret never reaches the caller.

## As a tool

The node registers one function, `http_request`. Pipeline agents call it as `<node id>.http_request`, where the node id is this node's id in the pipeline (for example `tool_http_request_1.http_request` for a node with id `tool_http_request_1`).

| Function | Description |
| --- | --- |
| `http_request` | Makes one guarded HTTP request and returns its completed response. |

`url` and `method` are required. The method must be one of GET, POST, PUT, PATCH,
DELETE, HEAD, or OPTIONS and must be enabled in configuration. Optional inputs include
headers, query parameters, path parameters, timeout, advanced authentication and body
objects, plus `body_json`, `bearer_token`, and `basic_auth` shortcuts. A completed
response—including a non-2xx HTTP response—returns `status_code`, `status_text`,
`headers`, `body`, `truncated`, `json`, `elapsed_ms`, and `content_type`.

When Authentication is configured on the node, that credential is added to every request
and per-call credentials (`bearer_token`, `basic_auth`, an `auth` object other than
`none`, or an `Authorization` header) are rejected, so an agent cannot replace it.
Configured default headers are sent too; a per-call header of the same name wins.

Invalid input, disabled methods, whitelist rejection, rate-limit rejection, and transport
errors raise tool errors. A parsed JSON field is null when the response type is not JSON-like
or cannot be parsed; the raw text remains in `body`.

## Configuration

Use the default method set for a broad but controlled API agent, then limit endpoints and
throughput for the services it is allowed to reach. The server name is shown on the node's
tile; it does not change the function's name, which comes from the node id.

### Allowed methods

GET, POST, PUT, PATCH, and DELETE are enabled by default; HEAD and OPTIONS are disabled.
Enable only methods that the intended API flow needs, especially before giving an agent
access to a URL where mutation is possible.

The method switches are the node's configuration, not per-call parameters, so a call
cannot enable a method the node turned off; a call that passes one is refused. A switch
the stored configuration leaves unset takes its default: GET, POST, PUT, PATCH and DELETE
are on, HEAD and OPTIONS are off. Turn off each method the node should not use.

### URL Whitelist

An empty whitelist allows every public URL; non-public network destinations remain blocked
either way. Non-empty patterns are matched against the request URL, so anchor them when the
endpoint scope must be exact, for example `^https://api\.example\.com/`. Path-parameter
replacements are percent-encoded to remain a single URL path segment.

The whitelist is the node's configuration, not a per-call parameter, so a call cannot
change the hosts the node may reach; a call that passes it is refused. A missing
whitelist is the empty one.

While Authentication is set the whitelist must be non-empty, and every pattern must pin
one exact `https://` host with escaped dots. Whole-authority forms such as
`^https://[^/]+/`, plain `http://`, and alternations are refused at startup, because a
configured credential would otherwise travel to any host the agent names. The same
whitelist rule applies when any default header is configured.

### Authentication

`Authentication` selects the credential sent with every request: `none` (default; the
caller supplies auth per call), `bearer` (`Bearer token`, sent as `Authorization: Bearer
...`), `basic` (`Basic auth username` and `Basic auth password`), or `api_key` (`API key
header name` and `API key value`, for example `X-API-Key`), or `connection` (an HTTP API
connection, see [Agent Connections](#agent-connections)). Write the secret in its field,
which is a secure setting; to keep it out of the node's settings, use an HTTP API
connection instead. Either way the value never reaches the agent.
`Authentication` and every credential field under it, `API key header name` included,
are the node's configuration, not per-call parameters: a call cannot turn a credential
on, switch its type, or move an API key into another header, and a call that passes one
is refused. A missing type is `none`.

Three rules apply as soon as the type is not `none`. The selected fields must be complete:
an empty token, or `<REDACTED>` in place of a value, fails the node at
startup, naming the setting, instead of sending an anonymous request. The URL whitelist must be
non-empty, and every pattern must pin one exact `https://` host. Per-call credentials
(`bearer_token`, `basic_auth`, `auth` other than `none`, and `Authorization` /
`Proxy-Authorization` / `Cookie` / `Host` headers) are rejected. Fields that
belong to another type are ignored with a warning. The credential is only ever sent as a
header, never as a query parameter, and never to a redirect target.

### Default headers

Rows of header name and value sent with every request, for example `Accept:
application/vnd.github+json` or `X-GitHub-Api-Version: 2022-11-28`. A per-call header
with the same name (matched case-insensitively) replaces the default. `Authorization`,
`Proxy-Authorization`, `Cookie`, `Host`, `Content-Type`, `Content-Length`, and
`Transfer-Encoding` are refused here, and so is the API key header name while
Authentication is `api_key`; credentials belong in the Authentication fields, and body
headers are derived from the request body. Configuring any default header
requires the same pinned https whitelist as Authentication. Blank rows are ignored. A
value without a name, a duplicate name, or `<REDACTED>` in place of a value fails startup, naming
the Default headers setting.

Default headers are the one guardrail a call keeps: a pipeline can expose them so each
call sets its own, and an agent cannot set them. They can widen nothing a call could not
already do with its own `headers` input: a call's values are literal (a
`${...}` in one is sent as its text), no credential
header can be named, and the hosts they reach are the node's whitelist.

### Network boundary

Private, loopback, link-local, and multicast destination addresses are blocked. Redirects
are returned to the agent as 3xx responses and are not followed automatically. There is no
private-network override: localhost and internal endpoints are intentionally unsupported.

### Rate limits

The defaults are 10 requests per second, 100 per minute, and five concurrent requests.
The windows and the concurrency limit reject immediately rather than queue, so an agent
must retry later after a limit error. Set all three values explicitly to zero to disable
limiting; otherwise each configured value is clamped to at least one.

The limits are the node's configuration, not per-call parameters, so a call cannot
raise them or turn limiting off; a call that passes one is refused. A limit the stored
configuration leaves empty keeps its default, and a value that is not a whole number of
zero or more fails the node's start.

The counts are kept in the node's state, which belongs to the caller: each person
calling a deployment has limits of their own, on whichever engine replica serves them,
and a run with no caller counts in the scope of the rung it was started from. A limiter
is named by what it limits, the **URL whitelist**: every `tool_http_request` node of one
caller with the same whitelist, in one pipeline or several, counts against one set of
counters, each refusing by its own configured limits, so two nodes calling one API share
its budget; a node with a different whitelist counts apart. An empty whitelist is its own
limiter. A limiter holds up to seven of the caller's 64 state keys at a time (the pool
every node shares); when the pool is full the request fails with the pool's refusal
rather than a rate-limit error.

## Authentication

The node needs whatever the target API accepts: a bearer token (for GitHub, a fine-grained
personal access token carrying only the permissions the agent's calls need), a Basic
username and password, or an API key header. Keep the secret in an HTTP API connection
(Authentication: HTTP API connection, below), or write it in the matching Authentication
field, a secure setting of the node.

Per-call credentials remain available while Authentication is `none`. The simple shortcuts
set bearer or Basic authentication when the equivalent advanced object is absent, and the
advanced `auth` object supports `none`, `basic`, `bearer`, and an API key placed in a
header or query parameter.

### Agent Connections

With Authentication set to **HTTP API connection**, the node holds no credential of its own: the credential is the
one an **Agent Connections** connection of the HTTP API type holds (Settings → Agent Connections → Add connection →
HTTP API, then choose it for the node, for yourself, your team or the workspace). The connection names:

- **API URL**: the API's URL, `http://` or `https://`, its server and optionally the path every request stays under,
  such as `https://api.example.com/v2`;
- **Credential type**: a bearer token, a user name and password (Basic), or an API key in a header of the API's
  choosing (any header but `Host`, a connection-level header such as `Connection` or `Transfer-Encoding`, or
  `Content-Length` / `Content-Type`);
- the token or key, or the user name and password.

The node fetches the connection when the pipeline starts and keeps it, for that caller only, until the pipeline
ends. Before every call it holds the call's final URL, every path and query parameter applied, to the connection:
the API URL's own scheme (a credential saved for an `https` API is never sent over `http`, and one saved for an
`http` API goes over `http` only), the same host (compared as a DNS name, so a look-alike in another script or a
subdomain is another host), the same port (443 for `https` and 80 for `http` when the URL writes none), and under the
API URL's path segment by segment (`/v2` admits `/v2/users`, never `/v20` or `/v1`). A URL that fails any of these is
refused before anything is resolved or sent, and the credential is never attached to it. A user name and password
written before the host in the API URL are not used: they are no part of the comparison, and are never sent.
The connection keeps its URL as written, and whoever may see the connection sees it, a login in it included: put the credential in the connection's own fields. A call's own URL may not carry one, in any mode. The node's network boundary still applies: a connection whose host resolves to a private or
link-local address is refused, as every call of this tool is. A redirect is never followed.

A connection may also give its API's own CA certificate (a private CA or a self-signed certificate): the node then
verifies every call against that CA and the operator's outbound CA only, not the public roots, and a server presenting a
public certificate is refused saying so. Without one, calls verify as before.

On a connection the URL whitelist is optional and only narrows the calls further; default headers need no pinned
whitelist, since the connection's origin pins them too. Per-call credentials are refused, as for every configured
credential. A pipeline whose node has no connection chosen fails to start with a sentence naming what to do. Every
other Authentication type, and every pipeline saved before connections existed, runs exactly as before and asks for
no connection.

## Notes

### Request bodies and timeout

`body_json` serializes objects and arrays as JSON; a string is used verbatim. The advanced
body supports raw content, multipart form data, and URL-encoded form data. Timeout defaults
to 30 seconds, caps positive values at 300 seconds, and treats zero or negative values as
the default.

## Upstream docs

- [HTTP documentation at MDN](https://developer.mozilla.org/docs/Web/HTTP)

<!-- Legacy pre-schema prose retained below only while the generated documentation is preserved. -->

### What it does

Exposes a single agent-callable tool, `http_request`, which an agent calls as
`<node id>.http_request`. The agent provides the full
request (method, URL, headers, query/path parameters, auth, and body) and receives a
structured response containing status, headers, body text, parsed JSON, and timing.

Uses the **requests** library to execute calls. The node has no lanes; it is attached to
an agent purely as a tool.

Four security guardrails are enforced before every request:

- **Allowed methods**: per-method toggles. `GET`, `POST`, `PUT`, `PATCH`, `DELETE` are
  enabled by default; `HEAD` and `OPTIONS` are disabled by default.
- **URL whitelist**: regex patterns the request URL must match. **Empty by default,
  which allows all public URLs** (config validation emits a warning when the whitelist is
  empty).
- **Network boundary**: private, loopback, link-local, and multicast destination addresses
  are blocked. Redirects are returned to the agent as 3xx responses and are not followed
  automatically. There is no private-network override: localhost and internal endpoints are
  intentionally unsupported.
- **Rate limiting**: per-second and per-minute windows plus a concurrency cap, counted in
  the node's state so every engine replica serving the pipeline shares them. On by
  default (10/s, 100/min, 5 concurrent).

A credential configured on the node (bearer, Basic, or API key header, written in its
settings) is applied to every request. It makes the whitelist
mandatory and turns per-call credentials into an error.

---

### Configuration


| Field | Type | Description |
|---|---|---|
| `serverName` | string | Default "http". Shown on the node's tile; it does not change the tool's name, which an agent calls as `<node id>.http_request`. |
| `allowGET` | boolean | Default true.  |
| `allowPOST` | boolean | Default true.  |
| `allowPUT` | boolean | Default true.  |
| `allowPATCH` | boolean | Default true.  |
| `allowDELETE` | boolean | Default true.  |
| `allowHEAD` | boolean | Default false.  |
| `allowOPTIONS` | boolean | Default false.  |
| `whitelistPattern` | string | Default empty.  |
| `urlWhitelist` | array | Regex patterns for allowed public URLs. A request URL must match at least one pattern. If empty, all public URLs are allowed; non-public network destinations remain blocked. Mandatory and every pattern must pin one exact https host while `authType` is not `none` or any default header is set. |
| `authType` | string | Default "none". Credential sent with every request: `none`, `bearer`, `basic`, or `api_key`. |
| `authToken` | string | Bearer token for `authType: bearer`. Secure; written here, or held in an HTTP API connection instead. |
| `authUsername` | string | Username for `authType: basic`. |
| `authPassword` | string | Password for `authType: basic`. Secure. |
| `authHeaderName` | string | Header carrying the key for `authType: api_key`, e.g. `X-API-Key`. |
| `authHeaderValue` | string | Key sent in that header. Secure. |
| `headerName` | string | Default empty. Name column of a `defaultHeaders` row. |
| `headerValue` | string | Default empty. Value column of a `defaultHeaders` row. |
| `defaultHeaders` | array | Headers sent with every request; a per-call header of the same name replaces one. `Authorization`, `Proxy-Authorization`, `Cookie`, `Host`, `Content-Type`, `Content-Length`, and `Transfer-Encoding` are refused. Requires a pinned https whitelist when any row is set. |
| `rateLimitPerSecond` | number | Default 10. Maximum number of HTTP requests allowed per second. Counted per clock second across every engine replica. |
| `rateLimitPerMinute` | number | Default 100. Maximum number of HTTP requests allowed per minute. Provides a broader throttle beyond the per-second limit. |
| `maxConcurrentRequests` | number | Default 5. Maximum number of HTTP requests that can be in-flight simultaneously. |


The node ships one profile, **Default**, which sets `serverName` to `http`.

An invalid non-empty whitelist regex now fails configuration validation rather than being
skipped, so a typo can no longer silently widen the restriction. Blank or whitespace-only
placeholder rows are ignored; a whitelist made only of them allows all public destinations.

---

### Available tools


| Tool | Description |
|---|---|---|
| `http_request` | Make an HTTP request. Required: "url" and "method". For JSON bodies, pass "body_json" as a JSON object (e.g. {"name": "foo"}), it is serialized automatically. For bearer auth, pass "bearer_token" as a string. For basic auth, pass "basic_auth": {"username": "...", "password": "..."}. Optional: "headers", "query_params", "path_params", "timeout" (seconds, default 30, max 300). |


### Required parameters

| Parameter | Description                                                   |
|-----------|---------------------------------------------------------------|
| `url`     | Full URL, e.g. `https://api.example.com/users/1`              |
| `method`  | `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, or `OPTIONS` |

### Convenience shortcuts

These cover the common cases without the verbose `auth` / `body` objects. Each shortcut
is only applied when the corresponding advanced field is not also set. When the node is
configured with authentication, `bearer_token`, `basic_auth`, an `auth` object other than
`none`, and an `Authorization` header are rejected.

| Parameter      | Description                                                                 |
|----------------|-----------------------------------------------------------------------------|
| `body_json`    | JSON object or array, passed directly, serialized automatically and sent as raw `application/json` |
| `bearer_token` | Token string, sent as an `Authorization: Bearer ...` header                |
| `basic_auth`   | `{username, password}` for HTTP basic auth                                  |

### Optional parameters

| Parameter      | Description                                                              |
|----------------|---------------------------------------------------------------------------|
| `query_params` | Key-value pairs appended to the URL as the query string                  |
| `headers`      | Custom request headers                                                   |
| `path_params`  | Replacements for `:name` placeholders in the URL (e.g. `{"id": "123"}` replaces `:id`) |
| `timeout`      | Request timeout in seconds. Default `30`, capped at `300`.               |
| `auth`         | Advanced auth config (see Authentication below). Prefer the shortcuts.   |
| `body`         | Advanced body config (see Request bodies below). Prefer `body_json`.     |

### Response

```json
{
  "status_code": 200,
  "status_text": "OK",
  "headers": { ... },
  "body": "...",
  "truncated": false,
  "json": { ... },
  "elapsed_ms": 142,
  "content_type": "application/json"
}
```

`json` is populated automatically when the response `Content-Type` contains `json` (or
`javascript`) and the body parses; otherwise it is `null` and the raw text is in `body`.
`body` holds at most the first 1 MiB of the response; past that the rest is not read,
`truncated` is `true` and `json` is `null`.
`elapsed_ms` is wall-clock request time in milliseconds.

---

### Authentication

The `auth` object supports `type`: `none`, `basic`, `bearer`, or `api_key`.

| Type      | Fields                                            | Effect                                                       |
|-----------|---------------------------------------------------|--------------------------------------------------------------|
| `basic`   | `basic: {username, password}`                     | HTTP basic auth                                              |
| `bearer`  | `bearer: {token}`                                 | `Authorization: Bearer <token>` header                       |
| `api_key` | `api_key: {key, value, add_to}`                   | Adds `key: value` as a header (`add_to: "header"`, the default) or query parameter (`add_to: "query_param"`) |

For the common cases, the `bearer_token` and `basic_auth` shortcuts are simpler and
expand to the same thing.

The same three types (API key as a header only) can be fixed in the node config via
`authType` and the matching `auth*` fields, written in the node's settings (or held in an
HTTP API connection). A configured credential replaces per-call auth entirely. One written in
the node's own settings requires an exact-host https whitelist; on an HTTP API connection the
connection's origin restricts where requests go, so the whitelist is optional there (see
[Agent Connections](#agent-connections)).

---

### Request bodies

The `body` object supports `type`: `none`, `raw`, `form_data`, or `x_www_form_urlencoded`.

| Type                     | Fields                          | Effect                                                                |
|--------------------------|---------------------------------|------------------------------------------------------------------------|
| `raw`                    | `raw: {content, content_type}`  | Sends `content` as-is. `content_type` must be one of `application/json` (default), `application/xml`, `text/html`, `text/javascript`, `text/plain`; it becomes the `Content-Type` header unless one is already set. |
| `form_data`              | `form_data: {key: value, ...}`  | Sent as a `multipart/form-data` envelope                              |
| `x_www_form_urlencoded`  | `urlencoded: {key: value, ...}` | Sent as URL-encoded form fields                                       |

For JSON payloads, prefer the `body_json` shortcut, pass the object directly and it is
serialized and wrapped as raw `application/json` automatically.

---

### Rate limiting

Three independent limits are enforced per node, counted in the node's state (shared
by every call of the pipeline, on whichever engine replica serves it). They are the
node's configuration, which no call can change:

- **Per-second**: at most `rateLimitPerSecond` requests in each clock second.
- **Per-minute**: at most `rateLimitPerMinute` requests in each clock minute.
- **Concurrency**: at most `maxConcurrentRequests` requests in flight.

The windows are fixed, not sliding: a burst straddling a window boundary can reach
twice a limit for an instant. A request refused by one limit, or stopped by a failing
state operation, gives back what it took from the others. Each in-flight slot expires
330 seconds after it was taken, so a slot held by an engine replica that died
mid-request frees itself then; refused attempts do not extend it.

The limiter does **not** queue or block: when a limit is hit the tool call fails
immediately with an error telling the agent to retry after a short delay (or to wait
for an in-flight request, for the concurrency limit). The concurrency check runs first
so a rejected request never consumes rate tokens.

To disable rate limiting entirely, set **all three** values to `0`. Otherwise each
non-zero value is clamped to a minimum of `1`.

---

-->

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `http_request.allowDELETE` | `boolean` | **DELETE** | `true` |
| `http_request.allowGET` | `boolean` | **GET** | `true` |
| `http_request.allowHEAD` | `boolean` | **HEAD** | `false` |
| `http_request.allowOPTIONS` | `boolean` | **OPTIONS** | `false` |
| `http_request.allowPATCH` | `boolean` | **PATCH** | `true` |
| `http_request.allowPOST` | `boolean` | **POST** | `true` |
| `http_request.allowPUT` | `boolean` | **PUT** | `true` |
| `http_request.authHeaderName` | `string` | **API key header name**<br/>Header that carries the key when Authentication is API key header, e.g. X-API-Key. | `""` |
| `http_request.authHeaderValue` | `string` | **API key value**<br/>Value sent in the API key header. Written here, or held in an HTTP API connection (Authentication: HTTP API connection) to keep it out of the node's settings. | `""` |
| `http_request.authPassword` | `string` | **Basic auth password**<br/>Used when Authentication is Basic. Written here, or held in an HTTP API connection (Authentication: HTTP API connection) to keep it out of the node's settings. | `""` |
| `http_request.authToken` | `string` | **Bearer token**<br/>Sent as "Authorization: Bearer <token>" when Authentication is Bearer token. Written here, or held in an HTTP API connection (Authentication: HTTP API connection) to keep it out of the node's settings. | `""` |
| `http_request.authType` | `string` | **Authentication**<br/>Credential applied to every request this node sends, instead of passing tokens per call: written in this node's settings, or held in an HTTP API connection. When set in the node's settings, the URL whitelist must be non-empty and every pattern must pin one exact https host, and per-call auth is rejected. | `"none"` |
| `http_request.authUsername` | `string` | **Basic auth username**<br/>Used when Authentication is Basic. | `""` |
| `http_request.defaultHeaders` | `array` | **Default headers**<br/>Headers sent with every request, e.g. Accept or X-GitHub-Api-Version. A per-call header with the same name (case-insensitive) replaces the default. Authorization, Proxy-Authorization, Cookie, Host, Content-Type, Content-Length, and Transfer-Encoding are not allowed here; credentials belong in the Authentication fields. Non-empty default headers require the same pinned https whitelist as Authentication. Blank rows are ignored. |  |
| `http_request.headerName` | `string` | **Header name** | `""` |
| `http_request.headerValue` | `string` | **Header value** | `""` |
| `http_request.maxConcurrentRequests` | `number` | **Max concurrent requests**<br/>Maximum number of HTTP requests that can be in-flight simultaneously. | `5` |
| `http_request.rateLimitPerMinute` | `number` | **Max requests per minute**<br/>Maximum number of HTTP requests allowed per minute. Provides a broader throttle beyond the per-second limit. | `100` |
| `http_request.rateLimitPerSecond` | `number` | **Max requests per second**<br/>Maximum number of HTTP requests allowed per second. Counted per clock second across every engine replica. | `10` |
| `http_request.serverName` | `string` | **Server name**<br/>Namespace prefix for the tool: <serverName>.http_request | `"http"` |
| `http_request.urlWhitelist` | `array` | **URL Whitelist**<br/>Python regex patterns applied with match() to the final canonical URL after path substitution, regular query parameters, and query-based API-key auth. A request-time source recognizer accepts only exact literal/escaped hosts with supported numeric-port forms, or a deliberate [^/] whole-authority form, followed by an explicit authority boundary. Unsupported or ambiguous authority syntax fails closed even when the regex matches. [] or only blank placeholder rows allows all public destinations; non-public destinations remain blocked. Blank rows mixed with valid patterns are ignored; invalid non-empty regexes, non-string values, and malformed entries fail closed. |  |
| `http_request.whitelistPattern` | `string` | **URL Pattern (regex)**<br/>Applied with Python regex match() to the final canonical URL after path substitution, regular query parameters, and query-based API-key auth. After matching, a fail-closed source grammar requires a literal HTTP(S) scheme; an exact literal/escaped DNS, IPv4, or bracketed-IPv6 host with an optional exact or [0-9]-based port policy, or a whole-authority [^/] policy; and an explicit path, query, or end boundary. Unsupported or ambiguous authority regex syntax is denied at request time. Example: ^https://api\.example\.com(?::[0-9]+)?(?:/\|$). Scheme-only prefixes are denied; use an empty whitelist to allow all public destinations. Blank placeholder rows are ignored. | `""` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_http_request)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
