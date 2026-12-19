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
accepts, including optional modes: `validate_pipeline` is a destructive,
open-world write because of its single-component form, even though the whole
pipeline form is static.

`always_load=True` (`_meta["anthropic/alwaysLoad"]`) is reserved for the core
workflow tools. Name any other tool in `SERVER_INSTRUCTIONS` in `handlers.py`, so
a host using tool search knows to look for it.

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
`_resolve_engine_uri` (which also feeds the widget CSP origin and the
upload/dropper links): explicit `rocketride_uri` / `RR_MCP_ENGINE_URI` wins;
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

A node that takes its secret in its own setting has no `credentials` block and
at least one property flagged `"secret": true` (see
[services.json](../nodes/services-schema.md#property-notations)); the walk
covers enum branches, groups and array items. Its status is always
`set on the node`: the secret is written in the node's config and stored with
the pipeline, and whether a pipeline sets it is not something the catalog can
see, so it is never `configured`. Its `setup` is `{settings, how, docs}`,
naming each secret setting by `title`, `path` and `required` (one inside an
array's rows is not required), never a value. A node with neither a block nor
a secret setting is not listed.

A node converted to Agent Connections carries a `credentials` block naming its
credential type, and its key lives
in a keyring connection that resolves for the person per pipeline (their own
choice for the node, else their own default for the type, else their home
team's, else the workspace's). The catalog lists such a node too, with `connection`
(the type) and `scopes` (as the block declares them). Its readiness comes from
the caller's keyring: one `client.credentials.types()`, then, when a needed type
is served, one unfiltered `client.credentials.list()` grouped by type and one
`client.credentials.context()` for the home team, three round trips at most:

| Status | When |
|---|---|
| `connected` | the caller has at least one usable (active, servable) connection of the type that serves their own runs: own, home team or org |
| `available` | they have none |
| `unconfirmed` | a read failed, or `types()` served no type at all; a failure is never read as none |
| `unavailable here` | `credentials.types()` does not serve the type |

A team the caller administers without it being their home team is listed by
`list()` too, but the ladder (own, home team, workspace) never resolves their
runs to it, so its connections are not counted.

It is never `configured`, since which connection a node runs on resolves per
pipeline. Its `setup` says where to add a connection of the type (Settings >
Agent Connections) and which connection a run uses: the caller's own default of
the type, else their home team's, else the workspace's. A team or workspace
default is used automatically, with no choice. To use another of their own for
one node, the caller chooses it for the node's use there. That choice accepts
only one of the caller's own connections; a team's or the workspace's cannot be
chosen. `setup` lists the caller's usable connections by `id`, `name` and
`level` only. Both surfaces
apply it: `list_integrations`, and `list_components` / `describe_component`
(`list_components` lists such a node only when it is `connected`, and lists
every `set on the node` node). Should a `set on the node` node gain a
`credentials` block, it is listed as a connection node with no other change.

Connection ids, names and levels, and secret setting titles and paths, are all
the catalog and the tools ever handle: no value and no secret transits MCP.

## The widget workspace

MCP Apps widgets (running-pipelines table, dropper, trace viewer) are a vite
workspace embedded at `packages/ai/src/ai/modules/mcp/apps/`, registered as the
`mcp-widgets` builder module (`build`, `clean`, `test`).
`mcp-widgets:build` produces single-file HTML bundles into `apps/dist/` and is
sequenced **before** `ai:build` (see `packages/server/scripts/tasks.js`); the
server advertises the MCP Apps capability only when at least one built bundle
exists on disk.
