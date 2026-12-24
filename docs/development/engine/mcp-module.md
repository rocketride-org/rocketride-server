---
description: "Contributor notes for the engine's built-in HTTP MCP server. The public endpoint, auth and tool docs live on the MCP HTTP pages."
---

# MCP Module (`ai.modules.mcp`)

Contributor notes for the engine's built-in HTTP MCP server. The public doc —
endpoint, auth, setup, the tool surface — lives in `docs/public/mcp/http/`
(site page `/connect/mcp/http`); this page covers only what a contributor
needs that lives nowhere else. Deep design history: `git log` on
`packages/ai/src/ai/modules/mcp/`.

## Where it lives and how it loads

`packages/ai/src/ai/modules/mcp/` is a first-class engine module, loaded at
boot via `server.use('mcp')` in `packages/ai/src/ai/eaas.py` and mounted at
`/mcp` on the engine web server — no separate process. The test suite is
`packages/ai/tests/ai/modules/mcp/`; run it with `./builder ai:test` or
`python -m pytest packages/ai/tests/ai/modules/mcp/`.

## Tool contract

Every `registry.register(...)` in `tools/` passes `hints=ToolHints(...)` with a
reason, and `packages/ai/tests/ai/modules/mcp/test_tool_contract.py` pins the
values. A new tool fails that test until it has hints and a row in
`EXPECTED_HINTS`; add the same row to the Annotations table in
`docs/public/mcp/http/tools.md`. A hint must cover every input form the tool
accepts, including optional modes: `execute_read` is open-world because the
read pipes it runs can reach outside services, even though the functions it
runs only read.

All five tools set `always_load=True` (`_meta["anthropic/alwaysLoad"]`), so a
host using tool search loads them at the start. Functions and pipes are found
with `search`, not listed as tools.

The OpenAI domain-verification route lives in `ai.web.openai_apps_challenge` and
is registered from `initModule` beside the OAuth discovery document.

## The engine-client seam

Tool and resource handlers never touch the WS/DAP SDK directly — they depend on
the `EngineClient` protocol in `engine.py`, so the transport is swappable (a
future in-process implementation replaces one file, not the tool code). A
request that carries its own credential (API key or verified OAuth JWT) gets a
fresh per-request client under that identity, closed when the request ends;
credential-less requests share one lazy singleton built from
`RR_MCP_ENGINE_AUTH`, else the engine's own key `RR_APIKEY` (the engine module reads
the server's `RR_*` settings, never the clients' `ROCKETRIDE_*` ones).

Every client connects to one engine URI, resolved once in `initModule` by
`_resolve_engine_uri` (which also feeds the widget CSP origin; upload links
name this server's own origin, `_resolve_mcp_origin`): explicit `rocketride_uri` / `RR_MCP_ENGINE_URI` wins;
otherwise a loopback bind uses this engine's own `ws://127.0.0.1:<port>`, and
any other bind uses the `MCP_RESOURCE_IDENTIFIER` origin as `wss://`/`ws://`.

Widget metadata comes from one function, `apps.ui_meta(spec, engine_origin,
mcp_origin, ui_domain)`, used for both the `resources/list` entry and the
`resources/read` content item: a CSP for every widget (the dropper's
`connectDomains` holds the engine origin and this server's own, where it
uploads, each reduced to a bare origin by `apps.origin_of`) and, when
`MCP_UI_DOMAIN` is set, ChatGPT's `openai/widgetDomain`. The server never sends
`ui.domain`: its format is host-specific, and choosing it per host would need
the client's identity, which this stateless server sees only on `initialize`.
`_resolve_ui_domain` reads `MCP_UI_DOMAIN` once in `initModule`; a value that
is not an `https` origin (or `http` on loopback) is dropped with a warning that
names the variable, not the value. On the widget side,
`apps/src/shared/host-theme.ts` (`applyHostTheme(app)`, called before
`app.connect()`) makes each widget follow the host theme and sets the
RocketRide light or dark token set from `packages/shell/public/themes`.

That URI must be encrypted **when it addresses a remote engine**: the caller's
own credential rides the first DAP `auth` frame, so a `ws://`/`http://` URI
pointing at a non-loopback host fails boot with a message naming the value and
the variable it came from. The rule keys on the TARGET host, never on the bind,
and every resolved value goes through it — explicit or derived, on any bind. A
loopback-bound engine pointed at `ws://engine.remote:5565` still puts the
credential on the network, so the bind excuses nothing. `ws://127.0.0.1:5565`
or `http://localhost:5565` is kept whatever the bind, because that credential
never reaches a wire anyone can tap (and the shipped `dist/server/.env` carries
exactly such a value into the engine image).

## The credentials catalog

The catalog behind the integration-readiness tools is derived, at call time,
from the service definitions the engine already returns — there is no second
file to keep in sync and no generator to run.

A pipeline reads no account variable (nothing fills a `${...}` placeholder),
so the catalog reads none and proposes none: no reply carries a `wiring`.
`credentials.catalog_from_definitions` lists a node in one of two ways.

A node that takes a connection carries a `credentials` block naming its
connection type. Its key is a field of a keyring connection, and the pipeline
names that connection in the node's config, `"connection": "<name>"`. A run
looks the name up for the node's type as the caller's own connection, then
their home team's, then the workspace's, and uses the first it finds. The
catalog lists such a node with `connectionType` (the type), `connectionName`
(the type's standard name: its label made a name, `keyring.standard_name`,
such as `OpenAI`) and `scopes` (the settings the block says a connection may
narrow). Its readiness comes from the caller's keyring: one
`client.credentials.types()`, then, when a needed type is served, one
unfiltered `client.credentials.list()`, whose `used` says which rows the
caller's own lookup of their name finds. Two round trips at most:

| Status | When |
|---|---|
| `connected` | the standard name finds an active connection of the type for the caller |
| `not active` | it finds one that is disabled or needs signing in again: a run naming it is refused there, never sent further |
| `available` | it finds none |
| `unconfirmed` | a read failed, or `types()` served no type at all; a failure is never read as none |
| `unavailable here` | `credentials.types()` does not serve the type |

A connection of the type under another name, or a row the caller's lookup does
not find (one they have overridden, or a team's they only administer), makes no
node ready: a pipeline may still name it, and the catalog cannot see a
pipeline. The status is never `configured`. The `setup` block says to write
`"connection": "<name>"` in the node's config, how the name is looked up, and
the standard name, and lists the connection the name finds by `id`, `name`,
`level` and `status` only. Both functions apply it: `list_components` and
`describe_component` (`list_components` lists such a node only when it is
`connected`).

A node that declares a setting flagged `"secret": true` and no `credentials`
block (see [services.json](../nodes/services-schema.md#property-notations); no
node RocketRide ships declares one) is listed with status `set on the node`,
and its `setup` names each such setting by `title`, `path` and `required`,
never a value. A node with neither a block nor a secret setting is not listed.

A tool error from the engine carries `code` when the DAP result has one. For
`TASK_AUTH_REQUIRED` it also carries `missing`, each entry copied with only
`node`, `type`, `label`, `name`, `reason`, `level`, `credentialId`, `scopes` and
`text`, cleaned of credentials as every error text is, and a hint: write
`"connection": "<name>"`, or, when consent is what is missing, leave the answer
to the user or their admin. `validate` returns the engine's `credentials` entries, one per node that takes a
connection.

Connection ids, names, levels and statuses, and secret setting titles and
paths, are all the catalog and the tools ever handle: no value and no secret
transits MCP.

## The widget workspace

The MCP Apps widget (the dropper, on `upload_file`) is a vite
workspace embedded at `packages/ai/src/ai/modules/mcp/apps/`, registered as the
`mcp-widgets` builder module (`build`, `clean`, `test`).
`mcp-widgets:build` produces single-file HTML bundles into `apps/dist/` and is
sequenced **before** `ai:build` (see `packages/server/scripts/tasks.js`); the
server advertises the MCP Apps capability only when at least one built bundle
exists on disk.
