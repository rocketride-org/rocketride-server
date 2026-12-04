# search_exa

A RocketRide search node that submits a user question to the Exa web search API and returns the raw results as pipeline output.

## About Exa

Exa provides the search API called by this node. The node posts a query and the configured search options to Exa, then returns the response body as formatted JSON after applying its local URL-safety checks.

## What it does

Takes a question from the `questions` lane, sends it as a single query to the Exa REST endpoint (`https://api.exa.ai/search`) through the egress proxy, and writes the pretty-printed Exa JSON response to the `answers` and `text` lanes.

Uses an **httpx** client against the Exa REST API; no Exa SDK is required. Each HTTP request has a 30-second timeout. The node expects exactly one question per invocation: an empty question or a multi-question payload raises an error immediately.

Result URLs are sanitized before leaving the node, guarding downstream nodes against SSRF via attacker-influenced search content; see **URL safety** under Notes for what is checked and dropped.

---

## Lanes

| Lane in     | Lane out  | Description                                                    |
|-------------|-----------|----------------------------------------------------------------|
| `questions` | `answers` | Search results as answers (pretty-printed Exa JSON)            |
| `questions` | `text`    | Search results as plain text                                   |

## Configuration

The single default profile starts with automatic search, five results, and highlights enabled. Choose an Exa connection for the node, then tune the search options only when the result style or response size needs to change.

### Search Type

Choose `auto` for the default request behavior. Select `keyword` or `neural` when the query should explicitly use that Exa search type. The selected value is passed as the API request's `type`; it does not change how RocketRide interprets the returned payload.

### Results and highlights

`numResults` controls how many results the request asks for and accepts values from 1 through 20. Keep the default 5 for a compact response; increase it when later stages need a broader result set, bearing in mind that the entire raw response is sent to both output lanes.

When highlights are enabled, the node sends a `contents.highlights` request with the configured maximum character count. The default is 600 characters; the allowed range is 100 through 4,000. Turn highlights off when result metadata is sufficient, or reduce their size when downstream context is more valuable than excerpts.

---

## Authentication

The node has no `apikey` field and holds no key. Its service declares an `exa`
credential, so the key is the one held by an **Agent Connections** connection of the
Exa type: add one in Settings → Agent Connections with your Exa API key, then choose it
for the node (for yourself, your team or the workspace). The node reaches Exa through
the egress proxy, which writes the connection's key into the `x-api-key` header of each
request; the node's requests carry no key. A pipeline started with no connection chosen
for the node is refused with `TASK_AUTH_REQUIRED` naming the node ("no connection
chosen"). A pipe saved before connections existed still opens: the `apikey` it stored
is dropped when it is converted.

---

## Notes

### Request failures

Exa HTTP errors are mapped to descriptive failures:

- **Refused by the egress proxy**: `Exa request refused by the egress proxy: <reason>`, the proxy's own sentence (a request the connection does not allow, a private address), never the key or the proxy's address; a 401 the proxy answers says so here, not "Exa authentication failed"
- **401**: `Exa authentication failed` -- Exa refused the connection's API key
- **429**: `Exa rate limit exceeded`
- Any other status that is not a 2xx, a redirect (3xx) included: `Exa request failed (<status>)` with the upstream message body. Redirects are not followed.
- Network timeout: `search_exa: Exa request timed out`
- Connection failure (refused, reset or dropped mid-response): `search_exa: Unable to reach Exa`
- The engine's DNS resolver unavailable while checking result URLs (no DNS server, or no answer for now): `search_exa: Unexpected Exa error: cannot check the result URLs: the engine's DNS resolver is unavailable`. The search fails rather than dropping results it could not check.

### URL safety

Before serializing results, the node validates every `url`, `image`, and `favicon` field. Each must use `http` or `https` and resolve to a public IP address. A result whose primary `url` resolves to a private, loopback, link-local, reserved, multicast, or unspecified address is dropped entirely; invalid `image` and `favicon` fields are removed while their result is retained. This sanitization is skipped when `RR_MOCK` is set. That bypass is intended only for controlled tests and must never be enabled in production.

## Upstream docs

- [Exa documentation](https://docs.exa.ai/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `type` | `string` | **Search Type** | `"auto"` |
| `numResults` | `integer` | **Results** | `5` |
| `includeHighlights` | `boolean` | **Include Highlights** | `true` |
| `highlightChars` | `integer` | **Highlight Chars** | `600` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/search_exa)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
