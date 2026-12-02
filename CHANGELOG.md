# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased] — since 2026-11-04

### ⚠ Breaking Changes
- **all modules (major release)**: rocketride-server is 4.0.0; the Python, TypeScript and MCP clients, the shell, `apps/shared`, the VS Code extension, rocket-ui and the platform apps are 2.0.0; the n8n node package is 1.0.0. Package versions are release labels; compatibility is decided by one number, the wire protocol. The server advertises `protocol: 2` in `rrext_public_probe`, every 2.0 SDK sends `protocol: 2` in its login, and a login naming a protocol the server does not speak is refused with `TASK_VERSION_MISMATCH` before its credential is read. A 1.x SDK sends no `protocol` and keeps working: its connection translates the one field it still spells the old way (`pipe_id`), and nothing below the connection changes. On 1.x, token-minting CLI task commands, `pk_`/`tk_` credentials (B1, B16), share links (B2), the chat widget (B15) and database transactions stay broken (the database nodes refuse the `session_id` a 1.x transaction sends; a 2.0 SDK's `client.database.transaction()` replaces it), and a 1.x caller gets the new semantics without seeing them (B32, B34; identical specs share one engine). Protocol 1 has a sunset: it is switched off once 4.0 has gone 30 days with no protocol-1 login, so move 1.x integrations to a 2.0 SDK
- **server, clients (B1)**: task tokens are gone. `use()` no longer returns a `tk_` token and a run no longer mints a `pk_` public key. The token slot of the `use()` result now holds the run's control id (`=control/<32 hex>`: opaque, valid while the control lives, never persist it), and the run's address `developerId.pipelineId[.source]` rides beside it as `address`. Every request authenticates with the account's `rr_` API key. `use(token=X)` keeps working with a new meaning: X replaces the pipeline-id segment of the address (the same as `pipeline={..., project_id: X}`), so tests and scripts still get a private run per unique X; X must match `[A-Za-z0-9_-]+`. SDK call shapes do not change. Anything that stored or pasted a `tk_`/`pk_` string re-issues it as an address plus an `rr_` key
- **server, shell (B2)**: share links that carry a pipeline's public key stop working: `/webhook/…?auth=pk_…`, `/dropper?auth=pk_…` and chat-widget embeds. `pk_` and `tk_` keys no longer exist and the data door reads no credential from the URL. A sender that can set a request header (n8n, a script, a partner system) calls `POST /webhook/{developerId.pipelineId.source}` with an `rr_` key in the `Authorization` header: mint one scoped to that endpoint from the source node's Endpoint Info (`task.data` on that one address) and re-point its configuration to it. A key scoped to exactly one endpoint may call the bare `/webhook`. A native provider webhook that cannot add a header (GitHub and Stripe sign the request with their own secret instead) needs an HTTPS relay in front: the relay verifies the provider's signature, then adds the endpoint-scoped key and forwards the request; the server does not check provider signatures. Droppers and chat are fronted by the Playground, a shell app with sign-in (`?appid=rocketride.playground&pipe=<address>`): send their users the new link. Replace widget embeds. Nothing converts an old link: each one has to be re-issued by its owner
- **server (B3)**: a machine webhook sender that cannot set a request header is not supported: the credential rides only in the `Authorization` header (B2). Put something that can add the header in front of it (n8n, Zapier, or your own HTTPS relay)
- **server (B4)**: a run has one identity, its address; the `hash[:8].source` display id and the separate token identity are gone. History and run-log rows written before the upgrade keep the display form they were stored with and new rows carry addresses, so history views show both forms across the cutover. No data is lost
- **server (B5)**: component ids must match `[A-Za-z0-9_-]+` (no dots), checked when a pipeline runs and when it is published. A `.pipe` with a dotted component id fails with an error naming the component and the rule; rename the id in the file (nothing renames it for you)
- **engine, nodes (B6)**: node definitions are read only in the `propertyDefinitions`/`properties` format. The old `preconfig`/`fields`/`shape` parser and the RJSF form renderer are deleted, with no compatibility mode, and every node in this repository is converted. Authors of external custom nodes convert their `services.json` with `rocketride node convert` (see Added) before upgrading
- **server, clients (B7)**: a pipeline's store listing is the root `store` block of its `.pipe`, and every pipeline carries one; the published pack is the pipe plus the files the block names and the files its README references. `.rrpipe` and `*.pipe.json` are not recognized, and there is no folder rule. A pipe written without the block gets the default one (free, no icon) when it is saved in the editor, packed or deployed, so every new version is listed where it is published. Authors rename `*.pipe.json` files to `.pipe`; artifacts already published are unaffected
- **server (B8)**: a pipeline published toward `@public` is created `private` and walks the same review ladder as an app; it resolves publicly only once approved. Publishers submit it for review first
- **server (B9)**: published apps and pipes share one table, `published_artifacts`, with a `kind` column, the apps' audience rule (never a user and a team together; neither means public) and a foreign key to `deployment_projects`. The migration moves the rows of `published_apps` and `published_pipes` on PostgreSQL, MySQL and SQLite. Anything that read either old table reads the merged one
- **server (B10)**: a user can no longer monitor or drive another user's run by pasting their token: no user can address another user's control. Teammates run the pipe themselves or call a team publication of it; pairing on the owner's own canvas is unchanged
- **server (B11)**: reserved keys such as `_caller` are stripped from client `arguments` on every data subcommand, and per-call `params` reach the pipeline only for the parameters it declares (deny by default). A client that passed extra keys through `arguments` or object metadata loses them; declare a pipeline parameter for anything a caller supplies
- **server (B12)**: parameter values are literal: a `${ROCKETRIDE_*}` reference inside a param value is never expanded. Keep environment references in node configuration, where they resolve from the caller's environment (B33)
- **server, clients (B13)**: the `publicToken` field is gone from task-list and status payloads. Consumers that read it drop the field
- **mcp (B14)**: `run_dropper_pipe` returns `{address, upload_url, dropper_url}`. `upload_url` is the MCP module's own one-time upload route (the widget sends no credential; the server forwards the upload as the caller) and `dropper_url` opens the Playground shell app on the run (`?appid=rocketride.playground&pipe=<address>`). MCP hosts that read the old `publicToken` URL read the new fields
- **apps (B15)**: the static dropper and chat pages (`modules/dropper`, `modules/chat`) and `packages/chat-widget` are deleted. The chat-ui and dropper-ui apps are retired too: one shell app, the Playground (`rocketride.playground`), fronts chat and dropper sources, opened from the node's **Open in Playground** button in the Builder or with `?appid=rocketride.playground&pipe=<address>`. There is no embedded mode: link to the Playground instead of embedding the widget
- **n8n (B16)**: the n8n node package (1.0.0) signs in with the user's `rr_` API key from n8n's credential store; `pk_`/`tk_` credentials no longer work. n8n users re-enter their credentials after upgrading the package
- **server (B17)**: usage of a shared pipe is billed as one ledger row per paying unit, publication and resource, keyed `usage:<sha256 of those facts>` with no day in the key, updated additively and carrying `request_count` and `modified_at`; name calls no longer write per-task cumulative `task:{id}:{resource}` rows. Runs you own bill as before. Ledger consumers see one long-lived row per caller and publication
- **server (B18, with the auth keyring)**: `ROCKETRIDE_*` variables carry non-secret configuration only. Credentials live in the keyring, and `${ROCKETAUTH_*}` in pipeline text is a validation error. Pipeline authors move secrets from environment variables into the keyring
- **nodes (B19, with the auth keyring)**: nodes call external providers through `self.server(provider, …)` instead of with keys read from configuration or the environment, and in the cloud the engine has no direct egress. Custom-node authors convert their provider calls to the gateway API
- **server, vscode (B20)**: node configuration is stored path-addressed: values sit under the selected branch's value with shared leaves hoisted, defaults are not written, unknown keys are errors, and keys under a branch that is not selected are kept but left out of the view. Old-shape pipelines and artifacts are converted in memory at every server door (validate, start, publish) from each node's `legacy` block: the stored artifact is not rewritten, and the converted text is returned to the caller. The IDE converts on open through `rrext_convert`, and the next save writes the new shape. A component the converter cannot map is an error naming the key, so nothing runs on a guess. Nobody re-publishes for the shape change alone
- **nodes (B21)**: a node reads its configuration through `self.config` (on `IGlobal`) and `self.settings` (on `IInstance`: the configuration plus the call's parameters). `Config.getNodeConfig` and `getMultiProviderConfig` are deleted, and reading a `param`-flagged key from `self.config` raises. Every node in this repository is converted; external custom nodes follow the node guide (`docs/development/nodes/index.md`)
- **server (B22)**: node configuration is validated with hard errors at validate and at execute: unknown keys, and type, `min`, `max`, `enum` and `required` violations (they were typo warnings, and values went unchecked). A hand-edited pipe that relied on a silently ignored key fails with a message naming it
- **engine, nodes (B23)**: the engine imports a node's `IGlobal`, `IInstance`, `IEndpoint` and `IValidator` as submodules of its package (`<path>.IInstance` and so on), one file per class, and never reads a class off the package; `__init__.py` holds only the license header. External custom nodes move each class into its own file and empty `__init__.py`; `rocketride node convert` converts the definition, not the Python layout
- **engine, nodes (B24)**: validating a configuration imports only the node's optional `IValidator.py`, never `IGlobal.py` or `IInstance.py`, so those may import heavy libraries at module top; the `OPEN_MODE.CONFIG` guards in `beginGlobal` are gone. Custom-node authors move semantic configuration checks into an import-light `IValidator.py`; nothing else is required
- **engine (B25)**: the non-pipeline task stacks that `autopipe` built (`INDEX`, `SOURCE_INDEX`, `INSTANCE`, `TRANSFORM`, with `vectorizer` and `common/transform.py`) are removed: everything runs as a pipeline. A caller still driving the engine in those modes moves to a pipeline; a pipeline that names `autopipe` or `vectorizer` fails with an error
- **nodes (B26)**: the `remote` and `remote_server` nodes, which forwarded a pipeline's work to a remote host, are removed. Call a published pipeline by its address instead (`submit(name=…)`); a pipeline that still names them fails with an error
- **nodes (B27)**: the node factories (`getChat`, `getStore`, `getEmbedding`, `getReader`, `getPreProcessor`), the `ai.common` lookups over them and the `"combo"` sub-provider notation are removed; nothing in this repository used them any more. An external node that reached into another node's package through a factory must stop
- **engine, server, clients (B28)**: wire field names are camelCase. Data-op and SSE bodies spell `pipeId` (it was `pipe_id`); the engine's `>DBG` trace line names its fields `pipeId` (the pipe slot) and `componentId` (the component); and every body that carries a `pipeId` also carries `traceId`, the id of the request tree, which `apaevt_flow` gains too. The Python public API stays snake case (`pipe_id`, `trace_id`), and typed SDK properties do not change. Raw `on_event`/`onEvent` callback bodies change spelling (`pipe_id` → `pipeId`). The shell contract gains `traceId` as an append. A protocol-1 connection gets `pipe_id` beside `pipeId` in data-op and SSE bodies until protocol 1 is switched off; `componentId` is not translated
- **server (B29)**: the trace level belongs to each control: holders of a shared engine each pick their own, `>DBG` is emitted only for the bindings that asked for it, and the run log stamps `traceLevel` per control. `use(pipelineTraceLevel=)` and `submit(pipelineTraceLevel=)` keep working; the otel CLI's "run started without tracing" note applies per subscription
- **engine (B30)**: the engine debugger, which was never wired, is removed: the `engLib.Debugger` class, the `endpoint.debugger` property and `breakpoints` in the pipeline. No caller existed
- **server, clients (B31)**: the new event type `OPS` (`1 << 10`) carries a shared engine's engine-level output (counts, errors, bare prints, start, stop and crash) as `apaevt_ops`. Subscribing `OPS` or `DASHBOARD` on the `*` wildcard requires `sys.admin` (or the server's internal identity), and `OPS` is subscribed on the wildcard only. `ALL` does not include `OPS`. A non-admin client that subscribes `*` with `DASHBOARD` (or with `ALL`, which includes it) gets a `PermissionError`; admin tools add `OPS` explicitly
- **server (B32)**: `threads`, `args`, `env` and `ttl` passed with `submit(name=…)` are ignored, because the server controls them for a published pipe, and are listed in the result's `ignored` stamp. The same calling code runs in development and production
- **server, nodes (B33)**: `${ROCKETRIDE_*}` references are no longer baked into the pipeline from the launcher's environment when it launches. The pipeline keeps its placeholders, so its content key does not depend on anyone's environment, and the values come from the environment of the control the run serves; a pipe shared across users runs with each caller's environment. The nodes in this repository whose base classes read such values once for the whole engine (the llm, store, db and graph bases) are converted. A custom node that cached an environment-backed value at module scope reads it from `self.config` or `self.settings` instead
- **server (B34)**: `terminate` releases the caller's hold on the engine, and the engine stops when no hold remains; it is no longer a hard kill of a pipe others may be using. Only an operator, or the engine's owner through `rrext_engine_stop`, stops an engine outright
- **server (B35)**: an API key with an `endpoints` scope never resolves the `@spec` rung: its name calls start at `@me`. To test a webhook against a run started from the IDE, use your full key or the IDE, not the endpoint key
- **server (B36)**: the HTTP doors are `/webhook/{address}` and `/task/data/{address}`; `/webhook/{project_id}/{source}` and `/task/data/{project_id}/{source}` are gone, and the bare `/webhook` (ids in the body or the query) works only with a key scoped to exactly one endpoint. Change the path in the same edit that moves the credential into the header (B2)
- **server (B37)**: apps, pipelines and nodes share one namespace per developer id: one `deployment_projects` row per short id, its kind fixed, unique per org. Publishing a pipe under an app's short id in the same org, or the reverse, is refused with a message saying so. Version numbers come from that row and are never reused, and a pipe's row stores `developerId.pipeId`, the shape an app's row already has
- **server, nodes (B38, with the auth keyring)**: a `secret` configuration field holds only a keyring reference; a literal value is a validation error, and the `secureParameters` encryption is deleted. Authors who pasted keys into node configuration move them to the keyring
- **server, saas (B39)**: the single development team of an org membership (`org_members.dev_team_id`) is replaced by a team order (`org_members.team_order`). The first team is the home team and takes over both former jobs (`@spec` billing and the environment's team layer); the order also decides which team's publication answers `@team`. On the Profile, "Set as development team" becomes drag-to-reorder with a home marker on the first row. Nobody acts: the migration puts each member's current development team first, then the rest in membership order
- **engine, nodes (B40)**: an `IInstance` lives for one binding: it is built the first time a binding touches the component, `beginInstance` runs after the caller is set and `endInstance` when the binding's pipe is returned, instead of one instance per pipe slot reused by every binding. State a node kept on `self` does not survive a request: keep cross-request caches on `IGlobal` (never caller data) and cross-request state in `self.state` or `self.files`
- **server (B41)**: on OSS each user has a desktop list, seeded from the server's apps at first sign-in: `desktop_add` and `desktop_remove` take effect, and `onDesktop` is real on login and in `rrext_app list`. An OSS user who removes an app no longer sees it. No action needed
- **server, clients (B42)**: store paths use flat roots: `@me/`, `@<team>/`, `=team/<tid>/`, `@org/`, `=org/<oid>/`, `=user/<uid>/`. The `@/User/…`, `@/Team/<name>/…`, `@/Team/=<tid>/…` and `@/Org/…` spellings and the segment-level `=<id>` are refused. Scripts and saved paths change spelling; rocket-ui's workspace and the run-log writer move with the release
- **server, clients (B43)**: publish targets are `@me`, `@<team>`, `=team/<tid>`, `@org`, `=org/<oid>` and `@public`. `@team/…` is refused with "publish to `@<name>` or `=team/<tid>`", and `@user` with "publish to `@me`". The CLI's `--to`, `--publish` and `--from` values and the SDKs' publish `target` change spelling
- **server, clients (B44)**: the per-call `team` option of `submit`, `send`, `pipe` and the SDK methods is removed. A rooted address names the rung instead (`@<team>/…`, `=team/<tid>/…`), and a rooted address never falls through to another rung. Callers that passed `team=` write the root
- **server, clients (B45)**: the `teamId` of deployment and publication rows keeps its name but carries the audience the server composes (`=user/<uid>`, `=team/<tid>`, `=org/<oid>`, `@public`) instead of `user~{uid}`, a bare team id or `~public`, and the rows add `audience`, `rung` and `handle`. Clients pass the values back unchanged. Code that parsed `user~` or `~public` reads `rung` and `handle` instead; `teamNameOf` and `wireTeamIdOf` stay as deprecated pass-throughs
- **saas, server (B46)**: the team names `me`, `org`, `spec`, `public`, `team` and `user` are reserved, ignoring case. Team names are unique per org ignoring case on every database (`name_key`, migration `0035`) and are resolved ignoring case everywhere. In an org with case-only duplicates the later teams are renamed `<name> (N)` and the oldest keeps its name; a team named with a reserved word is renamed before rollout
- **server (B47)**: a run's environment is always the caller's org, then home team, then user, on every rung, and the engine starts with its control's environment; a run with no caller takes the org, then the publication's team. A Development member calling Production's publication runs it with Development's variables, and keys a pipe needs from its caller can live at user level
- **server, saas (B48)**: a usage row's team is the team whose publication served the call: the home team on `@spec`, the billing stamp on `@me`, the answering team on a team rung, and none on `@org` and `@public`. Rows with no user (schedules, run-now) are written instead of refused. Billing by team reads "served by", and a team's totals include its members' calls of its publications
- **server, saas (B49)**: the server's own settings move from `ROCKETRIDE_*` to `RR_*`, because every `ROCKETRIDE_*` variable in the server's environment is one a pipeline may reference and every engine inherits. A standalone server's API key is `RR_APIKEY`; `ROCKETRIDE_APIKEY` is only what a client sends, and a server that has it without `RR_APIKEY` refuses to start rather than accept every login (set `RR_APIKEY` to the same value when one `.env` serves both, as `.env.template` now does). `ROCKETRIDE_MOCK` is `RR_MOCK`. A retired spelling is a hard error at startup that names its replacement, never a fallback. The engine's built-in MCP server reads `RR_MCP_ENGINE_URI` and `RR_MCP_ENGINE_AUTH` (then `RR_APIKEY`) and no longer the client's `ROCKETRIDE_URI`/`ROCKETRIDE_AUTH`/`ROCKETRIDE_APIKEY`; the standalone MCP servers, the SDKs and the CLIs keep their `ROCKETRIDE_*` names. A standalone server's key is now compared in constant time
- **client-python, client-typescript**: a database transaction runs on a pipe, as the database nodes now require: they keep no session and refuse `session_id`.
- **graph_hydradb**: the HydraDB endpoint is the node's **API URL** (`hydradb.base_url`, default `https://api.hydradb.com`); `HYDRA_DB_BASE_URL` in the engine's environment is no longer used to route calls. An engine that still sets it to another endpoint refuses to start a node left at the default API URL, so a private deployment is never left for the public API silently: set the API URL to that endpoint, or unset the variable to use the public API. `client.database.transaction(...)` opens a pipe on the control and sends `begin` on it; `tx.query()` runs each statement on that pipe, and `tx.commit()` or `tx.rollback()` ends the transaction and closes the pipe, whatever the server answers. `tx.close()` closes the pipe without a commit, which rolls back. A commit the server refuses knowing that nothing of the transaction was committed fails with the code `TRANSACTION_NOT_COMMITTED`. A failure of the COMMIT itself in the database never carries that code, since a connection lost while COMMIT was answered reads the same and the server cannot tell whether it was applied: that failure, and every other commit error, whatever code it carries or none, leaves the outcome unknown. The server sends the code only while nothing was written in the transaction: every statement sent in it but a savepoint statement, every insert-lane batch that joins it and the COMMIT itself mark it, on every database and whatever the SQL, until the next `begin`; a rollback cannot undo work already durable (an implicit commit on MySQL or MariaDB, anything on ClickHouse), although it answers `ok: true`. A `COMMIT` or `ROLLBACK` that the database itself fails discards the pipe's connection, so nothing the database still holds of the transaction outlives the call, and the pipe's next call connects anew. Once a transaction has ended, `tx.rollback()` answers `ok: true` only when it certainly ended without a commit (rolled back, closed, or a commit refused with `TRANSACTION_NOT_COMMITTED`) and `ok: false` when it committed or when a commit's outcome is unknown (a commit error with any other code or none, or an answer that never came or has not come yet), since the server may have applied it. `begin` answers with the node that holds the transaction (`nodeId`), and a transaction opened without a node id sends its later calls to that node, so no other node with an `execute` tool runs a statement outside it. Every frame of a pipe after its open names the request tree the open answered with (`traceId`), and the server refuses a frame whose tree is not the slot's: a handle whose pipe was reaped idle gets the server's error instead of reaching the request that took its slot. An engine numbers its own slots, so a control a restart moved can hold one slot open on two engines (the pipe finishing on the engine it left, and one opened on the new engine): the server keeps a record for each, a frame naming its `traceId` reaches its own pipe on its own engine, and a frame naming the slot alone (an older SDK) is refused while the slot names two pipes. In Python, `async with await client.database.transaction(token=...) as tx:` commits when the block ends and rolls back when it raises; in TypeScript, `client.database.transaction({ token }, async (tx) => ...)` commits when the callback resolves and rolls back when it rejects; the pipe is closed either way. `begin_transaction` / `beginTransaction`, `commit` and `rollback` by session id, and `query` with a `session_id` / `sessionId` are refused client-side, before anything is sent, with a message naming the new calls. The TypeScript members stay because the 2.0 contract is append-only, and `DatabaseLike` and `DrizzleDatabaseLike` gain an optional `transaction`, which the ORM bindings need. Drizzle's `db.transaction()` and a Sequelize transaction each run on one pipe; their nested transactions are savepoints, which the node runs as nested transactions (the Sequelize binding rewrites every savepoint name, quoted or not, to an identifier the node recognises, one per distinct name: an unquoted name is folded to lower case first, as PostgreSQL folds it, so `"a"` and `sp_a` stay two savepoints and `A` and `"a"` stay one). `rocketride/drizzle`'s `PipesTransport` drops `commit(sessionId)`, `rollback(sessionId)` and `withSession`, and its `begin()` returns the transaction's own `PipesTransactionTransport`. The server reaps a pipe that gets no call for 60 seconds and rolls its transaction back, and the SDKs send no keepalive. Callers move to `transaction()`

### Added
- **shell**: `Button` takes `disabledReason`: a disabled button with a reason stays focusable, ignores activation and announces the reason. `DropZone` takes `onDroppedFiles`, which walks dropped folders into their files, each with its path relative to the drop (`IDroppedFile`)
- **shell**: DataGrid gains opt-in keyboard rows and selection. With `onRowActivate` (Enter) or `selectable`, Arrow Up/Down, Page Up/Down and Home/End move the focused row, a click focuses its row, and tabbing back into the grid resumes from the row focused last; the grid (already `role="grid"` from Tabulator) gains an `aria-label` from `title`. Space toggles selection and `onSelectionChange` reports the selected rows; a local page turn keeps the selection, a remote (`fetchPage`) page turn reports it empty. Focus moves to the neighbouring row when its row is removed, also when that sends a paginated grid back a page. Grids without these props are unchanged
- **shell**: `TabControl` takes `onClose` (a close button beside each tab, and Delete on a focused tab) and `onAdd` with `addLabel` (an add button after the tabs). Every close button and the add button are in the Tab order, while the tabs keep one tab stop and arrow keys still move between them. The add button, overflow chevron and trailing slot now sit beside the `role="tablist"` element instead of inside it, so host stylesheets select the strip by `data-rr-tab-strip` (the VS Code sidebar's flattened band does); strips without these props look and behave as before
- **shell, shared**: `ChatInputField` and the compact `DropZone` take `autoFocus`: the field (or the drop bar, where Enter opens the file chooser) takes the focus once when it opens, and the drop bar draws a focus border. `PipePicker` takes `onChoosePipe`, under which a pipe tile's action (and By address's Find) is the choice, with no node step
- **nodes**: add experimental `tool_redis` with seven namespaced Redis/Valkey utilities, read-only defaults, bounded results and hosted TLS/public-host guards. The connection settings build one pool per control; Key prefix, Allow writes, Default TTL and Maximum value bytes are parameters of the call, which a pipeline can expose and an agent cannot set, and a value the node refuses fails the call, with a warning when the node is saved (#3049)
- **builder**: `--cmake-config=Sanitize` (Linux only) builds the engine, its C++ test programs and the C++ nodes with ASan and UBSan in one build (#3338)
- **ci**: an opt-in sanitizer job: a pull request that changes C++ code and has the `ci:sanitize` label, or a manual run, builds with `--cmake-config=Sanitize`, runs `server:test` and `nodes:test`, and shows the sanitizer reports grouped in the job summary. It is not part of `CI OK` (#3338)
- **shell**: `site.organization` (Organization and WebSite JSON-LD), `site.notFound` (the site's own 404 page), IndexNow submission of changed pages when `RR_INDEXNOW_KEY` and an `https` `RR_APP_URL` are set, eleven more named crawlers, and a warning when an engine serves published pages without `RR_APP_URL` (#3140)
- **shell**: public pages can carry `image`, `published`, `modified` and `authors`, which add link-preview tags, `BlogPosting` JSON-LD and sitemap `lastmod`. `site.feeds` serves Atom feeds, and llms.txt groups pages under their parent (#3139)
- **shell**: a public page can bind `plans`, `plans:<appId>` and `app:<appId>` into its crawler snapshot, with `Product`/`Offer` and `SoftwareApplication` JSON-LD. `Account.get_public_plans` supplies the plans, and crawler responses with bound data are sent `public` with a max-age of at most 300 s, when they expire (#3138)
- **shell**: apps can declare public pages and site metadata (`publicPages`, `site`) in `dist/app-manifest.json`. Publishing refuses an invalid or unprivileged declaration, and the engine keeps one page map built from every published platform app (#3135)
- **scraper_beautifulsoup**: a web scraper node with two services. The source reads configured feeds, JSON APIs and HTML pages once per run, so it can start a scheduled deployment, and sends one row per item on `answers` (every row with the same columns, including a `url_hash` dedup key) and one document per item on `text`. The tool gives an agent `fetch_page` (markdown, text, HTML or links), `extract` (CSS selectors), `fetch_feed` and `fetch_json`. Every request and redirect hop resolves the host once, must reach a public address and connects only to it; a redirect to another origin drops credential headers and refuses to resend a POST body; one timeout bounds the network time of the whole fetch, every redirect hop, DNS lookup, TLS handshake and response headers included (the wait that paces requests to one host is not counted); responses are size-capped (a redirect's body is never read) and requests to one host are paced. An optional URL allow-list pattern must begin with the literal scheme and an exact host (or `[^/]+`, which says any host on purpose), and is matched against the URL exactly as it is sent, so a `..` path segment cannot escape a path-scoped pattern. **Max characters per tool result** caps what one tool call returns to the agent. The tool's network fields (timeout, size cap, pacing, user agent, the allow-list) and its two character limits are parameters of the call, which a pipeline can expose and an agent cannot set: calls with the same values share one fetcher, so pacing holds across them for as long as the node keeps it (eight sets of values, the oldest dropped first, and a dropped one starts pacing afresh), and an allow-list pattern that does not begin that way fails the call, with a warning when the node is saved. `ai.common.utils` gains the shared DNS-pinned session (`pinned_session`, `resolve_public_addresses`, with `abort()` to end a request in flight), the allow-list checker and URL canonicalization moved out of `tool_http_request` (`url_matches_pattern`, `check_allow_pattern`, `canonicalize_url`); `validate_public_url` and `tool_http_request` now use the same public-address rules and pinned transport, so there is one copy of each. A `tool_http_request` call to a host that does not resolve now fails with `Unresolved URL host: <host>` (#2420)
- **clients**: `rocketride node convert <files...>` (both CLIs) converts a custom node's old-format `services.json` (`preconfig`, `fields`, `shape`) to `propertyDefinitions`/`properties` and adds its `legacy` block, derived as `tools/legacy_blocks.py` derives it, so pipelines saved against the old definition are converted at the server's doors. Offline; rewrites in place, or `--out` / `--dry-run`; prints a warning for everything it cannot carry over (B6). The Python and TypeScript converters are checked against one fixture set
- **engine, clients**: `pipe.cancel()` (TypeScript and Python) stops the request a data pipe is running. It sets one flag on the pipe inside the engine; the binder checks it before every node call and before every lane except close, so the write in flight fails at the next node boundary with error code `TASK_CANCELLED` without any node taking part. The pipe's `close()` still releases its slot, and answers `TASK_CANCELLED`: it finishes nothing, nothing the pipe held is processed, and the object counts as failed. The `cancel` frame attaches to the caller's own binding like a write, so no caller can cancel another's request. Cancellation is cooperative: a node in the middle of its step finishes it first, and a cancel that arrives while the last node runs lets that write complete. It drops what the pipe still holds and fails the object; it never undoes what a node already did (a write a node already made stays made, and text a streamed body already delivered stays delivered). Neither the clients nor the server add a deadline of their own any more: `submit()` has no `timeout` argument, and a request runs until the pipeline answers, fails, or the caller cancels its pipe; a `requestTimeout` / `request_timeout` configured on the client still applies, as the caller's own bound
- **ai, client-python, client-typescript**: native tool calling. A `Question` with a non-empty `messages` list, and optional `tools`, is sent to the model as real provider turns, and `Answer.fromResult` returns the model's message, its tool calls and a stop reason. The Anthropic, OpenAI and OpenAI-Compatible API nodes support it, and any other LLM node answers with `tools_unsupported` before calling its model. Tool names keep their dots: the engine maps them to names each provider accepts and maps calls back. The prompt node keeps a turn's conversation and tools, and the guardrails node checks a turn's last user message and the arguments of its tool calls. A `Question` without `messages` works as before (#2838)
- **client-python**: `rocketride --version` prints the installed package version
- **mcp**: every HTTP MCP tool now declares explicit `readOnlyHint`, `destructiveHint` and `openWorldHint` annotations, the server sends `instructions`, the four core workflow tools ask Claude Code to load them upfront (`anthropic/alwaysLoad`), and the engine serves OpenAI's plugin domain-verification token at `/.well-known/openai-apps-challenge` from `MCP_OPENAI_APPS_CHALLENGE_TOKEN` (404 while unset) (#2997)
- **docs**: a Cloud Databases page under Deploy & Operate says what an app owner gets from the `rocketride_sql`, `rocketride_vector` and `rocketride_graph` databases: one per organization shared by its members, plus team and personal ones, and none per app; up to 6 transactions at once per database and no storage, table or query-rate quotas; uninstalling an app leaves its tables, while a member leaving or a team or organization being deleted retains a database for 30 days before a final dump and deletion; backups configured for whole-cluster point-in-time recovery over 30 days; and no export. `ROCKETRIDE_APPS.md` gives app agents the short version (rocketride-saas#788)
- **appdev, vscode**: an app created as `local.<name>`, before its organization had a developer id, can be moved into the organization's namespace from the App Builder. On the Store and Deploy tabs the read-only banner now offers to move it to `<developerId>.<name>`; once the user confirms, VS Code rewrites the app id in `package.json` (and the publisher and package name, if they are still the ones the app was created with), in the `.rrapp` file and in `src/AppDescriptor.ts`, then reopens the App Builder on the new id. It refuses when another app in the workspace or on the server already has the new id, or when one of those files has unsaved edits, and replaces each file in one step. Nothing on the server is renamed: the user's saved settings for the app, in the App Builder and the preview, start fresh, and the old ones stay in the user's server file store under the old id. The web App Builder still asks for the rename by hand (#2471)
- **nodes**: add tool_skills, a Skills tool node that gives agents custom skills in the `SKILL.md` format, entered in the node or read from a folder in the RocketRide file store. The `load_skill` description lists each skill's name and description, and the agent loads a skill's instructions with `load_skill` and its bundled files with `read_skill_file` only when it needs them. `skills` and `folder` are parameters of the call: each call reads its skills from the caller's file store, so a changed folder needs no restart
- **nodes**: the MCP Client sets environment variables for a stdio MCP server (`env`), so a server that reads its API key from the environment can be configured in the node, and with `allowedTools` set exposes only the named tools: the others are left out of the agent's catalog and a call to one is refused without reaching the server. `allowedTools` is a parameter of the call (a pipeline can expose it; an agent cannot set it), so one control serves callers with different lists
- **server**: a seeded app version records the sha256 of the bundle it was copied from (`metadata.build.bundleSha256`), and `bundle_changed()` tells an orchestrator whether the pod's build differs from the app's newest seed, so a deploy can re-seed only the apps whose build changed. An app whose public version is a direct deploy, not a seed, counts as unchanged, so a release never replaces it
- **tool_github**: four reads for apps that work on repositories with credentials held in the node configuration: `repo_contributors`, `repo_languages`, `label_list` and `user_get` (the PAT user, or the App itself under App auth). They return `{status, data, rate_limit, next_page}`: rate-limit counters from the response headers, the next page number from the `Link` header, and a non-2xx answer as a result with `status`, `message` and `documentation_url` rather than an exception; tokens, private keys and bearer headers never appear in a result or an error message. Existing tools keep their return shapes (#2592)
- **tool_github**: `repo_tree` lists a repository recursively at a branch, tag or SHA (default `HEAD`, the default branch), sorted by path, with GitHub's `truncated` flag and a `complete` flag of its own, in the result envelope of the repository reads. With `walk: true` a listing GitHub truncated is completed from subtree reads pinned to the SHA the ref resolved to, so a branch that moves during the walk cannot mix revisions: each subtree is read recursively and only one GitHub truncates again is split into its direct children, so a repository the size of Linux takes tens of requests. `max_requests` (default 1000) and `max_entries` (default 200000) bound the walk; the entry cap is what stops a git bomb, where a few trees referenced from thousands of paths multiply entries while requests stay few. A partial result is always `complete: false` with a `message` that names the bound, or the subtree whose read failed and its status, and still holds the entries GitHub's truncated listing had named (#2464, #2592)
- **tool_github**: `graphql` runs a GraphQL document (`POST /graphql`, optional `variables` and `operationName`) and returns GitHub's `data` and `errors` in the same envelope; GraphQL errors are results, not exceptions. With `readOnly` on, a document containing a mutation operation is refused before anything is sent; with it off, mutations run only when `graphqlAllowMutations` (off by default) is on, so a pipeline that adds nothing keeps the reach it has today; and `graphqlMaxResponseBytes` (4 MiB) caps the response body. A `tools` list registers only the named tools, so an agent's schema holds just those (#648), and an unknown name stops the pipeline at start. `graphql` and the repository reads wait out primary and secondary rate limits, GraphQL's HTTP 200 rate limits included and a minute when GitHub names no wait, within `rateLimitBudgetSeconds` (60, shared by every request of one call, a `repo_tree` walk included) and `rateLimitMaxRetries` (3 retries of each request), sending a freshly minted credential on each retry, then return the rate-limit error with `retry_after`; an answer GitHub partly ran is never retried (#2592)
- **tool_github**: credentials stay on the server for apps that work across repositories. Under GitHub App auth `installationId` is optional: without it the node finds the installation per repository (`GET /repos/{owner}/{repo}/installation` with the App JWT), caches it, and caches and refreshes a token per installation, so one pipeline reads repositories in several organizations; a repository the App is not installed on fails with a message naming it, a cached installation GitHub no longer knows is looked up once more, and a 401 to a cached installation token is retried once with a fresh one. An optional `credentialMap` (rows of repository and credential in the canvas form, a JSON object in a pipeline file, App credentials as their JSON text; a hand-written pipeline may also use App objects or one `${ROCKETRIDE_*}` placeholder holding the whole map) gives each call the most specific credential for its repository: exact `owner/repo`, then `owner/*`, then the `*` default, each a token or an App credential, with the node's own credential as the default when the map has no `*`; the whole map is checked at pipeline start, and a repository with no match and no default fails with a message that names it and never the map. Every tool's result and error now has each token, private key and minted installation token the node holds replaced with `[REDACTED]`, REST envelope errors before their 2,000-character cap; `graphql`, `user_get` and `installation_repos` take an optional `repo` that picks the credential, and a REST path with a `.`, `..` or empty segment is refused before it is sent, checked after decoding the path completely, so an encoded slash, a double encoding or a backslash cannot hide one (#2592)
- **tool_github**: `installation_repos` lists the repositories a GitHub App installation can reach, with the `installation_id` it used; `user_get_repos` takes `affiliation`, `visibility` and `sort` and keeps its paging and list result. Three writes return the result envelope and, in read-only mode, the refusal as a result: `pr_request_reviewers`, `pr_remove_requested_reviewers` and `issue_add_labels`, which appends where `issue_edit` replaces the whole label set. A write is retried only after a rate-limit answer, which GitHub sends instead of processing it, never after a timeout or any other failure (#2592)
- **server**: `RR_PARAM_TOKEN_SECRET` gives a deployment its own key for the `secureParameters` tokens the engine writes into pipelines. With it set, the engine encrypts new tokens with AES-256-GCM under a key derived from the value by HKDF-SHA256, with a random 96-bit nonce per token. Each token starts with a format header (`RRPT`, version 2) and an ID of that key, both authenticated with the ciphertext, so a token that was altered anywhere fails to load, and a token from another value fails with an error naming the variable. Tokens in the original format still load. Tasks never receive the variable: when it is set, the engine decodes a pipeline's tokens before it writes the task file. Without it, tokens are written and read as before
- **shared, hello-ui**: one catalog picker for every host, `apps/shared/src/components/catalog`: category pills, the entries as a grid of cards or a list of rows (the host owns the toggle and passes `view`), and the detail panel an entry opens. The host passes the colours (`palette`); without one the picker follows the shell theme. hello-ui shows the desktop first and opens the catalog from a Catalog button in its top bar. An agent's detail ends with an API section, after the README: its address, its sources (each with the address a run starts at and an Endpoint Info button that opens the endpoint dialog the editors show), and its per-call parameters (public name, default, type with bounds or allowed values, description). The pipeline's other nodes are not shown
- **server, clients**: `interfaces()` also answers `parameters`, the pipeline's per-call parameters as a caller sees them, in the publisher's order: `{name, default, type?, title?, description?, enum?, minimum?, maximum?}`. `default` is what a call gets when it omits the parameter (the publisher's configured value, else the node's default). The node and field behind a name are not told, and an entry that names no parameter leaf is left out
- **server, clients**: a pipeline's `store` block takes a `version`, the author's own version as an app's package version is: `major.minor.patch` with an optional pre-release tag, anything else refused at pack and at the deploy door. The default block carries `1.0.0`. An agent's catalog entry and desktop tile show it; a block without the key shows none. The registry's version number is unchanged: each deploy counts it, and a pin or a rollback names it
- **shared, rocket-ui, vscode**: the Default of a parameter is editable on PACKAGE › API Params. It is the target component's config value, the one the node's panel on DESIGN edits; a typed value is checked against the field's type, bounds and allowed values, and an emptied one removes the key so the node's own default applies
- **server**: a task that crashes ends as `Stopped unexpectedly` instead of `Stopped`, shows `Unexpected termination: <what happened>` in its console and records the run's outcome as `error`, not `cancelled`. The engine's crash handlers on Linux, macOS and Windows and the JVM's abort and exit hooks end with `>EXIT*Crash*...`, a new error code, instead of `Fatality`; a fatal error given a single error keeps that error's code, and every fatal `>EXIT` names the place it was raised rather than the monitor. `eaas.py` shows the engine's `>DUMP` as `Crash dump: <file>` instead of `Unknown control`, and treats a task process that ends without a word as crashed when a crash signal or an OOM kill (`SIGKILL`) ended it, or on Windows a crash exception code, as a fast fail does (#2879)
- **server, client-python, client-typescript**: a control a restart moved off its engine says so on the wire instead of reading like a run that was stopped. The task channel (`addMonitor('*', ['task'])`) gets an `apaevt_task` with `action: 'end'` and `reason: 'restart'`, carrying the control's `name`, `projectId`, `source`, `controlId`, `runKind` and `eventTime` and no `engineKey` or `logSeq`, and the control's status, in `rrext_get_task_status` and in the `apaevt_status_update` its monitors get, carries `awaitingRequestAfterRestart: true` beside its stopped state (`state` CANCELLED, `completed`, `status` "Stopped", `engine.availability` "stopped"). The field is absent from every other status. The control's next request sends `begin` when it starts an engine, as any engine start does; when it joins an engine that is already running (another holder's) the server sends the control's own `begin` (in the engine's lifecycle shape, with that engine's `engineKey`), once, so a list of running pipelines that reads only the task channel sees the run live again. A dormant control whose engine stopped on its inactivity timer gets the same `begin` when its next request joins the engine another holder started again. A restart of a control waits for an earlier restart of it that is still applying its spec or telling its move, so the earlier `end` is never overtaken, and a request that waited in the start gate while a restart replaced the spec is refused with `TASK_ENGINE_UNAVAILABLE` (send it again) instead of starting the new spec with the old engine shape. Both SDKs' `TASK_STATUS` gain the optional field (the Python model leaves it out of `model_dump()` while it is unset, so every other status the server dumps stays as it was), and their task event's `end` body documents `reason`, which an engine's own end also carries when it was stopped for one (`user`, `ttl`, and `restart` when a restart let its last hold go)
- **server, client-python, client-typescript**: a `TASK_ENV_CHANGED` refusal carries `names`, the `ROCKETRIDE_*` variables whose values differ (never a value), beside its `message` and `code`, so a caller names them without reading the sentence. Every SDK exception exposes the field beside `code` and `hint`: TypeScript `names` (an empty array when the packet lists none), Python `names` (an empty tuple)

### Changed
- **playground, canvas, rocket-ui, vscode, nodes**: opening an agent and using it takes one or two clicks. The Playground's sidebar has a search field ("Open an agent…", "Open a pipeline…" in Advanced) in place of + New connection: it lists your running Play runs (Advanced), your agents and, as you type, the store and a typed address, with ↑ ↓, Enter and Esc; the dev tool's New connection picker tab is gone. Opened on its own, the Playground lands on the agent used last, in a New conversation, and the picker's tiles open the agent with no source step. A connection is kept under its source's address, so the picker, a tile, a link and the canvas button land on one connection; an agent with more than one way in names the open one in a header switcher and under its name in the tree. On the canvas every request source that takes data (Chat, Dropper, Webhook) shows Open in Playground, stopped or running: on a stopped source the click presses Play and opens the Playground once the source is ready, beside the canvas (a new editor group in Rocket Builder, the column beside the pipeline in VS Code). The Webhook sends the Playground's `open-tool` note beside its endpoint note; the Tools endpoint, entered by tool calls, has no button until the Playground makes them. The Catalog's Get Agent adds an agent and opens it in the same click. A workspace whose dev-tool rail has never been changed shows the Playground in it; installing, removing or moving a tool saves the rail, so a removal sticks
- **server, clients**: a restart keeps its control and its control id. The new pipeline is checked first, on a copy of the control (every check a start runs: conversion, component ids, parameters, placeholders, the environment, the typed values, the hosted policy, the databases, a dev run's credit); a refused restart leaves the control as it was. Then it goes on the same control in place: a pipeline whose engine and global keys are unchanged restarts nothing; another configuration on the same engine keeps the engine and the hold and releases the old IGlobals there; another engine (or the same key on an engine that cannot serve it: not running, other databases, or an owner's engine whose default environment carries the old values) is started or joined by the control's next request, a ttl-0 control included, and the engine it left keeps the control's hold only while requests opened there are still open. Nothing is started by the restart and no open request is cancelled; the control reads stopped until its next request and its monitors are told so. The reply's `token` is the same id and `converged` is `none`; `get_task_token()` / `getTaskToken()` stays, to find a control another session started
- **server, clients**: a `@spec` call whose `${ROCKETRIDE_*}` values (a per-call `env`, or a saved setting that changed) differ from those the caller's live control of the same spec runs with is never served with the old values in silence. `submit()` puts them on that control in place, as a restart would, and runs the request under the same control id; `use()` with `useExisting` / `use_existing=True` attaches as it runs and lists `env` in the reply's new `ignored` (and `pipeline` when the running spec differs); any other `use()` is refused with the new code `TASK_ENV_CHANGED`, whose message names the variables that differ (never a value) and the two ways out
- **nodes**: the nodes that exist for tests are named `test_*`, ship with the other nodes, and are hidden from the catalog (`internal`): a pipeline that names one still loads it. `doors_probe` is now `test_doors` (provider `test_doors`, protocol `test_doors://`). `test_crash` is new: it ends its task process the way the text it receives asks (`segv`, `abort`, `failfast`, `sigkill`, `exit`, `sigterm`) and is refused on a hosted server (`nosaas`). The crash tests used to write a node of their own into `nodes/src/nodes` on every run and left it there when a run was killed
- **client-typescript, client-python, shell**: three members that 2.0 had dropped or tightened are accepted again, so code written against SDK 1.x and shell contract v14 still compiles. `restart()` takes `token` as optional and refuses a call without one before anything is sent (TypeScript throws, Python raises `ValueError`), naming `getTaskToken` / `get_task_token` as the way to get it. `deploy.createApp` / `deploy.create_app` take `developerId` / `developer_id` again, deprecated and ignored: the files carry the slug alone. The account view takes `onSetDevTeam` again, deprecated and never called, and its `onSetTeamOrder` is optional: without it the Teams card shows the order and the home team and offers no way to change them
- **docs**: the MCP connect page gives Cursor an Add to Cursor button and app link, where to sign in, a config with no key, the CLI sign-in commands, the API key form for a machine with no browser, cloud agents and the Enterprise allowlist step. The connect, overview and security pages list Cursor and VS Code with the clients that sign in through the browser. A new Set Up Claude page covers adding RocketRide on each Claude plan and for an organization, a first check, Claude Code, tool approvals, sign-in fixes, widgets, files and limits. `tests/test_mcp_install_links.py`, run by `docs:validate`, checks that the install links name the same server URL as `docs/agents/.mcp.json` (#3489)
- **docs**: links to the documentation site point at `docs.rocketride.ai` everywhere outside the docs site config (#3375 moves that): node documentation links, package READMEs, the VS Code extension, the shell and app docs buttons, MCP deprecation messages, the shell's fallback public-pages `llms.txt` docs link, and the agent plugin and skill files. `docs.rocketride.org` still redirects to the same page, so existing links keep working
- **builder**: when `dist/server` holds an engine built from the same sources as another build type, the build stops and says to pass that type with `--cmake-config` to use it, or to rerun with `--force` to rebuild it; a `--cmake-config` other than `Release` never downloads a published engine, and `server:package` refuses an engine that is not `Release` (#3338)
- **shell**: one catch-all route serves public pages from the page map, with each page's title, description, canonical and `og:` tags in the head. `sitemap.xml`, `robots.txt` and `llms.txt` come from the same map, and `site.redirects` adds 301s (#3136)
- **shell**: publishing refuses a public page under `/db`, `/internal`, `/oauth` or `/marketplace/apps`, the SaaS extension's root routes, which a page could otherwise claim (#3311)
- **shell**: HTML files served from a version's build route (`/apps/<id>/v<N>/...`) carry `X-Robots-Tag: noindex`, so search engines index a public page at its own URL, not its build copy (#3311)
- **client**: when the engine answers `No authorization provided` to an empty credential, the Python and TypeScript clients keep that message and add a `hint` to the `AuthenticationException`: no API key was sent, set `ROCKETRIDE_APIKEY` or pass `auth` when creating the client, a local engine accepts any non-empty value unless `RR_APIKEY` is set on the engine, and RocketRide Cloud needs a key from `rocketride login`. The `rocketride` command line tools print an exception's own single-line `hint` first. The `deploy` commands and the `app` lifecycle commands now stop before they connect when no deployment API key is set; the message names `ROCKETRIDE_DEPLOY_APIKEY` and `--apikey`. The exception class and its message are unchanged
- **shell**: a dev relay owns the OAuth `state` when relaying, so an undecided visitor's cookieless signup context is not sent through it (#2978).
- **server**: on Linux and macOS a task run no longer takes the crash dumps that other engine processes left unreported in the crash database, and no longer names them in its output; they stay in the database, where an operator can take them by hand (#2918)
- **tool_tenki**: the node follows Tenki's rebrand to Luxor Agent Cloud, whose old names stop working on 2027-01-01. It is shown as Luxor Sandbox with Luxor's logo, uses the `luxor-ai` SDK 1.5.2 instead of `tenki` 1.4.1, connects to `https://api.luxor.ai` by default and accepts `lx_` API keys. A `tk_` key or a `tenki.cloud` endpoint still works until then, with a warning in the editor and at pipeline start; `https://api.tenki.cloud` is read as `https://api.luxor.ai`, so a deployed pipeline keeps working past that date once its API key is a Luxor `lx_` key. The node id `tool_tenki` and its `tenki.*` settings are unchanged, so existing pipelines keep working (#3320)
- **server**: crash dumps are opt-in: the engine writes them only when started with `--dumps` (Linux, macOS and Windows); like the `--log.*` switches it reads a value as a boolean, so `--dumps=false` keeps them off. `eaas.py` passes its own `--dumps` on to its task processes, and a pipeline's task arguments cannot turn it on (#2878)
- **ai**: EasyOCR recognizes the text boxes of an image in batches of up to 16 boxes that share a padded width, instead of one GPU call per box (`readtext` was called with EasyOCR's default `batch_size=1`). Batching a whole page with `readtext(batch_size=16)` would pad every box to the widest, 3.8x the recognition work on the test pages and a slightly different text; per width group each box gets the input it got alone, so only rare low-confidence characters can change (batched GPU kernels are not bit-identical to batch 1: 8 characters in 489k on an H100). A call's memory grows with boxes x padded width, so a call also stops at 256 model heights of padded width (about 0.25 GB with `english_g2`) unless one box is wider. On an 8 GB GPU, A4 pages at 200 dpi read 1.3-1.5x as fast in-process, and detection still sets their peak memory; an H100 model server read them 1.32x as fast one at a time and 2.25x with 32 in flight. On CPU EasyOCR still recognizes box by box. Words of a line that share a left edge are now ordered by their right edge, whatever order the engine returned them in; this applies on every device and to TrOCR too (#2897)
- **ocr**: in-process OCR (no `--modelserver`) no longer reads one image at a time per node behind `readerLock`, and the table path no longer runs unguarded: every EasyOCR and docTR call waits in a per-device memory budget (`ai.common.models.device_budget`) that admits a call when its estimated cost (EasyOCR from the image size, docTR a constant) fits in the driver's free memory plus the process's unused torch cache, less what the calls inside may still claim and a 512 MB margin; the first call always runs, at most 4 at once, in arrival order, re-checked every 0.5 s so memory freed elsewhere is seen. While another engine process on the GPU, or a process NVML cannot name, counts as a neighbour, calls run one at a time, as with the lock, since each process would count the same free memory (two budgets on one 8 GB card read 17% slower than two locks and spilled 4.1 GB into shared memory); for 30 s after such a neighbour appears, a lone call also waits until its cost fits. Each process hands its unused torch cache back to the driver before each call while such a neighbour counts and once its device has been idle for 2 s (`torch.cuda.empty_cache()` takes no device, so the cache of every device of the process goes back), so neither an engine that ran several calls alone nor a finished task's idle process holds memory the other needs. Only processes named like the engine, or not named, count, so the desktop and browsers do not, and since #3058 only those NVML saw busy lately where it can tell (below). Where NVML lists host pids (another PID namespace, as in a container), one unnamed process is taken to be this one, so a lone neighbour there is not seen. Without NVML calls run one at a time, with one warning. On an 8 GB GPU (Windows) with 12 worker threads and EasyOCR batching (#2897) on both sides, A4 pages at 200 dpi read about 1.7x as fast as with the lock and 850x1100 pages about 1.6x, without spilling into shared memory; two engines started together read about 1.7x as fast as two locks, and a second engine started while the first was busy about 1.8x (1.7x slower than the lock without the cache release). Surya and TrOCR, whose cost is not measured, run alone on their device within their process; beside another engine process they start without waiting for their cost to fit, so one can run while the neighbour runs a call; on CPU one call runs at a time per process, across all OCR nodes and the table path, which ran unguarded before; the table engine is loaded once when the first pages arrive together. With `--modelserver` nothing changes (#3015)
- **ocr**: the device budget (#3015) sets up a worker thread's cuBLAS workspace in a memory pool of its own the first time the thread enters on a GPU. cuBLAS allocated it with the thread's first matrix product, out of whatever torch had cached, and a cached block goes back to the driver only when nothing in it is in use, so after its cache release the idle process of a finished task still held 0.5-2.4 GB of driver memory on an 8 GB card with 12 worker threads, varying from run to run; it now holds 0.48 GB each time (a workspace of 8 MiB + 128 KiB per thread, two to a 20 MiB segment; 32 MiB on sm_90); a thread that ran a matrix product before its first call in the budget keeps its workspace where it was. Reads take as long as before: 16 A4 pages alone 23.1 s against 23.2 s (mean of 10 runs each; single runs vary from 20 to 28 s), and bursts and single pages that start after an idle release 0.998x as long (21 paired runs, 90% interval 0.983-1.015x). The idle release runs in one thread per device budget instead of a timer per drain (#3150)
- **ocr**: the device budget (#3015) counts another engine process on the GPU only if NVML saw it busy there in the last 10 s (`nvmlDeviceGetProcessUtilization`, any SM or memory sample above zero), so the idle process of a finished task, which holds a CUDA context for its idle TTL, no longer makes a task started beside it run one call at a time; a neighbour that is running still does, as before. Where NVML cannot report per-process utilisation, every listed engine process counts, with one warning; so it does, without a warning, until NVML has once sampled this process busy, so that a driver that samples no engine process cannot make a busy neighbour look idle; in another PID namespace NVML lists host pids, this process does not find itself in the samples, and the old rule holds. A neighbour that pauses for longer than 10 s counts again once it resumes, through the same path as a new neighbour (one call at a time, a lone call waits up to 30 s for its cost to fit, the cache is released before each call). A process reads NVML only when a call arrives, so one that was idle itself takes a neighbour it saw before the gap as known, and its next call enters without that wait, beside the calls the neighbour may have admitted while it did not count the idle process. On an 8 GB GPU (Windows), with the workspace change above, a 16-page A4 read at 12 threads beside the idle process of a finished task took 29.9 s against 38.3 s before (mean of 10 runs each, 20-48 s from run to run); beside a busy neighbour 43.3 s against 48.5 s (one develop run took 94 s; medians 42.6 and 43.4 s), and beside one that paused for 30 s mid-run and resumed 30.9 s against 34.3 s; the neighbour's own 48-page read was not slower in either case. A process that has just started may show start-up samples and count for about 10 s (#3058)
- **ai**: a connection authenticated with an API key that carries an `endpoints` scope (a machine webhook key, the MCP widget's upload key) can send only the commands that resolve runs through that scope: the data pipe, its event subscription, the run's status and pipeline, terminate, restart, the task lists and the run log. Every other command (account, key issuance, deploy, app pins, stores, launch, the dashboard and connection lists) is refused with `Command not permitted for an API key with an endpoints scope`, and so is any command added later. A subscription to `SUMMARY` or `TASK` events is sent the current status and task list only when the connection holds `task.monitor`, the permission the live events of those types need. Unscoped keys are not affected (#2961)
- **server**: `rrext_public_catalog` answers the Catalog by name, ascending and whatever the case, apps and agents as one list, sorted before the page is cut (a nameless entry sorts by its id, one name is ordered by id). Until now the list was not sorted as a whole: the apps came first and the agents after them. The pipe picker's feed (`kind: "pipe"`) keeps its order: the caller's rungs in ladder order, by name within each
- **rocket-ui**: Rocket Builder is listed under `ai` alone; the `pipelines` category is gone from its manifest, so the Catalog offers no "Pipelines" filter on its account
- **shell**: `CatalogPicker` and `ICatalogPickerProps` are gone from the shell; the picker is the shared one (see Added). No released shell contract named them
- **shared, rocket-ui, vscode**: the PACKAGE page works on the pipeline's one draft, the document the editor holds, the one the canvas edits; it no longer keeps a draft of its own. Its Save/Cancel bar shows while the document has unsaved changes (an edit on DESIGN shows it too) or an Assets file is pending: Save is the editor's own save, Cancel puts the document back to its last saved state and keeps it open (`IPipelineEditorHost.revert`; in VS Code the `host.pipeline.revert` op runs Revert File). The Assets pane's files are still held until Save
- **nodes**: every node lives in the engine's one `nodes/` folder, and `nodes` is a namespace package. Breaking: the engine no longer reads `--node_path` or a `local_nodes/` folder (EaaS still accepts `--node_path` and warns that it is ignored); put a custom node in `nodes/<name>/`. `scaffold_node` writes there, with the `nodes.<name>` module prefix (#2765)
- **server, vscode**: the release ships the Python nodes, all but `core`, in one archive beside the server archive, `rocketride-nodes-v<version>.zip`, and the server's `nodes/index.json` names it and lists each node's digest. Before a run starts, EaaS unpacks the nodes its pipeline names into `nodes/`, checked against the index, so no node code is downloaded at run time. The engine image, the Helm chart and the VS Code extension carry the archive. Breaking: a self-hosted install downloads the node archive too and puts it in a `nodes/` folder beside the runtime directory. Extract each release into an empty runtime directory: a node folder an older release left in `nodes/` is loaded instead of the archive's copy. Copy only the nodes you wrote yourself into the new runtime directory's `nodes/`, as the self-hosting page says. A VS Code extension older than this release installs the server without the archive, and every pipeline that uses a node from the archive then fails with `Refusing to run: could not get the pipeline's nodes`; update the extension with the server. EaaS reads the resolved schema of a node it serves from the archive out of the engine's listing, so `rocketlib.getServiceDefinitions(custom, internal=False)` also lists the services marked `internal` when asked: a pipeline names `response` like any other node (#2767)
- **ai**: a run's cloud databases are authorized with the credential of the connection the request came in on: `TaskServer.start_task` (a restart included: it runs a start's checks) passes `AccountInfo.auth` down as a call argument to `AccountBase.authorize_db_target(identity, target, *, credential=None)`, for the control it creates and for the engine it starts, so an account implementation can limit what a restricted key may reach. The credential is not stored on a control or an engine, written to the task file, logged, or added to the identity, and the default account ignores it. An account implementation without the keyword is still called as before, with a warning. A caller handed a control that already exists is authorized too: the question asked for the pipeline it submitted covers a control of the same configuration, and with `useExisting` on a control of another configuration the account is asked about that control's own databases and the reuse is refused if any is denied, so a restricted key cannot attach to a wider run of the same owner. A request that starts a dormant control's engine again passes its connection's credential as well; a restart the server makes by itself passes none (#2987)
- **shared, rocket-ui, vscode**: the editors and the sidebar read the server's restart signals instead of inferring them. A source's footer says "Restarted. The next request or Play starts it." when its status carries `awaitingRequestAfterRestart`; it guessed that from a stopped status with no start time and no errors, so against a server that predates the field a moved control now shows as stopped. The sidebar takes a pipeline a restart moved off its running list from the task channel's `end`, so it leaves the list even when no editor for it is open; a status that reads stopped still ends the entry too, for a server that predates the `end`, and a status that reads live still starts it, for a server that predates the `begin` a moved control's next request sends when it joins an engine already running. The restart offer of a Play refused for a changed environment lists the changed variables from the refusal's `names` (Rocket Builder under "Changed variables" in both of its dialogs, VS Code after the message), and quotes the server's sentence only when it lists none
- **server**: what runs by itself is read from the source's declared `sourceKind`, the one rule the engine key and the schedule check share: a `request` source (webhook, chat, dropper, the Tools endpoint, the Pipeline Tool) is started by its callers and takes no schedule or run-now, a `listener` source's schedule needs a run window (`ttl`) while its run-now runs until it is stopped, and a `scan` source (or a service that declares no kind) takes both; a refusal names the source and the rule. The engine key read class words before and disagreed with the schedule check on the Pipeline Tool, which now shares an engine as a webhook does, and an environment change on it swaps in place
- **server**: an app's `package.json` `appManifest` is checked at deploy (`deploy.add_app` / `deploy.addApp`, `rocketride app deploy`) and again when a version is published (`publish_app` / `publishApp`, `rocketride app publish`), against the types `AppManifestEntry` declares for the fields every caller's app entry carries (`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`, `requiredPermissions`, `authenticated`, `public`, and `configuration`, read from `contributes.configuration` when the manifest has that block), strictly, with `mode` one of `free`, `paywall` or `subscription`; a field set to `null` counts as left out. A refusal names each field (`appManifest.<field>: <why>`). An entry already stored with a value the type cannot carry is left out of a sign-in, with a warning on the server, instead of failing the sign-in of everyone the app reaches
- **ai**: while a transaction is open on a pipe, the database nodes' insert lanes run inside it and see its uncommitted writes; they were refused. Each batch runs in a savepoint that is released when the whole batch succeeds and rolled back to when it fails, which undoes the batch's writes as far as the database can roll them back. A generated query (`get_data`, `get_sql`, the questions lane) is still refused while a transaction is open, on every database, before the LLM is asked, with a message saying to run the SQL directly with `execute` or to commit or roll back first
- **shared, sql-ui**: SQL Explorer's connection, bridge, history and announcer layers live in `apps/shared/src/explorer` (`shared/explorer`) as factories the next explorers reuse: the tool session, the saved-connections store, the tool bridge (now with `dispose`), the endpoint ops, the active-key store, the `edit:` docKey family and the endpoint-key URI rule, the history store, the announcer with its live region, and the statement strip. SQL Explorer passes today's file, pref keys, text field and bounds, so what users see and what is stored do not change; the history bound `maxSqlChars` is now `maxTextChars`. See `docs/development/apps/explorer-library.md`
- **shared, playground**: Playground's send helpers live in `apps/shared/src/explorer/pipe/`: `model.ts` (agent, source and chat-body shapes), `sources.ts` (what each source takes, from `interfaces()`), `send.ts` (`sendTyped`, `sendFile`, `runLimited`, `failureOf`) and `results.ts` (reading a close body into lanes), imported by deep path (`shared/explorer/pipe/<file>`), not from the barrel. `ExplorerClient` gains `pipe`, and the send helpers take `Pick<ExplorerClient, 'pipe'>`. Playground imports them from there; what users see does not change. See `docs/development/apps/explorer-library.md`

### Fixed
- **shell**: an overflowing `TabControl` keeps the active tab (and its close button) in the strip instead of hiding it behind the overflow chevron, and an arrow key onto a tab that was in the overflow moves focus to it
- **shell**: a tool op call that reaches a controller's channel before it serves any op is held and answered once the controller starts serving, instead of being dropped until the caller's timeout. Held calls are answered after the controller's ops served in that turn are registered, so a held call for an op it does not serve gets the "no handler" error, as a new call does. A call now carries its caller's `deadline` (`IToolCallMessage.deadline`), and a held call whose caller has already timed out is dropped instead of run. The channel cannot see a caller that went away before its timeout (a closed frame), so such a call still runs at the serve and its reply reaches no one: an op whose handler acquires something the caller must release (SQL Explorer's `sql.resolveEndpoint` starts a temp pipeline) can leave it running until it idles out. At most 64 calls are held; past that the oldest is dropped and its caller gets an error reply at once saying the hold is full, instead of waiting out its timeout. A host that gives the frame and the controller one loopback channel (VS Code's sidebar builtins) still drops a call made before the controller serves
- **shell, test-ui, shared, sql-ui**: the workspace store reloads its prefs and settings when the signed-in user changes, so a user who signs in after another on the same page no longer sees the previous user's workspace, nor writes it into their own. Every other partition a realm had attached is read again as the new user, so a mounted dev tool or sidebar gets the new user's bag back instead of an empty one, and a host write that lands while that read is in flight waits for it instead of seeding defaults over the new user's file. A read started for the previous user that answers after the change is dropped, and so are that user's edits still waiting on the half-second save debounce or on a read. The prefs and state writers the shell handed a view stop working when the user changes, even after the new user's workspace loads, so what a view built for the previous user writes never reaches the new user's file (Rocket Builder's open tabs, flushed as the old view tears down, or an app that keeps its Documents across the change). A view's edit made before the new user's workspace has loaded, such as a theme toggle, is dropped: the view then shows the defaults or the previous user's last app, so what it writes is built from those and would replace the new user's saved values (their table layouts) or land in another app. A host's direct write to the shell prefs, the shell settings or the startup app made in that window cannot say whose it is, so it is dropped too; a realm's write to the shell prefs or settings in that window waits for the new user's read and lands afterwards, as its write to an app's partition does. SQL Explorer's history drops the previous user's queries when another user signs in, instead of showing them and writing them into the new user's history, and reads the new user's history once their workspace loads. The Test UI app now rebuilds its Documents and saved connections from the new user's workspace, as the other apps do, instead of showing the previous user's. The same user signing in again reloads nothing. Sign-out itself clears nothing: the previous user's state is dropped at the next sign-in as someone else
- **vscode, rocket-ui**: a dev tool's frame and sidebar keep their prefs (`usePrefs`) in the tool's own app partition, `app:<appId>`, the one the full app reads and writes, so an entry written in the full app is read in a dev-tool frame and the reverse. VS Code dev-tool mounts saved nothing before; rocket-ui's saved into the Pipeline Builder's partition, and what they wrote there stays unread. Explorer history written from two realms merges per entry instead of the last write replacing the other's: entries either realm added or removed and recording switches either realm flipped survive (a frame reconnecting does not write back what was removed while it was away), and a run one realm recorded before it saw the other's switch-off is not written. When the signed-in user changes, a frame or sidebar, open or opened later, reads the new user's `app:<appId>` bag, and its writes land in the new user's file without the earlier user's entries. VS Code's extension host sees the change only when it reconnects as the new user: until then an open frame keeps the earlier user's bag, and a write made then is dropped once another user signs in. In a VS Code frame, an open explorer's history keeps listing the earlier user's entries until its next write, which drops the ones already saved
- **rocketlib**: a node that consumes a media lane (`writeImage`, `writeAudio` or `writeVideo`) but defines none of `open`, `flush` (or `closing`) and `close` gets the stream settling the base class does in them. The engine calls only the hooks a node's class defines, so for such a node a stream that received every byte its BEGIN declared but no END got no END before the flush pass (text its END produces missed a node downstream that writes at its own flush), a stream left unfinished was neither ended nor reported at close, and the ENDs an object still owed carried into the next object. Such a node is now given each hook it lacks, doing that settling and nothing else; a node that consumes no media lane is unchanged
- **vscode, rocket-ui, shell**: the first dev tool installed in VS Code no longer hides Apps, Nodes and Pipelines in both hosts: the list it writes names the builtins first, as Rocket Builder's install does (their ids come from a pure leaf, `apps/shared/src/tools/builtinIds.ts`, that the extension host can import). Rocket Builder's rail keeps Explorer and Source Control where they were after a first install: a container the list does not name keeps its declared slot. A rail drag in a workspace whose rail was never arranged keeps the Playground in the list when the server does not list it this session
- **canvas, rocket-ui, vscode**: a run press answers whether it started a run (`IPipelineEditorHost.runAction` resolves a boolean for `run`, and `host.pipeline.run` answers one), so Open in Playground on a stopped source stops waiting when the save prompt is declined, a save is cancelled or fails, the subscription gate stops it or the server refuses the start; a later ▶ no longer opens the Playground for it
- **engine, server, clients**: the `close()` of a cancelled pipe finishes nothing. A cancel only refused the pipe's next write, and its close then ran as any close does: it answered with a normal result, the object was counted completed, and nodes' close hooks could still settle what they had received. Now the close releases the pipe without finishing it: the text it held is dropped unread, no end framing is sent, the object counts as failed, and the close answers `TASK_CANCELLED` (`close()` raises / rejects with a `PipeException` carrying that code; still call it to release the pipe). A cancel is accepted until the close hands the object to the pipeline's close, including while a text body is still being worked on, and then fails the object before any node's close hook runs. A cancel sent after that is refused as too late, because a node may already have committed the object, and the close answers with the object's result. So the answer always says what became of the object. A close with no cancel is unchanged. An HTTP request whose caller leaves mid-body, or while the pipeline is working on its text, ends cancelled with nothing completed. One whose caller leaves once its object is closing completes
- **client-python, client-typescript**: `restart()` sends the environment `use()` sends: the client's `ROCKETRIDE_*` values with a new optional per-call `env` laid over them, built by the same helper. A restart, the IDE's Restart and VS Code's restart-on-save included, no longer brings the pipeline back without the values its `use()` started it with. A restart of a team's deployed run (`team_id` / `teamId`) does not send the client's values, because the server applies no caller environment to a deployed run; an explicit `env` is forwarded as given. `restart()` returns nothing in either SDK: the control keeps its id. A spec `submit()` in the TypeScript SDK builds its environment with the same helper
- **tests**: the node suite ends without warnings. Three were ours and are fixed at the source: `ai.common.utils.agent_tools` asked a Pydantic v2 model for its deprecated `schema()` after `model_json_schema()` had failed; two Discord test classes declared a class-scoped fixture as an instance method (an error from pytest 10); the Telegram endpoint tests stubbed the scheduler and dropped the coroutines it was handed ("never awaited"). The fourth is third-party and filtered with its reason: google-auth and google-api-core announce a grpcio 1.83 minimum for April 2027, and weaviate-client caps grpcio below 1.80
- **ai**: an account push for a user the account store no longer has signs that connection out and closes it. `push_account_update` and `push_org_update` caught the failed rebuild, logged it, and left the connection acting as the deleted user until it disconnected by itself. A store that does not answer still changes nothing: an outage is not a verdict about the user. A rebuilt identity is also no longer installed over a login that landed on the connection while the store was being read. And the shell does not cache an app-serving answer it reached because authentication itself failed: an authentication outage used to make a logged-in caller anonymous for the next five minutes of app loads. These replace develop's live authority recheck (#3327), which this branch does not carry
- **nodes**: `agent_langchain` preserves finals followed by closed fenced examples and prose containing explicit code dictionaries, while still withholding unfenced pending calls. The code-dictionary exemption applies only to prose fallback; a code-shaped pending call followed by a final claim is retried as a call. `FINAL>>>` recognizes bare CR line starts; retry hints locate the actual envelope after a brace-containing preamble, and recovery preserves unpaired Unicode escapes as encodable text (#3367)
- **nodes**: `agent_langchain` reads standalone envelopes after brace-containing preambles, retries tool-call envelopes placed after `FINAL>>>`, and withholds a final followed by pending tool work. Retry hints no longer assume the model can see its previous reply; final recovery accepts fence labels containing digits or punctuation, and the marker accepts a bare carriage-return separator (#3367)
- **nodes**: `agent_langchain` retries a tool call cut off or broken after `FINAL>>>` instead of delivering it, retries a `final` whose content holds a non-finite number instead of delivering `Infinity`/`NaN`, and no longer lets a broken `final` between a final and a tool call hide the call (#3367)
- **nodes**: `agent_langchain` gave up on a final answer the model had not escaped or wrapped exactly right (a bare JSON object when asked for "JSON only", an unescaped `"` in the answer, a literal line break, prose with no envelope) and returned "The language model produced unparseable output after 3 attempts" as a normal answer, with no `stop_reason`. It now reads a reply with its own code, following `agent_deepagent` in two things: a `{"type":"final"}` envelope whose escaping is broken is recovered, and an answer after `FINAL>>>` is accepted. Each retry says what was wrong and how to send it. A run that still gets no tool call or answer in three attempts fails with `stop_reason: error`, and its error says what was wrong with the model's last reply. A `final` whose content is an object, an array, a number or a boolean is delivered as JSON and not as a Python `repr` (`null` is still an empty answer). The node's prompt did not change, and `agent_deepagent` is not touched (#3367)
- **vscode**: on Windows, a server or node archive that an antivirus scan holds for a moment right after its download no longer fails the engine install: the extension retries moving it into place, and a cleanup that fails no longer hides why a download failed (#3406)
- **store_weaviate**: Weaviate answers a cosine distance (0 for an identical vector, 2 for an opposite one) and the store scored it with the formula for a similarity, so an identical vector scored 0.5 and a worse match scored higher; with the default retrieval score of 0.7 the best matches were dropped and the poor ones kept. A score is now `1 - distance / 2`: 1.0 for an identical vector, 0.5 for an unrelated one. A pipeline that set its retrieval score around the old numbers needs it reviewed
- **tool_mcp_client**: a server that ends its `tools/list` with `nextCursor: ""` was asked for that empty cursor, got page one back and failed startup as a repeated listing. A page asked for with `""` that repeats page one's tools now ends the list, without the repeat. An empty `nextCursor` is still sent, since the MCP pagination spec makes it a valid cursor, so a server that serves a real page behind it is read in full. The pagination tests also run each transport once for wiring and once for its error type, instead of repeating the helper's cases per transport (#3146)
- **tool_tenki**: when Luxor resumed a paused sandbox only after the SDK's wait for it ran out, the node kept talking to the sandbox over the connection from before the pause, which can point at a host the sandbox has left. It now drops that connection, so the next call connects afresh, as it already did after a resume that finished in time
- **server**: factory lookups (monitors, endpoints, filters, tasks) called each object's constructor through a function pointer of another type (a derived interface's constructor called as the root interface's), which UBSan reports as `function-type-mismatch` in every engine process. Every interface that shares a factory registry now names its root (`FactoryRoot`), and stored constructors and lookups both use the root's type (#3369)
- **server**: `engtest` and `nodetest` handed Catch2 the program path in a string that was already freed, an ASan `heap-use-after-free` at start (#3369)
- **server**: the indexer's word DB memory pool freed memory from `new[]` with `delete`, an ASan `alloc-dealloc-mismatch` when the word DB closes (#3369)
- **nodes**: `llm_openai_api` sent `temperature: 0` with every request and had no setting for it, so models that run only at their own default (Claude Opus 4.7 and 4.8 and the Claude 5 models, OpenAI's `o3` and `gpt-6.2-sol`) and gateway deployments in front of them answered HTTP 400 and every call returned an LLM error. When an endpoint refuses a request because of its temperature, the node now sends it once more without one and, if that goes through, warns and leaves the temperature out of that model's requests for as long as the client remembers the model, whatever the model or deployment is called; one client serves every model a call names here, so another model through the same node keeps its temperature, and the client remembers the 16 models refused most recently (one dropped from that memory is sent its temperature once more, and remembered again if refused). The node also gets a Temperature setting (0 to 2, default 0), a parameter of the call like its model and token limits (#3363)
- **server**: a task the server stops reads `Stopped` with exit code 0 and no exit message on Linux and macOS too, as on Windows, instead of exit code 1, the engine's source location as its exit message and a dashboard `task_error`. The engine's `>EXIT`, `>ERR` and `>WRN` lines keep an empty text field (`>EXIT*Cancelled**Queue.hpp:61`), so an error without text no longer shows its place in the code as its message. A restart starts the run again from exit code 0, as a new task does, so a stop after a restart no longer reads no exit code, which the monitor app showed as `failed (null)` (#3246)
- **mcp**: every widget resource now carries its CSP on the `resources/read` content item, where MCP Apps hosts such as ChatGPT read it; the `resources/list` entry carries the same `_meta`. Before, only the dropper declared a CSP, only on the list entry, so a host that reads it from `resources/read` blocked the dropper's upload. The pipelines table and trace viewer declare an empty CSP, and the dropper's `connectDomains` holds the engine's origin and this MCP server's own, where it uploads, each as a bare origin (no path or user info). The new `MCP_UI_DOMAIN` setting is sent as ChatGPT's `openai/widgetDomain`, never as `ui.domain`, so other hosts keep their default sandbox origin. All three widgets now follow the host's light or dark theme with the full RocketRide token set, where the dropper and the pipelines table followed the system setting and the trace viewer kept light colors in dark mode, and they fit a phone-width chat column with 32 px buttons. Their loading, empty and error states each say what happened in one sentence, and a failed call shows its cause instead of raw JSON (#3298)
- **shell**: crawlers got the same empty shell document for every public page. A page can now name a pre-rendered `snapshot`, which crawlers get, rendered by a restricted template engine that escapes every value (#3137)
- **shell**: unknown public paths, `/terms` and trailing-slash twins such as `/pricing/` answered 401. Unknown paths now answer 404, with a not-found page (links home and to sign-in) for a browser or crawler; legacy and trailing-slash URLs answer 301, and `/` serves the shell if its page fails to render (#3136)
- **clients**: a data pipe's SSE callback (`onSSE` / `on_sse`) was looked up by the pipe slot, which the engine gives to the next request once a pipe closes, so an SSE event that left the engine just before the close could reach the callback of the next pipe opened on that slot. Both SDKs now dispatch by the event's `traceId`, the request tree, which is never reused (the TypeScript `_ssePipeCallbacks` map is keyed by `traceId`); a late event of a closed pipe reaches no callback, and the client's `onEvent` / `on_event` handler still receives it
- **clients**: `DeployHistoryEntry.action` (TypeScript and Python) names every action the server writes: `delete` on the pipe rails, and on the app rails the binding states `enabled`/`disabled`/`removed`, the review transitions `request`/`approved`/`rejected`/`withdrawn`/`failed` and the `reply` row. The union named the pipe-rail actions only, so TypeScript code could not compare `row.action` with `'reply'` without a cast
- **server**: a webhook body sent as `application/json` reached no component when the pipeline reads only the text lane, such as `webhook → question → agent`: with no `json` reader it fell through to the raw lane and was answered `200 OK` unread. JSON, XML, NDJSON and YAML bodies (and `application/*+json`, `application/*+xml`) now go to the text lane when a component reads text and none reads their own lane or raw (`tags`, e.g. parse); JSON still goes to the `json` lane when a component reads that, and `application/rocketride-question+json` never becomes text. A text-lane body of up to 8 MiB is now delivered as one text when the pipe closes, so a body that arrives in several chunks makes one question instead of several partial ones. A larger body is written as it arrives, as before, so memory stays bounded. A body that ends inside a character is still an error the client sees. Because a text body now reaches the pipeline when its pipe closes, the request's work runs inside `close()`: `pipe.cancel()` reaches the request for as long as that close runs (a cancel that lands while the text is being worked on makes the close fail with `TASK_CANCELLED`; once the pipeline has taken the whole text, a cancel no longer changes how the close answers), a request cancelled before its close takes no more data (a later write fails with `TASK_CANCELLED`, on the text lane too) and the text still held for it never reaches the pipeline, though text a body over 8 MiB already sent on is not undone, and the work is metered to the request like a write (#2880)
- **client-python, ai**: the engine no longer stalls on the first refused request after many new imports. The error reply's `trace` now reads only its caller's frame; `inspect.stack()` mapped every loaded module on the event loop, which took over 30 s on a busy CI runner (#2838)
- **ai**: validating a full pipeline that has no source (none given, none at the top level, none implied by a component with `mode: Source`) now returns a warning saying so, because starting it would be refused; passing a source when starting also works. The reply stays valid and the CLIs' exit code does not change
- **shell**: the checkout modal's button after a grant or hackathon code is redeemed said "Start building", RocketRide's own wording, inside every store app. A store app's checkout now names the app the user goes back to, for example "Continue to Judge Hack"; the pipeline builder keeps "Start building" (#3133)
- **mcp**: the `validate_pipeline`, `list_running_pipelines` and `deploy_remove` descriptions now say what the tools do: the provider catalog check and the single-component probe, the `status` text, and that removal unschedules without terminating running tasks (#2997)
- **ai**: a store or desktop app entry whose app declared no publisher still had an empty `publisher`, so the app store showed `DEVELOPER: Unknown`. Every entry now names the app id's namespace (`acme` for `acme.brandy`), which deploy and publish guarantee is the publishing organization's registered developer id (`rocketride` for the seeded platform apps and on OSS). A `publisher` declared in the manifest or the publish snapshot is not listed, so no app can name another publisher (#2977)
- **tool_mcp_client**: the MCP client read only the first page of `tools/list`, so a tool on a later page was never discovered and a refresh after a miss re-read page one. All three transports now follow `nextCursor` through one shared helper that forwards every cursor unchanged, bounded to 100 pages, 5000 entries and 60 seconds, with repeated cursors and tool names repeated on a later page refused; a refused or failed traversal keeps the previous catalog and raises a warning (the helper's own errors name the page; transport errors keep their own message) (#2999)
- **nodes, test**: a run that collected all of `nodes/test` installed nothing on first use: `tool_git/test_tools.py` left a stub `depends` and a `MagicMock` `engLib` in `sys.modules` for the rest of the session, so every later `depends()` / `load_depends()` call did nothing. On an engine without torch, `test_embedding_image.py` failed with `No module named 'torch'`, also when run with the command its docstring gives. The stubs are now in `sys.modules` only while `tool_git` loads. The `sys.modules` guard pins `depends` and `engLib` the way it pins numpy, so a test that leaves either replaced or removed fails; it now treats a module compiled into the interpreter, such as `engLib`, as real (#3097)
- **ai**: SQL that an LLM generates for `db_postgres`, `db_mysql`, `db_clickhouse` and `rocketride_sql` was only checked for its shape before it ran, so a `SELECT` could still write (`SELECT ... INTO`, `nextval`, `setval`), lock rows (`FOR UPDATE`) or run without limit (`pg_sleep`), and a `--` inside a string (`SELECT '--x' INTO OUTFILE ...`) hid the rest of the statement from the check. The generated query and its `EXPLAIN` now run on a connection the database keeps read-only, with a 60-second limit (a `READ ONLY` transaction and `statement_timeout` on PostgreSQL, a read-only session and `max_execution_time` on MySQL and MariaDB, `readonly=1` and `max_execution_time` on ClickHouse, as far as the user's settings profile lets it change them), and the session gets back its own settings before the connection is reused. On PostgreSQL the transaction and its time limit cover one statement, and a later statement of a multi-statement input could end the transaction (`COMMIT`) or lift the limit (`set_config()`), so the shape check now rejects multi-statement input. The shape check masks literals and comments under PostgreSQL rules (a name may hold `$` and any non-ASCII character, and `standard_conforming_strings` may be on or off) and under MySQL rules, and also rejects `INTO`, row locks, MySQL's executed comments and ClickHouse's `SETTINGS` clause; the READMEs say what a database role must still control (#2087)
- **tool_github**: reject zero App and installation IDs and malformed `defaultRepo` values at validation and pipeline start. Refreshing a rejected installation token no longer waits for another installation's token mint. GraphQL mutations are never replayed after an HTTP 200 error response, including a null result with exhausted quota, because that response does not establish that the write was refused before execution.
- **canvas**: preserve encrypted array settings, including `credentialMap`, when saving unrelated node changes. Saved entries have an explicit replacement action; opening their form no longer turns an opaque stored value into an empty array.
- **canvas**: send node validation through the SDK's `{ pipeline }` options object so saving a node reaches component validation instead of validating an empty pipeline.
- **nodes, test**: the pgvector search suite (`test_pgvector_search_live.py`) failed on pgvector 0.8.7. A search with the wrong number of dimensions fails in one of two pgvector checks, both SQLSTATE 22000: on 0.8.0 the distance check (`different vector dimensions 2 and 32`), on 0.8.7 the check against the column type (`expected 32 dimensions, not 2`), and the test accepted only the first. It now accepts both. The setup instructions in `test_rocketride_db_live.py` and `test_rocketride_vector_tools_live.py` name `pgvector/pgvector:0.8.0-pg16`, the image CI and `docker/docker-compose.yml` pin, instead of the floating `pg16` tag (#3020)
- **nodes, test**: a node test that left a stub `numpy` in `sys.modules` (`store_atlas`, and `store_qdrant` when `qdrant_client` is not installed) or dropped the real one (`test_elasticsearch_credentials.py`, which restored all of `sys.modules` with `patch.dict`) broke later tests in the same process: Chroma's check against the installed client was skipped, the pgvector search suite failed in setup, and `test_store_object_batches.py` got `cannot load module more than once per process`. Those tests now stub only what they need, for as long as they need it, and put back what was there. The `sys.modules` guard imports numpy once per session; a test that leaves it replaced or removed fails in teardown, and the real module is put back (#3019, #3025)
- **store_milvus**: with pymilvus 3 the node wrote nothing to Milvus: every write failed with `DataNotMatchException`, because the node handed pymilvus a `DocMetadata` object for the JSON `meta` field, and the pipeline then stopped with `Collection does not have control document, found 0`. The node now stores the metadata as a plain dict without its empty fields, as the Chroma and Elasticsearch nodes do, so a row reads back as a `Doc`. Plain reads (search, get, paths, count, render) now use the `Session` consistency level and see this process's own writes at once; under the collection's default `Bounded` level a read can miss what was written in the last 5 s, so a pipeline thread did not find the control row of a collection created a moment before, and a mark or read right after a write missed the new chunks. A `Session` read that comes right after this process's own write waits until Milvus can serve that write: up to about 0.3 s per write batch when batches arrive back to back, a few milliseconds when an embedding call sits between them. Reads that must also see other processes' writes use `Strong`, which waits about 0.4 s: the rows `markDeleted` and `markActive` change (with `Session`, a process that had not written to the collection could miss another process's new chunks and mark nothing), a control row a `Session` read did not find, and every read of a collection configured as `Strong`. A chunk whose metadata leaves out `isDeleted` is stored as live, so default reads find it. The `isTable`, `tableIds` and `permissions` filters now compare the stored bool and integers without quotes and match; keyword search looks for the question's text, not for the whole question object, and a `%` or `_` in that text matches only itself (text that ends with `%` can also match other characters in place of those, because Milvus cannot match an escaped `%` at the end of a pattern); a line break in a filter string (the question, a path, an object id) is written as an escape, so Milvus parses the filter instead of rejecting it; rendering a document no longer fails with `KeyError: 'chunkId'` (#3014)
- **web**: the uvicorn request log replaces credential-bearing values with `[redacted]`: the values of query parameters named like credentials, compared without case or separators so `api-key`, `API_KEY` and `apikey` are one name (`code`, `state`, `auth`, `authorization`, `bearer`, `jwt`, `key`, `password`, `secret`, `session`, `sig`, `signature`, `token`, `tokens`, the `api_key` and `access_token` families, and names ending in `token`, `secret`, `password` or `signature`), the token segment of `/task/fetch/{token}/{subpath}`, and the `user:password@` part of an absolute-form target. A filter on the `uvicorn.access` and `uvicorn.error` loggers rewrites the request target of uvicorn's request-line records, whatever its form, before any handler formats the line, and fails closed: any other record on those loggers has every URL-like word of its message and arguments redacted the same way. Method, the rest of the path, status and the WebSocket handshake lines stay, and request handling does not change. Servers built on `WebServer` get the filter. The deprecated `rocketride-mcp-sse` launcher starts uvicorn itself and does not (#2998)
- **ocr**: the in-process device budget (#3015) counted a table engine loaded lazily, on the first table page, as memory the text calls already inside had taken, so until the GPU next sat idle it saw that much more room than there was. docTR's 160 MB fit in the 512 MB margin; larger weights would not, and under steady load the GPU may not sit idle again during the task. The table engine now loads through `loading_model`, which counts the loaded model's own tensors and adds them to the base of their GPU's budget when the load ends; what the text calls take or free meanwhile stays theirs. A budget with no call inside when a load starts takes its base then; no budget measures it again while a model loads, so until the load ends the part loaded so far counts as the calls' progress. For docTR it counts 157.5 of the 159.5 MB its load allocates (a tensor over 1 MiB can get up to 1 MiB more from the allocator) in a walk of 1-3 ms; calls do not wait for the load (#3064)
- **nodes**: an object written to Pinecone, Milvus, Weaviate, PostgreSQL or RocketRide Vector in several batches kept only the last batch, with no error: those stores deleted every object of every batch before inserting it, and `embedding_transformer` hands an object over every 64 chunks, so a 153-chunk document stored 25. They now delete an object's stored chunks only when the batch holds its chunk 0, as Chroma, Qdrant, Elasticsearch, Astra and Atlas already did; a later batch adds to the object. The documents lane warns when an object's chunk 0 arrives after its other chunks, because that batch deletes them (#1986)
- **ai**: when a SQL node answered a question with a generated query that passed `EXPLAIN` but failed when it ran, it wrote the text `None` to its text and answers lanes. It now reports `Query execution failed` there, as an error (`{"error": ...}` on the answers lane), the same text the `get_data` tool returns; the database's own message is in the log. On ClickHouse such a failure escaped as a driver exception and is now caught the same way, an LLM reply with neither a query nor an answer is reported too, and every failure while handling a question now reaches those lanes or, when neither is wired, fails the question instead of only being logged. Only messages the node writes reach the caller, on the lanes or in the raised error; any other failure of the node, including an `error` the LLM puts in its own reply, shows as `Failed to answer the question`, with the cause in the log. An error that a downstream node raises while the node writes to a lane still reaches the caller as that node reported it. The `get_sql` and `get_data` tools report such an LLM error with the same fixed text (#1925)
- **ai**: text sent to a pipeline in pieces failed with `'utf-8' codec can't decode byte ...: unexpected end of data` whenever a piece ended inside a multi-byte character, because the text lane decoded every write on its own. A webhook body arrives in stream chunks cut at any byte and the SDKs upload files in chunks, so non-ASCII text failed at random. The text lane now carries an incomplete character over to the next write; a byte that can never be UTF-8 still fails the write, and a body that ends inside a character fails at close (#2458)
- **audio_transcribe**: with `--modelserver` the node transcribed one stream at a time: every worker thread queued on a task-wide `threading.Lock` held across the Whisper round trip (16.9 s of lock wait per 0.78 s call with 32 meetings in flight), so the model server never saw concurrent requests. The guard now comes from `make_device_lock()`: a no-op with the model server, the same lock for in-process inference, where `WhisperLoader`'s per-model lock protects the model as well (#2905)
- **ai**: a failed OCR inference, such as CUDA out of memory, came back as an empty page: the EasyOCR, docTR, Surya and TrOCR loaders set `error` on a failed image, but the wrappers never requested that field, so the OCR node passed the document with no text and the table path found no tables. The wrappers now request `error` and raise `RuntimeError` when it is set, so the document fails with the cause and the table path logs it; this works in-process and with any model server already deployed, which returns the field as it is. The Surya loader set one batch failure on every image of the batch, which in a model server holds other tasks' images; it now reads each image alone after a failed batch, so a failure stays with its own image (on a model server once it runs this version) (#2906)
- **ai**: on a model server with several GPUs docTR ran on GPU 0 whatever GPU the server had allocated to it, because `DocTRLoader.load` placed the predictor with `.cuda()`, which takes the current device. It now moves the predictor to the device it chose, as the TrOCR and EasyOCR loaders do. In-process the OCR node loads docTR on `cuda:0`, which did not change (#3063)
- **detect, depth_estimate, detect_segment, background_removal, pose_estimation, face_detection**: a frame the node could not decode, run inference on or write out, for example on CUDA out of memory or a failed model-server request, was dropped with only a warning in the log, so the image or video completed with that frame's detections, depth map, masks, cutout or poses missing and no error. The node now raises an error that names the cause, so the image, or the whole video the frame came from, fails with it, in-process and with `--modelserver`; the task goes on with the next object. Output already written is not withdrawn, such as the detections JSON when only the annotated image fails, or other frames of the same video (#3173)
- **twelvelabs**: the node buffered an entire video in a Python list before submitting it, so a large upload held the whole file in memory at once. Incoming chunks now stream straight to a `mkstemp` temp file on `BEGIN`/`WRITE`, and the file is submitted and deleted on `END`; a displaced stream (a second `BEGIN` with no prior `END`) and a document that reaches `closing()` without ever getting an `END` both release their temp file too (#2564)
- **tool_github**: `file_get` returned an empty `content` without a word for files over 1 MB, the Contents API's limit, so an agent verifying code read missing evidence as an empty file. It now reads such files through the Git blob API by the SHA the metadata named (GitHub serves blobs up to 100 MB), up to a new `max_bytes` input (default 1 MiB, the Contents API's own boundary, so a larger file is reported, not downloaded, until the call raises it; refused from the metadata before any download); when GitHub cannot serve the content, for a file over 100 MB or a blob read that fails, or when such a file is binary (a NUL byte in its first 8000 bytes), `content` is `null` and `message` says why and what to do instead (#2464)
- **ai, nodes**: task and vector-store errors give a short cause and recovery action; detailed SDK, pipeline-lane and agent-tool guidance moved to `docs/agents/skills/rocketride-debugging-pipelines/ERROR_TABLE.md`, with the previous wording of each message. A run request whose pipeline is missing, empty or not an object is refused with one message on both the launch and execute paths, instead of an AttributeError, a TypeError or a no-source report for an empty `{}` (#2476, #2465)
- **anonymize**: a GLiNER prediction that failed for one chunk or label batch, such as CUDA out of memory or a model-server error, was logged at debug level and skipped, so the node passed the document on as a success with that chunk's entities left unredacted, or with the original text when every chunk failed. A failed prediction now fails the document with the cause and the node emits no text for it; the rest of the batch and the task continue, in-process and with `--modelserver`. A prediction that succeeds and finds no entities still passes the text through unchanged. When handling classifier input fails, the node no longer emits the text it was holding when the object closes (#3172)
- **ai**: a document batch missing an embedding vector or model name failed with `object of type 'NoneType' has no len()`, or created the collection and wrote its setup record with no model name before being refused; it is now refused before anything is created or written, on an existing collection too, and a semantic question without a vector is refused before the store driver is called (#2476)
- **agent_langchain, agent_deepagent**: each tool's input schema reached the model three times per step (pasted into the description, as the generated argument schema, and as the original schema); it is now sent once, the original when available. LlamaIndex keeps the schema in the description, which is the only schema it has (#2995)
- **ai**: a pipe deploy (`rrext_deploy add`, the default kind) cannot carry a build status of its own: the pipe door drops a caller-supplied `metadata.build`, which only the server's build lifecycle may set. `entitled_version_dirs` and `open_version_dirs` read only the registry rows of the kind they are asked for, so a row of another kind under the same name never serves as that kind. A pipe cannot be registered under an app id here by construction: its registry name is derived from the deploying organization's own developer id, the id it sends is one dot-free segment, and a name has one kind per organization (#2989)
- **ai**: deploying or publishing an app from an organization with no developer id told the user to run `rrext_app developer_register`, a subcommand `rrext_app` rejects (registration lives on `rrext_deploy_app`). The error now names the ways that work: the Deploy tab in the App Builder, `rocketride app developer register <id>` (npm CLI) or `client.registerDeveloper(id)` (Python: `client.register_developer(id)`), and says that only an org admin can register, once and permanently. Running a pipeline or a deployment for such an organization is refused with the same message (#2471)
- **summarization**: a pipeline with the node validated and then failed on the first document with `No module named 'langchain_text_splitters'`, unless another node had already installed that package. The node imports the splitter, but its requirements listed only `langchain`, and langchain 1.x no longer installs it. The node now requires `langchain-text-splitters>=1.1.3` instead of `langchain`, which it never imported (#3071)
- **llm_anthropic**: the node no longer offers a `claude-haiku-latest` profile. Anthropic publishes no such model id and answered every request with `404 not_found_error`, so a pipeline on that profile never answered. A model sync had taken the name from OpenRouter, and the sync tool now excludes it. A saved pipeline that still names the profile fails with `Profile claude-haiku-latest is not defined in llm_anthropic` until it picks another profile, such as `claude-haiku-4-5` (#3074)
- **mcp**: on a self-hosted engine with neither `RR_MCP_ENGINE_URI` nor `MCP_RESOURCE_IDENTIFIER` set, MCP tool calls were sent, with the caller's key, to RocketRide Cloud (`wss://api.rocketride.ai`) because that address is the built-in identifier default, and upload links named RocketRide Cloud for the same reason. Both now name this engine: `127.0.0.1:<port>` for a `0.0.0.0` or unset bind, `[::1]:<port>` for `::`, `<bind address>:<port>` for a bind to one specific IP address, and `127.0.0.1:<port>` (with a warning) for a bind host that is a name; tool calls connect over `ws://` and upload links use `http://`. The file-drop page and widget addresses follow the engine address. The engine logs one warning when an address is such a default, and a remotely reachable engine should set `MCP_RESOURCE_IDENTIFIER`; `RR_MCP_ENGINE_URI` moves the engine address alone, and upload links then still name this engine with a warning. With `MCP_RESOURCE_IDENTIFIER` set, both behave as before. The refusal of a non-`rr_` credential on a public bind without `MCP_EXPECTED_AUDIENCE` now names that setting and the `rr_` prefix rule (#3198)
- **mcp**: `initialize` reports the engine version in `serverInfo.version` instead of `0.0.0`; when the engine cannot report one, the fallback `0.0.0` is logged at debug level
- **ai**: on the Linux engine, an OCR task that loaded docTR (the default table engine, and the text engine of the `doctr` profile) died when matplotlib was installed, as the `face_detection` and `detect` nodes install it: docTR imported its optional drawing helpers, their `import matplotlib.pyplot` aborted the process with `libc++abi: terminating`, and every later file of the task got `Connection closed`. docTR now loads with those helpers marked absent, a case docTR already handles; OCR never draws, so the results do not change. The cause, a GCC-built extension served by the engine's own C++ runtime, remains for other extensions (#3067)
- **account**: an environment name stored under the plain `ROCKETRIDE_` prefix before the name rule (for example `ROCKETRIDE_MY KEY`) could not be deleted, and any write that sent it back with its mask was refused, so no one could clear it through the API. The name rule now applies only to a name given a new value; any stored `ROCKETRIDE_*` name can be kept or deleted. A write that names one variable in both `env` and `delete` is refused instead of deleting it. The request is parsed and checked in one place, `ai.account.base.env_changes`, that both servers use (#3251)
- **parse**: a task whose chain had `parse` could not finish its end while a request that outlived the pipeline still had an object open in the node: the Tika thread either waited for the rest of the object's data or parsed the object again and then waited for the next one, so the end of the node did not return. The node now stops its Tika thread at the end in both cases, and a slow node further down no longer holds that end up. An object whose data the end cuts short, or that is opened after the end, now fails instead of finishing as if it were complete; text already sent on before the cut stays sent. Which error it gets depends on where the call is: a write or an open after the end is refused with `InvalidCommand` before it reaches the node, since an instance lives one binding and the ended one is on no pipe; the node's own `Cancelled` is for a call still inside the binding, and reaches the client only together with #3323 (#3343)
- **server**: a task whose engine exits during the start, for example on a `--log.file` in a folder that does not exist, no longer stays starting. A start that waits for the task now fails at once with the task's exit message instead of after 300 s with "Task stuck in state 2", a launch no longer leaves the task starting, and the next start of the pipeline no longer fails with "Pipeline is already running" (#3370)
- **tool_tenki**: a pipeline whose **Allowed outbound domains** or private repositories' URL prefix (`allow_domains`, `git_auth_url`) named an IP address, in any form (`10.0.0.5`, `127.1`, `0x7f000001`), started and its sandbox then reached nothing, since the egress filter matches hostnames only. It now stops at startup with an error that says so; an allowlist with both an IP address and an entry Luxor refuses names both in one error (#2950)
- **client-python, client-typescript**: the sign-in payload and every pushed account update carry each app entry whole. The engine's `AccountInfo.apps` validates its entries against the Python SDK's `AppManifestEntry`, and pydantic drops a key that TypedDict does not declare, both when the model is built and when it is serialized. `mode`, `shells`, `rung`, `publisher`, `readme` and `requiredPermissions` were not declared, nor an agent tile's `tagline`, `tags`, `links` and `defaultSource`, so they never reached a client; the shell's subscription banner, which reads an app's `mode` from `getAccountInfo().apps`, never showed. Both SDK types now declare every key the server puts on an entry (`shells` may be null, meaning every shell; `mode` is `free`, `paywall` or `subscription`, absent meaning free), the TypeScript type as optional members
- **server**: a start of a source that runs by itself (its service declares `sourceKind` `scan` or `listener`, or no kind) counts as started when its run completed cleanly before it was seen running. A scan of a small folder, started by `use()`, a run-now or a scheduled fire, finished before the first check and was reported as a failed start (`Task has already completed`) although it succeeded. A request source that completes before it could take data still answers `TASK_COMPLETED`, a request sent to a run that already ended still does, and a run that failed reports its own failure
- **ai**: a data request (open, write or close of a pipe) that reaches a task while it is shutting down is refused with the code `TASK_STOPPED` instead of a bare runtime error. The message is unchanged and the error is still a `RuntimeError`, so a caller that matches the old text keeps working

## [3.6.0] - 2026-11-04

### Added
- **typescript**: add `SignupProperties`, `PkceCredential` and `normalizeSignupProperties` for optional validated signup attribution resolved immediately before PKCE authentication; credentials without context retain their existing bytes (#2890).
- **shell**: freeze additive API v8 with consent-gated `signupProperties` in `startOAuth` and `shell:loginRequest`, kept only in the PKCE credential and out of native telemetry facts; recheck privacy signals, consent and expiry after redirects and before authentication (#2890).
- **typescript**: `SignupProperties` gains the optional `consent_state: 'undecided'`, which marks a cookieless context from a visitor who has not chosen on the consent banner; `normalizeSignupProperties` accepts no other state, and `consent_version` stays 1, so consumers check `consent_state` before treating a context as consented (#2978).
- **shell**: carry an undecided visitor's cookieless signup context in the OAuth `state` as a `{ v: 1, signup }` envelope: nothing in site storage, readable and unsigned, kept in browser history and the identity provider's request logs. It is rechecked when built, on the callback and before authentication, and dropped once the visitor accepts or rejects, or sends DNT/GPC (#2978).
- **nodes**: the vector-store tools gain `soft_delete` and `restore` on all nine store nodes (`rocketride_vector`, `store_astra`, `store_atlas`, `store_chroma`, `store_milvus`, `store_pinecone`, `store_postgres`, `store_qdrant`, `store_weaviate`): they move documents to the trash and back over the drivers' existing soft-delete support, are offered beside `upsert` and `delete` only while writes through tools are allowed, and report `matched_chunks` where the store counts the rows it marks (the two Postgres stores and Chroma). `rocketride_vector` and `store_postgres` also offer `list_documents` (one entry per document with its parent path and chunk count, paged and ordered by object ID, active documents or the trash) and report `document_count` in `stats`; both come from an optional driver capability (`DocumentStoreBase.listDocuments`, `countDocuments`, `supports_document_listing`) any other driver can adopt (#2587)
- **shell, TypeScript client**: the shell reports sign-in starts and completions as product-telemetry facts for the active app to forward to its own analytics: `shell:telemetry` (`{ event, props, ts, id }`, typed as `TelemetryFact` in `rocketride/app-sdk`) carries `auth:complete` (`is_new`, `waitlisted`, `duration_ms`) live, and `connectionManager.drainTelemetry()` hands over, once, the facts held while no app listened (up to 32, for 30 minutes, in the tab's sessionStorage), `auth:start` always among them since the OAuth redirect follows it at once. `shell:loginRequest` gains `auto`, set by the shell's own auth gate, and `ConnectResult` gains `isNewUser`: true or false when the account provider knows whether the sign-in created the account, null when it does not. On the waitlist screen the shell runs the home app's `./telemetry` entry once per page load (#2858)
- **nodes**: `rocketride_vector` can expose its store to agents and apps as tools (agents call `<node id>.search`, apps call `client.tool` with the tool name and the node id): `search`, `objdir`, `get` and `stats` when the new "Expose as tools" setting is on, `upsert` and `delete` only when "Allow writes through tools" is on as well. Both are off by default, since the table lives in the team's managed database. The node now sits on the shared store base classes instead of a copy of their lane code (#2587)
- **builder**: keep test server output, show it when tests fail (#2630)
- **builder, server, nodes**: standalone c++ node build (#2644)
- **client-typescript**: share app scaffold logic between the CLI and the VS Code extension (#2849)
- **nodes**: add tool_masky node for Masky AI avatars (#2731)
- **shell**: serve the Cookie Policy and the Marketplace Publisher Terms as public legal pages (#2900)
- **shell, client**: switch or leave organizations; invites pre-select the org's development team (#2871)

### Changed
- **nodes**: on all nine vector-store nodes, `get` answers an object ID the store does not hold, or one in the trash, with `{"success": false, "error": ...}` instead of an empty page; `upsert` numbers the chunks sent for one object ID in the order given instead of storing them all as chunk 0, and rejects an explicit `chunkId` that repeats within a call; `upsert`, `delete`, `soft_delete`, `restore` and `get` refuse the reserved object ID `schema` (the store's control row); `delete` echoes the distinct IDs it was given and counts them in `deleted_count`; `stats` carries `document_count`, null where the store cannot count documents. On the two Postgres stores `objdir` pages count parent paths rather than documents, so a page holds `limit` entries while more follow, and lists a document whatever chunk IDs it has (#2587, #2668)
- **nodes**: clarification of the 3.5.0 entry, which named `rocketride_vector` only: the vector-store tool limits apply to every store node on the shared base, the nine named above (`get` returns at most 100 chunks per call, `objdir` at most 1000 paths, pagination values must be integers), and `StoreGlobalBase` reads the `expose_tools` and `allow_write` config keys on every one of them; only `rocketride_vector` declares them as settings, the other eight default both on (#2668)
- **nodes**: add tool_tenki - disposable Tenki Sandbox Linux VM for agents: run commands and code, edit files, work in git repositories, private ones through Tenki secret policies (#2302)
- **account**: environment secrets are write-only: not readable through the account API (pipelines still receive them). Breaking: `account.get_env` / `getEnv` returns each stored `ROCKETRIDE_*` name mapped to a mask, never its value; the SDKs export the mask as `CONST_ENV_MASK`. `set_env` / `setEnv` merges instead of replacing the scope: a value sets, `None`/`null` deletes, the mask keeps the stored value; the SDKs send it as `update_env`, which a server without it refuses rather than wiping the names it was not sent. An older VS Code extension keeps working, but it sends no deletions: a row deleted in its editor stays stored (rocketride-ai/rocketride-saas#827)

### Fixed
- **response**: a result key that the result object already uses broke the response node. With `laneName: result_types` the result's `result_types` map came back as the lane's list, or `.append` on the map raised `AttributeError`; and `name`, `path`, `metadata`, `objectId`, `error` or `status` silently replaced the lane's data. The node now refuses to start with one of these keys and names them; validating the configuration warns (#2438)
- **nodes**: `rocketride_vector` and PostgreSQL vector stores share a search base that continues HNSW scans past soft-deleted and metadata-excluded neighbours on pgvector 0.8+, using transaction-local settings. Searches with no qualifying matches retry exactly so hidden active documents remain searchable; nonempty results stay approximate and avoid a full scan merely to fill the requested limit. Older pgvector versions also retry underfilled results. Unindexed tables avoid the redundant retry. Exact retries can be expensive on large tables. PostgreSQL store connections serialize operations and use explicit transactions for chunk replacement and iterative searches, releasing them after success or failure.
- **parse**: RAR4 and RAR5 archives extracted nothing since #2440, silently and on every platform: the move of the Tika code into the parse node left `RarSevenZipParser` behind in the unbuilt `packages/tika`, so `ConfigBuilder` replaced Tika's RAR parser with a class that was not on the classpath. The class now lives in the parse node library, the swap checks that the class resolves before it removes Tika's own parser, and a RAR5 archive yields its member text again (#2678)
- **parse**: parse tasks that started together, or while another parse task was running, broke each other's 7-Zip-JBinding: every task rewrote the shared native library in `<data>/cache` in place (16.02-2.01 never matches its own hash), so on Windows the later tasks lost RAR support silently and on Linux a running task could crash with SIGBUS or SIGSEGV. The parse node now extracts the library itself, reuses a complete copy and publishes a new one only by an atomic rename (#2790)
- **profiler**: the call tree repeated a function's callees under every path that reached it, and the Profiler app's table summed the repeats (2–3× on shared callees). A function's copies now split its callee totals and add up to them, the all-threads tree is built over every thread at once, so work spread thinly over a pool is not pruned away, and `rrext_cprofile_report_tree` returns `functions`, the exact per-function totals the table shows (#2786)
- **nodes**: `parse` extracts images, audio and video, embedded in documents or as standalone files, only when something is connected to that lane (the optional Aspose PDF parser still extracts images itself and only skips sending them), and reuses its Tika configuration for embedded objects instead of rebuilding it per object; with the stock Tika PDF parser, PDFs drawn as thousands of inline images parse in about a second on text pipelines instead of minutes, and pipelines that consume the images get the same images several times faster on image-heavy documents (#2745).
- **anonymize**: with `--modelserver` the node sent GLiNER one request at a time: every chunk worker queued on a recognizer-wide `threading.Lock` around `predict_entities`, held across the model-server round trip, so a document's ~70 windows and the documents in flight beside it were served strictly one after another (91 % of a parse → anonymize → NER → embed pipeline's node time under load). The guard now comes from `make_device_lock()` as in the vision nodes: a no-op with the model server, the same lock for in-process inference (#2862)
- **nodes**: vector-store trash operations preserve Qdrant metadata and update every matching Weaviate chunk (a Weaviate update that does not persist now fails the operation instead of looping); on Qdrant they set only the nested flag (`set_payload` with `key='meta'`), which needs a Qdrant server of 1.8 or newer. `objdir` excludes soft-deleted documents on Atlas, Chroma, Milvus, Pinecone and Weaviate, and now returns paths on Chroma and Weaviate: Chroma filtered on a `chunk` key the store never writes, so it returned nothing, and given a parent it sent a two-field `where` (with the parent JSON-encoded) that the client rejects; Weaviate subscripted a `DocMetadata` and failed. On Qdrant `objdir` applies `offset` (the scroll offset is a point-ID cursor, so every offset returned the first page) and, like `get`, lists a document whose `isDeleted` flag is missing; Chroma `stats` counts with the server's count instead of reading every record ID (#2587)
- **nodes**: Astra directory listing uses the supported SDK cursor, groups active chunk-zero headers before paging, and orders paths consistently; collection counts pass the required SDK bound and report the server's estimate once the exact-count ceiling is passed (#2587).
- **ai**: Whisper no longer falls silently back to the CPU on a GPU host: the requirements pin `ctranslate2>=4.8,<5` so a stale engine cache cannot keep the 4.7.x build the GPU probe refuses, the probe runs a real transcription on the GPU in a child process before the model is declared GPU-ready, and a fallback is logged at error level with its cause and stamped as `device_fallback` in the model metadata. The first GPU load in a process runs the `tiny` model once when its weights are local (fetched beforehand when the hub is reachable, waiting at most 30 seconds), which adds a few seconds; without them the probe stops at the storage-view check, as before, and the GPU is still used; a probe that runs out of GPU memory is reported and not cached, except that in model-server mode a second out-of-memory result after the storage-view check caches that successful check (#2498)
- **ocr**: with `--modelserver` the OCR node sent one image at a time: every worker thread queued on a node-wide `threading.Lock` around the reader, so the model server never had concurrent OCR requests to batch. The guard now comes from `make_device_lock()` as in the other vision nodes: a no-op with the model server (+53% to +63% documents per second on `document-processor.pipe`), the same lock for in-process inference (#2820)
- **embedding_video**: with `--modelserver` the node embedded one frame at a time across every video in the task: each frame's CLIP/ViT call was wrapped in a task-wide `threading.Lock` held across the model-server round trip. The guard now comes from `make_device_lock()` as in the other vision nodes: a no-op with the model server, the same lock for in-process inference; a single video's frames are still embedded in order (#2863)
- **profiler**: the SDK docs promised a `RuntimeError` for an active or missing session, which comes back as `{'status': 'error'}`, and `ROCKETRIDE_CLI.md` advised `--min-pct 0` on short runs; the docstrings, JSDoc and agent docs now give the real outcomes and the CLI's no-data exit codes (#2876)
- **ai**: a bare port in `--modelserver` (`--modelserver=5590`) is normalized to `localhost:5590`, the model server on the engine's own loopback; the Python client read the digits as a hostname and connected to `ws://5590:5565/models`. A model server on the Docker host still needs an address such as `host.docker.internal:5590`; remapping for Docker tasks is tracked in #2593 (#2679)
- **nodes**: the `objdir` tool of `store_postgres` and `rocketride_vector` no longer lists the store's internal `schema` control row (it appeared as a `None` key) or soft-deleted documents (#2587)
- **ai**: hosted engines never install or import torch, model server or not (#2682)
- **ai**: say the provider may reject an output limit above the model's, not will (#2692)
- **builder**: run a bracket's teardown when a step inside it fails (#2777)
- **cli**: close or continue the browser tab after login (#2852)
- **config**: ignore editor name metadata in typo warnings (#2959)
- **docs**: fix the footer Instagram link and add TikTok (#2860)
- **engine**: intern Python error locations so stored errors stay valid (#2797)
- **mcp**: require exp, iat and iss on /mcp tokens explicitly (#2796)
- **nodes**: c++ node build deps (#2779)
- **server**: Linux crash dumps work on hosts that set `fs.suid_dumpable=2` (#2865)
- **shell**: keep /marketplace and /build-publish-earn out of sitemap.xml and llms.txt until they relaunch (#2953)
- **sql-ui**: discover RocketRide SQL nodes as connections (#2686)
- **task**: refuse a pipe to an org that is out of credit (#2641)
- **task**: load placeholder values at each start instead of keeping them (#2794)
- **task**: a start that fails inside a restart ends the run as stopped (#2834)
- **vscode**: preserve pipeline files and IDs in the sidebar watcher (#2615)

### Maintenance

- 2 chore, 1 refactor and 1 CI commit are omitted from the list above. #2674, #2688, #2690, #2695, #2713, #2714 and #2720 shipped in 3.5.0 as stage copies and are listed there.

## [3.5.0] - 2026-10-16

### Added
- **docker**: releases publish `rocketride-node`, an image that runs one pipeline task (engine-base plus a warmed wheel cache), and `rocketride-engine-base`; both cosign-signed, the node image checked before signing and never tagged `latest`.
- **cli**: `rocketride profile` subcommand (Python + TS) — profile the server process or a pipeline (#2382)
- **nodes**: add discord — Discord Bot source node over the Gateway; routes messages and image/audio/video/document attachments to the text/image/audio/video/tags lanes and posts the pipeline's first answer back as a reply, channel message, or thread (with thread naming); guild/channel/mention/bot gates, chunked replies (optionally numbered), mention allowlists, text-attachment decoding and attachment merge, and reaction/no_reply/outbound events (#1503)
- **nodes**: discord support behaviours, each opt-in — thread history as context, escalation pause with a team mention alias (which also limits role pings to the final answer and one per user per hour), acknowledgement and feedback reactions, reply sanitizing with non-answer retries, a pipeline timeout, and startup backfill; engine and provider errors are never posted as answers (on by default), and generic error-shaped openings such as `Error:` are suppressed only with reply sanitizing on (#2547)
- **nodes**: discord event capture, opt-in — writes every event the node handles (question, reply, no_reply, reaction) to a PostgreSQL table through a database node connected to the source, deduplicated per event and off the answering path, so a slow or unreachable database never delays a reply; `outbound`, `no_reply` and `reaction` rows need `emitOutbound`, `emitNoReply` and `emitReactions` on (#2548)
- **account**: `AccountBase.authorize_db_target` default for single-tenant editions (#2614)
- **ai**: let Anthropic cache the unchanging start of an agent's prompt (#2525)
- **ai, appdev**: show whether an app is actually serving in App Builder (#2580)
- **datacore**: cloud DB nodes choose org, team or user; task start authorizes every database (#2626)
- **log**: list every run log of a source in one call (#2583)
- **nodes**: gate heavy-model tests on hardware (`requiresHardware`) (#2314)
- **nodes**: let Claude on Bedrock cache the unchanging start of an agent's prompt (#2569)
- **server**: c++ node infrastructure (#2423)
- **server, nodes**: c++ hash node (#2435)
- **server, nodes**: c++ parse node (#2440)
- **server, nodes**: c++ indexer node (#2478)
- **server, nodes**: c++ objstore node (#2489)
- **server, nodes**: c++ azure node (#2490)
- **server, nodes**: c++ microsoft nodes (#2491)
- **server, nodes**: c++ overlay nodes (#2537)
- **server, nodes**: drop the c++ classify filter (#2481)
- **shell**: serve the legal and superfans pages as public deep links (#2643)
- **tool_github**: GitHub App installation-token auth (#2611)
- **tool_http_request**: config-level auth with pinned whitelist and default headers (#2495) (#2575)
- **tools**: sync model lists for the vision, GMI Cloud and Nebius nodes (#2317)
- **web**: compression, cached shell assets and security headers, so the engine needs no CDN (#2419)

### Changed
- **docker**: the engine image is built FROM a shared `engine-base` and runs as uid 1000 (was a system user, uid 999). An existing `/opt/data` volume has to be handed over once: `docker run --rm -v rocketride-data:/opt/data alpine chown -R 1000:1000 /opt/data`. The engine now refuses to start, naming that command, when its data directory is not writable.

### Fixed
- **ai**: the shared embedding factory imports providers from the shipped `nodes` package (#2587).
- **nodes**: PostgreSQL vector stores accept document metadata fields outside the SQL schema and roll back failed chunk replacements, preserving existing documents (#2587).
- **account**: apply requiredPermissions to the versioned bundle route (#2401) (#2406)
- **agent_rocketride**: show whole tool results and send instructions once (#2517)
- **agent_rocketride**: never lose gathered work; record why a run stopped (#2519)
- **agent_rocketride**: show the model its own calls; add an enforced check tool (#2520)
- **agent_rocketride**: enforce the tool time limit; keep run state per run (#2521)
- **agent_rocketride**: check the shape of every plan before acting on it (#2568)
- **ai**: give the task subprocess an env allowlist instead of a copy of the engine env (#2410)
- **ai**: hosted engines refuse nosaas nodes and stdio MCP before launch (#2412)
- **ai**: make engine and task processes non-dumpable on hosted engines (#2414)
- **ai**: resolve pipeline placeholders from saved secrets only (#2424)
- **ai**: read JSON replies wrapped in prose; fail fast on an empty JSON reply (#2522)
- **ai**: keep the task's control token out of agent answers (#2524)
- **ai**: fail requests waiting on a task data channel when it closes (#2628)
- **ai**: `close_all()` waits for an in-flight sweep before returning (#2638)
- **ai, nodes**: guard AGE 1.5.0 MERGE+SET and empty-list IN gaps (#2514)
- **ai, nodes**: make the llm connection optional on SQL nodes (#2563)
- **ai, nodes**: roll back an over-limit graph_neo4j execute and bind params (#2610)
- **ai, nodes, client**: bind `$params` on the graph execute path (#2515)
- **appdev**: keep failed builds out of the App Builder preview (#2508)
- **cli**: upload finds files through Windows paths again (#2350)
- **client-python**: work with opentelemetry-exporter-otlp-proto-http 1.45 (#2426)
- **client-python**: keep the indentation inside prompt instruction blocks (#2523)
- **client-python**: run OTEL gRPC-missing tests on any install state (#2622)
- **docker**: stop counting a failed torch plan as "no torch" (#2653)
- **docs**: run docs:validate under the engine's Python (#2384)
- **nodes**: embedding length sorted batching (#2197)
- **nodes**: give the synced Kimi profiles the endpoint the driver needs (#2451)
- **nodes**: report a missing GMI Cloud endpoint while the node is configured (#2452)
- **nodes**: let Bedrock chats run without the transformers package (#2527)
- **nodes**: count Bedrock cached tokens once with langchain-aws 1.9 (#2651)
- **nodes, ai**: stop loading and installing torch in nodes that never use it (#2448)
- **nodes, ai**: let a custom model's output limit be set in its settings (#2528)
- **nodex**: internal objstore/aws source node (#2666)
- **server**: report Crashpad dumps at crash time on Linux (#2429)
- **server**: rocketlib requirements (#2442)
- **server**: allow one second of clock slack in `file::Timestamps` (#2624)
- **shell**: 404 on missing /shell/static/* assets instead of SPA HTML (#2225)
- **shell**: cap the app bundle browser cache at one hour (#2411)
- **shell**: end the dev-preview hold and name unresolvable apps (#2460) (#2506)
- **task**: report a missing cloud database instead of ROCKETRIDE_CLIENT_ID (#2578)
- **tools**: stamp reasoning for models stored under a prefixed ID (#2447)
- **tools**: ignore OpenRouter routing variants during discovery (#2480)
- **server**: claim the GNU C++ runtime at engine startup, so a task that runs `parse` and then a node importing torch no longer crashes (#2720)
- **nodes**: langchain-text-splitters 1.1.3, so General Text stops loading torch (#2674)
- **agent_rocketride**: log the wait for timed-out calls as a warning (#2714)
- **ai, nodes**: cut remaining ClickHouse echoes, keep other dialects' error text whole, fix ClickHouse session docs (#2713)
- **agent**: report the stop reason when a run fails early or its answer is refused (#2688)
- **ai, nodes**: name the missing variable when a key is an unfilled placeholder (#2690)
- **pipediff**: harden numbers, nesting, and Markdown reports (#2695)

### Maintenance

- 8 docs, 6 chore, 2 CI and 2 revert commits are omitted from the list above. #2518 and #2526 were reverted (#2565, #2566) and re-landed as #2568 and #2569, which are listed.

## [3.4.0] - 2026-09-22

<!-- Everything below ships in the next release. There is deliberately no
     [3.4.0] section here: that release was cut on `stage` (#1654) and then
     cancelled, so no 3.4.0 was ever published. Its notes are folded in
     below rather than left under a version header that would claim a
     release that does not exist. -->

### Added
- **ai**: every subprocess exposes /task/data via a shared web server (#912)
- **analytics**: shared, transport-agnostic telemetry core (loose report + app) (#1523)
- **anonymize**: configurable entity types + token redaction style (#1447)
- **chat-widget**: embeddable, brandable chat widget — web component + script-tag bubble (#1586)
- **ci**: migrate Discord notifier workflows to forum channels (tags + auto-archive) (#1510)
- **ci**: on-demand + monthly multi-OS compile/test matrix (#1537)
- **ci**: keep Discord forum tags live (re-apply on state/label change via bot) (#1722)
- **cli**: rocketride validate subcommand (Python + TS) + validate-pipes composite action (#1573)
- **client-python**: `rocketride diff` — semantic `.pipe` diff + pipe-diff composite action (#1607)
- **client-python**: `rocketride otel` — OpenTelemetry bridge over the ingester protocol (#1612)
- **database**: Sequelize ORM over pipes + server-side DB transactions (#1467)
- **deploy-2**: teams-as-environments deploy, owner-scoped task identity, push-driven surfaces (#1764)
- **events-ui**: real-time DAP event monitor micro-frontend (#1484)
- **explorer**: File Explorer app with rich media viewers, Monaco editor, hex viewer, and Open with… menu (#1356)
- **llm**: virtualize provider interface behind a normalized Adapter (#1683)
- **n8n-nodes**: add n8n-nodes-rocketride community node package (#1255)
- **nodes**: add answer_documents node to bridge answers into documents (#1506)
- **nodes**: add authoritative_overlay SEC period-scoped cross-check guard (#1430)
- **nodes**: add chunker — sentence-boundary and tiktoken-based text chunking with configurable overlap and per-chunk character offsets; recursive character splitting stays with the General Text (`preprocessor_langchain`) node (#897)
- **nodes**: add cognee node (#1501)
- **nodes**: add context_optimizer node — fits questions into the model context window by token budget (#1489)
- **nodes**: add currency_convert_explicit node (#1497)
- **nodes**: add extract_facts node — document-context + cell-by-cell reader + validator (#1426) (#1545)
- **nodes**: add n8n workflow-automation node (#1231)
- **nodes**: add tool_oura Oura Ring connector (#1625)
- **nodes**: add tool_slack — Slack agent-tool node (post messages, list channels, read history) (#1575)
- **nodes**: tool_filesystem pipeline-sink lanes (#1651)
- **nodes**: tool_google_workspace — shared Google client + gmail, sheets, docs, calendar, drive services (#1570)
- **nodes**: add Guild.ai tool node (#1689)
- **nodes**: add tool_pipedrive CRM tool node (#1687)
- **nodes**: add db_firestore — Google Cloud Firestore Native-mode document get/set (#1511, #1515)
- **nodes**: add tool_gcs — Google Cloud Storage list and download tool (#1512, #1515)
- **nodes**: add tool_vertex_search — Vertex AI Vector Search nearest-neighbor tool (#1513, #1515)
- **nodes**: add LaserData memory tool node (tool_laserdata_memory) (#1760)
- **nodes**: add a FalkorDB URL connection profile to graph_falkordb (#1786)
- **nodes**: add schema_validate node (#1520)
- **nodes**: add normalize_facts node (#1518)
- **nodes**: add tool_notion — Notion agent-tool node (search, read pages/database rows, create/update content) (#2141)
- **nodes**: add search_hybrid — BM25 + vector RRF post-retrieval re-ranker (#899)
- **nodes, ai**: add graph base class; make FalkorDB a real graph node (#1584)
- **nodes, server**: migrate neo4j onto the graph base class (#1611)
- **nodes,ai**: RocketRide cloud DB nodes — sql, vector, graph (#1713)
- **nodes,vscode**: add Gmail tool node + Google user-OAuth broker (RR-1055, RR-1142) (#1334)
- **run-logging**: task-event continuum, DVR sessions, permanent trace identity (#1661)
- **server**: replace Breakpad with Crashpad crash reporting (#1476) (#1524)
- **server, nodes**: add json lane (#1297)
- **shared-ui**: pipeline TTL settings — toolbar cog + modal, VS Code support (RR-309) (#1521)
- **status**: server-computed run report card, pipe-idle analytics, and DVR transport rework (#1678)
- **storage**: joined filesystem, in-store authorization, task-file identity, and rocketlib.getTask (#1686)
- **test-ui**: stress/chaos testing app for RocketRide backend (#1462)
- **ui**: Tabulator DataGrid + record-panel standard, unified usePrefs, shell-api v1 freeze (#1632)
- **ui**: UI consistency program: unify all apps on shared archetypes, components, and a versioned shell contract (#1540)
- add HydraDB database node (db_hydradb) (#1499)
- media stream descriptors + end-to-end source provenance (#1525)

### Fixed
- **nodes**: harden HTTP Request SSRF guardrails for URL credentials and hostname-safe whitelist boundaries; regexes now match canonical URL starts and fail closed on unsupported or ambiguous authority syntax, so unrestricted authority and search-style patterns may require migration (#2060)
- **agent**: optional require_tool_call runtime fabrication guard (#1490)
- **ai**: install test deps via depends() so engine constraints apply (#1466) (#1471)
- **ai**: migrate GPU import guard to find_spec/exec_module (Python 3.12+) (#1460)
- **ai**: stop Surya `languages` from splitting model identity (#1749)
- **ai**: keep GLiNER inference params out of model identity (#1750)
- **ai**: send Whisper `language` per request instead of at load (#1751)
- **auth**: register /auth/vscode/google outside standardEndpoints gate (#1543)
- **auth**: log why has_permission denies instead of swallowing silently (#1670)
- **build**: compare content, not mtime, when sync file sizes match (#1477) (#1567)
- **build**: linux build improvement (#1473)
- **build**: make Breakpad symbol generation non-fatal (#1595) (#1596)
- **check-externals**: disable NLTK's CWE-427 import guard for the import checks (#1783)
- **chroma**: validate server version and surface silent index failures (#1494)
- **ci**: read full marker body in Discord issue/PR notifiers (#1530)
- **client**: make connection lifecycle generation-safe (#1668)
- **depends**: pin bootstrap tools and pydantic to stop downgrade churn (#1536)
- **deps**: restore a resolvable onnxruntime pin — 1.20.1 is gone from PyPI (#1725)
- **docs**: normalize Discord invite links to a single code (#1746)
- **docs**: unblock docs deploys broken by tool_google_workspace's docs/ variant dir (#1757)
- **endpoints**: unique stable per-pipe endpoint URLs ({host}/{type}/{project_id}/{source}) (#1557)
- **explorer-ui**: correct hex viewer virtual scrolling for large files (#1633)
- **llm_anthropic**: disable extended thinking at the node as an interim stop-gap (#1681)
- **nodes**: accept documents input lane in extract_data (#1504)
- **nodes**: friendlier chroma port + splitter-profile config (RR-1416) (#1496)
- **nodes**: handle Windows MAX_PATH in Python output nodes (#1546)
- **nodes**: reclassify FalkorDB as database, not store (classType) (#1580)
- **nodes**: render Prompt node instructions as multi-line textarea (#1516) (#1564)
- **nodes**: simplify n8n configuration UX (#1588)
- **nodes**: warn that parse/llamaparse are not provenance-preserving (RR-1406) (#1507)
- **nodes**: ocr tests (#1807)
- **nodes**: gate currency_convert_explicit on isJson() (#1744)
- **nodes, test**: scope core-module stubs so they don't leak across tests (#1642)
- **ocr**: reader stringified the image bytearray instead of decoding it (#1796)
- **ocr**: route node diagnostics to the engine log instead of discarding them (#1799)
- **ocr**: documents lane called a non-callable reader and dropped its text (#1801)
- **server**: bind Python instance.closing() to cb_closing (#1667)
- **server**: dispatch pipeline lifecycle in topological order, including control sub-pipelines (#1669)
- **server**: simplify pipeline config validation (#1791)
- **shared-ui**: persist Google OAuth tokens to node config and stop authType flip (#1548)
- **shared-ui,dropper-ui**: render media lanes as players instead of dumping base64 into the trace webview (#1619)
- **shared-ui,vscode**: key OAuth tier scopes by node provider for least privilege (#1579)
- **shell-ui**: define REACT_APP_OAUTH_ROOT_URL (ReferenceError: process is not defined) (#1486)
- **shell-ui**: route all auth entries to the Zitadel login page (register via its built-in link) (#1556)
- **shell-ui**: surface dashboard fetch failures instead of loading forever (#1673)
- **shell-ui**: distinguish network from auth failures and surface both in a recovery banner (#1553)
- **storage**: version the /task/fetch claim so pre-upgrade tokens cannot be reinterpreted (#1770)
- **tool_mcp_client**: normalize zero-argument tool schemas for reasoning-model agents (#1491)
- **vscode**: auto-populate .env with resolved engine URI/key on connect (#1492)
- **vscode**: group Deep Agent Subagent under AGENT in node picker (#1505) (#1517)
- **vscode**: repoint dead example links to awesome-rocketride (#1422) (#1448)
- **vscode**: wire native file dialog for embedded-app Browse button (#1011) (#1235)
- **weaviate**: pin grpcio-health-checking<1.80 to match protobuf runtime (#1472)
- bind engine to explicit 127.0.0.1 instead of the ambiguous localhost name (#1649)

### Changed
- **nodes**: rename vector stores to store_* and graph-first db to graph_* (#1636)
- **nodes**: unify vector stores on a shared StoreBase (#1663)

### Documentation
- **readme**: add RocketRide Cloud links and section (#1444)
- **readme**: revamp landing README with Cloud + On-Prem sections (#1528)
- agent/crawler readiness — robots.txt, sitemap lastmod, ship the LLM surface (#1616)

### Internal
- **lockfile**: use RELEASE_BOT_* App secrets (rocketride-server naming) (#1587)
- **models**: sync LLM model lists (#987)
- **nodes**: classify FalkorDB as store (classType ["store","tool"]) (#1474)
- **os-matrix**: fix the container env so the distro matrix actually runs (#1603)
- universal node-deps constraints lockfile (CI-built, committed) (#1368)

<!-- ── folded in from the cancelled 3.4.0 cut on `stage` (#1654) ── -->

### Added

- #429 Add Exa search node and working sample pipeline [FRONTIER TOWER HACKATHON]
- **agent** — Crewai orchestrator
- **agent** — Extract task engine and cmd_data from feat/base-ui
- **agent_deepagent** — Concurrent subagent fan-out via async LangGraph
- **agent_llamaindex** — Single-agent node using LlamaIndex ReAct loop
- **aparavi** — AQL node, multi-tab chat app, auth page removal, reconnect fix
- **audio_tts** — Add Kokoro-only Text To Speech node (RR-411)
- **billing** — Promo codes — SDK methods, CheckoutModal promo box, host wiring (#1475)
- **billing-3** — Billing, validation, shell infra, and SDK sync
- **billing-4** — Profiler visualizations, waitlist gate, subscribe CTA, canvas edge refactor
- **billing-6** — Admin app support, build tooling, profiler security
- **build** — Fedora / RHEL-family (dnf) build-from-source support
- **build** — Upgrade to Rsbuild v2, Module Federation v2, Rslib v0.22
- **check-externals** — CI framework to detect 3rd-party Python interface drift
- **checkout** — Round monthly-equivalent price up to whole dollars
- **ci** — Experimental-release workflow for non-develop builds
- **cloud_tts** — OpenAI + ElevenLabs cloud TTS on a shared engine (RR-411)
- **dap** — Add BillingCommands mixin — stub for rrext_account_billing
- **database** — Add QuestionType.DIALECT for engine discovery
- **database** — Add QuestionType.EXECUTE for direct SQL/Cypher execution
- **depends** — Add load_depends() helper
- **deploy** — Deployment infrastructure
- **discord** — Add live CI check status and PR state tracking to embed
- **docs** — Add and update documentation for each node
- **docs** — Co-located, build-integrated documentation site
- **docs** — Docs-site star caching & UX robustness (RR-1218)
- **engine** — Add docker-compose and healthcheck for local development
- **engine** — Add Kubernetes Helm chart for production deployment
- **engine** — Load workspace-local nodes via --node_path
- **engine** — Support for experimental capability
- **llm** — Add GMI Cloud LLM connector
- **llm** — Stream model reasoning over the 'thinking' SSE lane
- **llm_minimax** — Add MiniMax M3 model profile
- **mcp** — Add MCP Resources and Prompts to RocketRide MCP server
- **node** — Add ClickHouse database node (db_postgres clone)
- **node** — Add llm_nebius as a branded preset of llm_openai_api
- **node** — Add Mem0 long-term memory tool
- **node** — Add Supabase as a branded preset of db_postgres
- **node** — Add tool_tavily web-search agent tool
- **nodes** — Add anomaly detection node for pipeline output monitoring
- **nodes** — Add ArangoDB db_arango node
- **nodes** — Add Baidu Qianfan ERNIE LLM node
- **nodes** — Add Cohere Rerank pipeline node
- **nodes** — Add DeepL translate + write tool node (tool_deepl)
- **nodes** — Add Exa semantic web search node for real-time data enrichment
- **nodes** — Add GitHub tool
- **nodes** — Add guardrails node for AI safety with input/output validation
- **nodes** — Add Kimi (Moonshot) LLM node + model-sync registration
- **nodes** — Add Landing.ai ADE document-extraction nodes (Parse + Extract)
- **nodes** — Add persistent cross-session memory node with Redis and in-memory backends
- **nodes** — Add self-contained Git tool node (#654)
- **nodes** — Add shared Google access/scope resolver (RR-1054)
- **nodes** — Add Telegram Bot source node
- **nodes** — Add tool interface for vector DB operations
- **nodes** — Add v0 by Vercel tool node for UI generation
- **nodes** — Add video embedding node for semantic search and RAG pipelines
- **nodes** — Config - add deprecation pathway for deprecated profiles
- **nodes** — Emit profile token limits in generated tables, fix Anthropic drift (RR-1220)
- **nodes** — Improve Milvus vector DB node — address all TODOs
- **nodes** — New node - openai compatible
- **nodes** — Parallelize nodes:test with pytest-xdist
- **nodes, ai** — Add graph base class; make FalkorDB a real graph node
- **phase3** — Capabilities probe, shared connection UI, settings overhaul
- **profiler** — Replace cProfile with yappi, snakeviz-style UI
- **registerApp** — Pass requiredPermissions array through to apps.json
- **shared-ui** — Chat module
- **shared-ui** — Replace MUI with plain CSS/HTML, add runtime theme system with light/dark JSON tokens
- **shell** — Branded waitlist button, loading screen, OAuth-loop guard
- **shell-ui** — Apply saved theme on init to prevent tan loading flash
- **store** — Handle-based streaming I/O for file store
- **sync** — Stamp capabilities.reasoning from OpenRouter
- **task** — Scheduled pipeline deployments (deploy v2)
- **tool** — Add DAP tool subcommand for direct @tool_function invocation
- **tool_apify** — Expose Apify Actors as an agent tool
- **tool_daytona** — Run agent code in an isolated Daytona cloud sandbox
- **tool_falkordb** — Query FalkorDB graphs with Cypher as an agent tool
- **tools** — Add automated LLM model sync tool and update provider profiles
- **tools** — Replace tool declarations @tool_function decorators on IInstanceBase
- **ui** — Unify sidebar footer, add engine progress log
- **vision** — 7-node suite — RF-DETR, Mask2Former, DA-V2, BlazeFace + more
- **vscode** — Add Parameters tab to set pipeline trace level
- **vscode** — Change play button to show actionable text instead of current state
- **vscode** — ETag-based conditional requests for GitHub releases API
- **vscode** — Improve stop button feedback in Pipeline Observability screen
- **vscode,engine** — Add server monitor
- Add Bland AI voice call tool node
- Add MiniMax LLM node
- Filesystem Tool
- Pipeline tool
- Save button in canvas toolbar with dirty-state tracking
- Shared-ui migration, ProjectView architecture, agent framework overhaul
- Tool subcommand API, Qdrant fixes, chat provider flexibility

### Fixed

- **agent** — CrewAI reliability — stop, trace, config shape (RR-1363)
- **ai** — Cap matplotlib<3.11 — 3.11.0 ft2font aborts model server on detection load
- **ai** — Install test deps via depends() so engine constraints apply
- **ai** — Map server RR_* env vars to ROCKETRIDE_* for sys.admin pipelines
- **ai** — Preserve parallel tool-call identity in transcript replay
- **ai** — Return generic auth errors, log exception details server-side
- **ai** — Stub matplotlib.pyplot before rfdetr import (ft2font aborts engine)
- **audio** — Force docopt/num2words to wheels for Windows engine install (#1358)
- **autoinstall** — Align clang to distro default — unblocks repo-wide Ubuntu CI
- **autoinstall** — Detect root + cover libc++ runtime in compiler-unix.sh
- **autoinstall** — Make gnupg apt install non-interactive
- **billing/shell** — Resilient event bus + plan-aware checkout/upgrade UI
- **build** — Add missing libuuid vcpkg config template
- **build** — Fail the build when Linux dependency install fails
- **build** — Gate server:compile-tests on persisted download state
- **build** — Include shell-ui and apps.json in release packages, fix restart token
- **build** — Make Breakpad symbol generation non-fatal
- **build** — Make cc/c++ symlinking idempotent and fail gracefully without sudo
- **build** — Restore cmake >= 3.19 version gate
- **builder** — Prevent deadlock when conditional skips a dedup branch
- **canvas** — Forward drag events through CreateNodePanel backdrop
- **canvas** — Improve QuickAdd popup label copy
- **canvas** — Pipeline render-loop fix + sidebar logo home nav
- **checkout** — Carry validated promo into preselected-plan checkout (#1604)
- **checkout** — Open plan CTA links externally in the VS Code extension
- **chroma** — Exclude soft-deleted documents from default searches
- **ci** — Add build passthrough for docs-only PRs
- **ci** — Add id-token: write to nightly docker job to unblock prereleases
- **ci** — Add id-token: write to release docker job (preemptive fix)
- **ci** — Allow Nightly workflow_dispatch from stage and main
- **ci** — Block shell injection in _build.yaml via env-var indirection
- **ci** — Drop artifact retention to 1 day to fit in 0.5 GB storage cap
- **ci** — Grant nightly workflow workflows:write to publish prereleases
- **ci** — Match GraphQL github-actions author login in marker search
- **ci** — Pin all actions to immutable commit hash
- **ci** — Pin cryptography at build + UV_LINK_MODE=copy to stop Windows nodes:test _rust.pyd lock
- **ci** — Prevent duplicate Discord posts on discussion edits
- **ci** — Push release/prerelease tags via WORKFLOW_PAT (repo+workflow scope)
- **ci** — Scope nightly.yaml writes to per-job permissions
- **ci** — Stop Discord discussions notifier from posting blank bot comments
- **ci** — Stop Discord notifier from posting blank bot comments
- **ci** — Use literal ROCKETRIDE_APIKEY in Test step instead of secret
- **ci/cd, nodes** — Full tests
- **cli** — Catch ValueError from json5.loads, not non-existent json5.JSONError (#1379)
- **cli** — Implement signal handlers for graceful shutdown (RR-655)
- **client-python** — Bound truncate_filename for small widths (#1385)
- **client-python** — Break drain cycle causing RecursionError on disconnect
- **client-python** — Clean pending DAP request on send failure
- **client-python** — Remove token='*' from restart command
- **client-ts** — Preserve user-specified port in normalizeUri
- **clients** — Pipe errors (Python + TS), SSE rollback, getTaskStatus timeout
- **connection** — Handle missing hostname in URI parsing
- **core** — _message_tasks set is accessed from multiple async contexts without a lock
- **crewai** — Patch async compatibility issues for CrewAI 1.14.x hierarchical crews
- **dap** — Don't let an oversized subprocess stdout line kill the pipeline task
- **database** — Bound Neo4j EXECUTE rows, parse allow_execute strictly
- **database** — Gate EXECUTE path, bound results, validate SDK inputs
- **deepagent** — Avoid transformers dependency for token counting
- **depends** — Bootstrap setuptools alongside wheel
- **depends,whisper** — Unicode encoding + whisper GPU probe in server mode
- **deps** — Restore libc fields in pnpm-lock.yaml
- **deps** — Update pnpm-lock.yaml for lucide-react dependency
- **discord-discussions** — Normalize webhook base, at-most-once POST
- **docker** — Provision /opt/data and use /version for healthcheck
- **docs** — Documenation update
- **docs** — Trigger workflow on README.md changes to keep llms.txt current
- **docs** — Update source connector docs
- **easyocr** — Unwrap DataParallel to prevent SIGABRT under concurrent load
- **engine** — Forward --node_path to task subprocess so workspace-local nodes load
- **engine** — In-process clients connect to wrong port when engine binds to OS-assigned port
- **engine** — Pass uv --excludes relative to cwd so spaced install paths resolve
- **engine** — Pass uv -c constraints relative to cwd so spaced install paths resolve
- **engine** — Progress sidecar for depends.py, remove dry-run, exclude crewai-cli
- **git** — Lefthook sequential
- **guardrails** — Reject '|' in email TLD char class
- **home-ui** — SaaS pipeline export, host-slot sidebar refactor & shell/canvas polish
- **icons** — Add auto-currentcolor theming and fix node icon assets
- **icons** — Preserve original colors for Baidu Qianfan node icon
- **llm** — Clear correct _chat reference in endGlobal across all LLM nodes
- **llm_anthropic** — Drop temperature, removed on Opus 4.7+
- **llm_ollama** — Auto-configure reasoning models (temperature + reasoning_effort)
- **milvus** — Apply retrieval_score_threshold filter in searchSemantic (#642)
- **mixins** — Error handling for missing pipeline configuration files
- **nodes** — Add input validation/sanitization to LLM chat drivers
- **nodes** — Add rate limiting to tool_http_request node
- **nodes** — Agent keyword search returns nothing (RR-1363)
- **nodes** — Bootstrap deps in agent_rocketride and drop transformers from llm_anthropic
- **nodes** — Correct GMI Cloud Gemini model IDs (#996)
- **nodes** — Enforce LF for .md files and harden doc generator on Windows
- **nodes** — Improve error handling in remote node execution
- **nodes** — Openai - add latest openai models
- **nodes** — Reclassify FalkorDB as database, not store (classType) [stage]
- **nodes** — Remove caption + face_detection nodes ahead of release
- **nodes** — Remove deprecated gemini models
- **nodes** — Remove llm_vertex, fix llm_gemini key handling, migrate vision nodes to LLMBase
- **nodes** — Remove redundant full-res image encode/decode round-trips
- **nodes** — User-configured interval ignored in frame grabber
- **ocr** — Support img2table 2.0 OCRInstance API rewrite
- **profiler-ui** — Rehydrate report on mount so split panes keep the chart
- **qdrant** — Correct score-space mismatch and isDeleted filter
- **release** — Drop orphaned TWINE_USERNAME/PASSWORD lines inside MCP PyPI run block
- **release** — Durable CHANGELOG-sourced GitHub Release notes
- **rocketlib** — Satisfy ruff D204/Q000 in __init__.pyi stub
- **scripts** — Guard state.js dot-paths against prototype pollution
- **scripts** — Resolve undefined BUILD_ROOT and DIST_DIR in licenses.js
- **scripts** — Skip pytest tasks when target dir has no test files
- **sdk** — Align CreditBalance type with backend camelCase wire shape
- **security** — Expand sensitive field redaction patterns in VS Code logger
- **security** — Explicit branch check on nightly workflow_run trigger
- **security** — Prevent arbitrary module injection via /use endpoint (RCE)
- **security** — Prevent filter expression injection in Milvus vector store
- **security** — Require authentication for profiler endpoints and escape HTML output
- **security** — Restrict environment variable expansion in pipeline configs
- **security** — Switch SQL safety check from blacklist to whitelist approach
- **security** — Use pathlib.is_relative_to for path traversal checks
- **security** — Use secure temporary file creation in task engine
- **shared-ui** — Explorer empty-state create + annotation double-click editor
- **shared-ui** — Use named React hook imports in Account panels
- **shell-ui** — Clear pending app on abandoned OAuth back-nav
- **shell-ui** — Force prompt=login on web sign-in so users can switch accounts
- **shell-ui** — Logout flow + guest overlays, monitor branding
- **shell-ui** — Only show Aparavi AQL Settings in sidebar when the AQL app is installed
- **shell-ui** — Scope app settings to installed apps; keep global Settings always visible
- **shell-ui** — Surface MF app load failures instead of hanging on "Loading..."
- **sidebar** — Wire docs link to browser and update announcements
- **store/azure** — Allow wildcard (*) in the Azure blob endpoint
- **store/services** — Respect explicit default in combo field provider resolution
- **task** — Use singular `organization` in pk_/tk_ account info
- **template** — Route RAG chat query through embedding before vector store
- **test** — Fix parallel test server isolation — remove shared ctx.port fallback
- **test** — Resolve flaky timeouts and hanging in concurrent pipeline tests
- **test** — Skip HF-downloading embedding nodes in default CI lane (#1120)
- **test,build** — Unblock test-full pipelines + saas overlay consolidation
- **test/mocks** — Resolve Python truthiness and isinstance traps
- **tests** — Make test_tool_v0 mock import-order independent
- **text-output** — Correct text output handling
- **tika** — Extract media from standalone files and large archives
- **tool_git** — Eliminate pytest-xdist race in path-traversal tests
- **tool_http_request** — Insert path-param values literally (#1369)
- **ui** — Address PR #1191 CodeRabbit review comments
- **ui** — Fix icons and coloring for bland, gmi, and trash bin
- **ui** — Resolve dark mode icon and edge visibility in flow builder (…
- **vision** — Optimize the vision suite — downscale-for-inference, fast PNG, GPU onnxruntime
- **vscode** — Add osx python path for Python-EaaS debugger
- **vscode** — Add Product Hunt badge as PNG — marketplace rejects SVGs
- **vscode** — Allow GitHub raw host in webview CSP so announcements load
- **vscode** — Bake dedicated NATIVE Zitadel app client_id for cloud login (#89)
- **vscode** — Bake production server URL and Stripe key into the VSIX
- **vscode** — Loop-strip HTML tags in firstSentence to handle nesting
- **vscode** — Project editor missing status events and stale serverHost
- **vscode** — Realign view:ready handshake — chat webview blank screen
- **vscode** — Register canvas-played pipelines in sidebar menu
- **vscode** — Remove Product Hunt SVG badge from VS Code README — marketplace rejects SVGs
- **vscode** — Sidebar polish, env variables, autocomplete, and startup fixes
- **weaviate** — Pin grpcio-health-checking<1.80 to match protobuf runtime
- **whisper** — Add version guard to GPU probe for ctranslate2 4.7.x + CUDA 12.8
- **whisper** — Bound version guard to < 4.8 + guard explicit CUDA devices
- **workflows** — Add retry/backoff to Discord webhook calls
- Address CodeRabbit review - score assignment and first-chunk aliasing
- Address PR #1148 CodeRabbit review comments
- Address PR #1149 CodeRabbit review comments
- Align client-python requires-python with monorepo target (py310)
- Guard against falsy-value traps in psycopg2, chromadb, weaviate mocks
- LLM providers small clean-up
- MF stability, ModelClient SDK refactor, settings UX, billing, and UI polish
- Normalize_tool_input function receives list of params to drop
- Replace mutable default arguments with None
- SDK connect error callback type
- Use chunk reference in _processFullTables to resolve chunkId scoping bug

### Changed

- **ai.common** — Consolidate node helpers; drop dead code
- **database** — Hoist max_execute_rows default to a single constant per module
- **database** — Reference DEFAULT_MAX_EXECUTE_ROWS in get_data limits
- **engine, nodes** — Extract duplicate helper from tool nodes
- **icons** — Move SVGs to node dirs, auto-tint monochromes
- **nodes** — Ruff format llm_vision_gemini + llm_vision_openai
- **objstore** — Paginate S3 scan and share a cached scanner client
- **tools** — Nest `sync_models` under `tools/sync_models/`
- **vscode** — Restructure engine management with ioControl pattern
- Migrate llm providers to ai.common.LLMBase

### Maintenance

- 65 chore, 23 docs, 12 CI, 3 test and 55 uncategorised commits are omitted from the list above.


### Added

- **`tool_gohighlevel` node**: exposes the GoHighLevel (LeadConnector) v2 REST API to agents as 101 tools across 18 groups (contacts, notes, tasks, opportunities, pipelines, conversations, messages, message sending, calendars, appointments, custom fields, custom values, tags, businesses, locations, users), plus a generic `request` escape hatch. Authenticates with a sub-account Private Integration Token, publishes a 71-tool default group set that keeps outbound message sending opt-in, and can hide every write tool in read-only mode (#1676)
- **`tool_pipedrive` node**: exposes the Pipedrive CRM REST API v1 to agents — deals, persons, organizations, activities, pipelines, stages, notes, leads, products, fields, files, users, roles, permission sets, teams, goals, filters, webhooks, subscriptions, mail threads, call logs and projects. 256 tools across 24 resource groups, plus a generic `request` tool that reaches any remaining v1 endpoint through the same auth, rate-limit and read-only layer. Because the full surface is larger than an LLM can choose between reliably, `pipedrive.toolGroups` controls which groups are published (default: the eight core CRM groups, 108 tools; `all` publishes everything). Supports personal API tokens and OAuth bearer tokens, company-domain base URLs, offset and cursor pagination, custom fields via an `extra` passthrough, and read-only mode (#1675)

## [3.3.0] - 2026-06-08

### ⚠ Breaking Changes: Client SDKs (`rocketride` / `rocketride-python`)

These changes affect code that imports and calls the Python or TypeScript client SDKs directly. The old `connect()` / `disconnect()` signatures are preserved as backward-compatible wrappers, but callers should migrate to the new layered API.

#### Connection API (both SDKs)

| Before (1.0.x) | After (1.1.0) | Notes |
|---|---|---|
| `connect(auth?, uri?, timeout?)` → `void` | `connect(credential?, { uri?, timeout? })` → `ConnectResult` | Now returns full user identity (userId, organizations, apps, teams). The `auth` param is renamed `credential` to reflect that it accepts API keys, Zitadel access tokens, and `rr_*` user tokens. Old positional `auth`/`uri` kwargs still accepted but deprecated. |
| `disconnect()` → `void` | `disconnect()` → `void` | Signature unchanged; internally calls `logout()` + `detach()`. |
| *(not available)* | `attach(uri?)` → `void` | Opens the WebSocket **without** authenticating. Required for public/unauthenticated operations like catalog browsing. |
| *(not available)* | `login(credential?)` → `ConnectResult` | Sends the DAP `auth` command over an attached transport. Supports credential rotation (auto-logout if credential differs). |
| *(not available)* | `logout()` → `void` | Sends new `deauth` DAP command, reverts the connection to unauthenticated without closing the socket. |
| *(not available)* | `detach()` → `void` | Tears down the WebSocket and cancels the reconnect engine. |
| `isConnected()` | `isConnected()` *(unchanged)* | Returns `true` only when both attached **and** authenticated. |
| *(not available)* | `isAttached()` | `true` when the WebSocket is open, regardless of auth state. |
| *(not available)* | `isAuthenticated()` | `true` when the auth handshake has succeeded on the current connection. |

**Reconnection engine rewritten**: the old flag soup (`_manualDisconnect`, `_authRejected`, `_didNotifyConnected`) is replaced by a `_desiredState` model (`'detached'` | `'attached'` | `'authenticated'`). Linear backoff (250ms increments, 15s cap) replaces exponential backoff, reconnection now **never gives up**. `maxRetryTime` is accepted for backward compatibility but **ignored**.

#### Python-specific breaking changes

- **`async with` context manager removed**: `__aenter__` / `__aexit__` are deleted. Replace `async with RocketRideClient(...) as client:` with explicit `await client.connect()` / `await client.disconnect()` in a try/finally.
- **`connect()` now returns `ConnectResult`**: previously returned `None`. Callers that did `await client.connect()` without capturing the result are unaffected; callers that typed the return as `None` will need to update.
- **`use()` no longer substitutes `${ROCKETRIDE_*}` client-side**: the raw pipeline is sent to the server, which handles all variable resolution via `get_merged_env()`. If you were relying on client-side `.env` interpolation, variables must now be set server-side (via the Variables page or `client.account.set_env()`).
- **Event type renames**: `EVENT_STATUS_UPDATE` → `EVENT_STATUS`; `EVENT_TASK` → split into `TASK_EVENT`, `TASK_EVENT_FLOW`, `TASK_EVENT_RUNNING`, `TASK_EVENT_BEGIN`, `TASK_EVENT_END`, `TASK_EVENT_RESTART`. Code that imports the old names will get `ImportError`.
- **`auth` credential removed from transport layer**: `TransportWebSocket` no longer stores or exposes `auth`. Auth is exclusively managed by the `ConnectionMixin` / `RocketRideClient` layer.

#### TypeScript-specific breaking changes

- **`connect()` signature changed**: old: `connect(options?: number | { uri?, auth?, timeout? })` → `void`. New: `connect(credential?, options?: { uri?, timeout? })` → `Promise<ConnectResult>`. The `auth` property inside options is removed; pass the credential as the first argument. The numeric-only shorthand `connect(5000)` is removed.
- **`DataPipe` errors changed from `Error` to `PipeException`**: `open()`, `write()`, and `close()` now throw `PipeException` (extends `Error`) instead of plain `Error` when the server reports a failure. Callers catching `Error` are still compatible; callers matching on error message strings may need to update. `PipeException` carries the full DAP response body.
- **`setConnectionParams()` removed**: use `login(credential, { uri })` or call `attach(newUri)` + `login()` instead.
- **Project store methods removed**: `saveProject()`, `getProject()`, `deleteProject()`, `getAllProjects()` are deleted. Use the new filesystem API: `fsOpen()`, `fsRead()`, `fsWrite()`, `fsClose()`, `fsDelete()`, `fsListDir()`, `fsMkdir()`, `fsRmdir()`, `fsStat()`, `fsRename()`, `fsReadString()`, `fsWriteString()`, `fsReadJson()`, `fsWriteJson()`.
- **`validate()` return type changed**: previously returned `Record<string, unknown>`. Now returns `ValidationResult` (typed interface with `valid`, `errors`, `warnings` fields).
- **`getServices()` return type changed**: previously returned `Record<string, unknown>`. Now returns `ServicesResponse` (typed interface).

#### Both SDKs: new exception types

- **`PipeException`** (Python: subclass of `RuntimeError`; TypeScript: subclass of `Error`): thrown by `DataPipe.open()`, `.write()`, `.close()` when the server reports failure. Carries the full DAP response including `message`, `body`, and error code. Replaces generic `RuntimeError` / `Error`.
- **`ConnectionException`** (TypeScript): thrown on transport-level failures.

### Added

#### New Nodes
- **Exa Search**: semantic web search node integrating with the Exa API (exa.ai) for real-time data enrichment in pipelines. Agents invoke the tool to search the web and retrieve structured results including titles, URLs, text content, relevance scores, and published dates. Includes configurable `numResults` with min/max validation, retry exception sanitization to prevent API key leakage, and defensive boolean config parsing (#386, #509)
- **Bland AI**: voice call tool node for AI-driven phone calls via the Bland AI platform (#521)
- **OpenAI Compatible**: generic LLM node supporting any OpenAI-compatible API endpoint, allowing connection to self-hosted or third-party inference servers that follow the OpenAI chat completions API (#518)
- **GMI Cloud**: LLM connector for GMI Cloud inference platform (api.gmi-serving.com) hosting 100+ models on H100/H200 GPUs. Two tiers: shared (always-on, key-only: DeepSeek, GPT, Claude, Gemini) and deploy-on-demand (endpoint URL + key: Llama 4, Qwen3). Custom profile for arbitrary model/endpoint combinations (#540)
- **Guardrails**: AI safety node with comprehensive input/output validation. Input: prompt injection detection (regex + keyword scoring), topic restriction (allowed/blocked keyword lists), input length enforcement (char + token limits). Output: hallucination detection (sentence-level grounding), content safety (self-harm, violence, illegal activity patterns), PII leak detection (email, phone, SSN, credit card, IP), format compliance (JSON, markdown, bullet/numbered lists). Policy modes: block/warn/log. Profiles: basic (injection + PII), strict (all checks), custom. 87 tests (#534)
- **Video Embedding**: extracts frames from video input (MP4, AVI, MOV, WebM) at configurable intervals and generates vector embeddings using CLIP/ViT models for semantic search and RAG pipelines. Configurable frame interval, max frames, start time, duration, and max video file size (default 500 MB) to prevent unbounded memory. VideoCapture resource leak fixed with finally block (#516)
- **Kokoro TTS**: self-contained text-to-speech node using the Kokoro engine. Slim requirements (no piper/transformers/cloud). KokoroLoader, spacy_en_model, wav_to_mp3 utilities. Supports question, answer, and document lanes (RR-411, #662)
- **Telegram Bot**: source node connecting a Telegram bot to a pipeline via long polling or webhook. Routes incoming messages to appropriate lanes by content type (text, image, audio, video, documents) and sends pipeline responses back as replies (#659)
- **GitHub Tool**: tool node for GitHub API operations (issues, PRs, repositories) with full test suite for tool calling (#640)
- **Git Tool**: self-contained Git operations using pygit2 (libgit2), no host git binary required. Capabilities: clone, init, status, log, show, diff, blame, file_at, ls_files, grep, stage, commit, stash, branch create/checkout/merge/delete, fetch, pull, push (token + SSH auth), write_file with path-traversal guard. Safe mode (default on) blocks force-push and force branch deletion. Full unit test suite + integration tests (activated via `GIT_TEST_REPO_PATH` env). Includes `git_agent_example.pipe` (#654, #731)
- **Filesystem Tool**: file system operations (read, write, list, mkdir, delete) with path whitelist security check via `_prepare()` method. Operations can be selectively enabled/disabled at the node level. Shared prologue extraction via keyword flags (path_required, needs_encoding, needs_content) (#682)
- **Pipeline Tool**: run pipelines as tool calls from other pipelines, enabling pipeline composition and hierarchical agent workflows (#647)
- **LLM Vision (Gemini)**: image understanding via Gemini models with cache management (non-symmetric cache + empty frame guard)
- **LLM Vision (OpenAI)**: image understanding via OpenAI vision models
- **Webhook**: question lane support for webhook-triggered pipelines (#431)
- **CrewAI Orchestrator**: multi-agent orchestration via CrewAI framework. Exposes expert config fields (goal, backstory, expected_output, max_iter) for both agent and orchestrator node types. Advanced mode for fine-grained control. Sub-agent config propagated through `crewai.describe()`. Manager node renamed from Orchestrator, tool invoke removed from manager (#608)

#### VS Code Extension
- **Engine management overhaul**: replaced scattered engine lifecycle code (connection/, deploy/) with a clean `EngineBackend` hierarchy under `src/engine/`. Each connection mode (local, service, docker, cloud, onprem) gets its own backend implementation. `EngineRegistry` singleton reconciler detects config changes (API key, host URL, etc.) via checksums and auto-restarts affected engines on settings save. Eliminated `engine:status` event, all progress flows through `shell:statusChange`. `ConnectionManager` becomes passive: connects on engine `ready`, disconnects on `idle`. Unified `ioControl` message pattern for all panel operations. Migration from legacy layout (`globalStorage` + `config.json`) to new structure. Welcome page uses same `applyAllSettings` + reconcile path as Settings (#922)
- **Settings overhaul & target panels**: atomic settings save via `ConfigManager.applyAllSettings()` with `isBatchApplying` flag suppressing intermediate change events (eliminates race conditions from writing 20+ config keys individually, which caused connection managers to react to half-written state). Self-contained panels per mode (Local, Cloud, OnPrem, Docker, Service) handling both configuration and operational UI (status, install/start/stop/remove/update, progress, version selection). `EngineOperations` service extracted from `PageDeployProvider`. Deploy page command redirected to Settings. `useTheme` hook for VS Code dark/light detection. Embedded Docker/Service SVG logos. Build config consolidated: `.config` as single source of truth for Zitadel URLs/client IDs, esbuild loads `.config` first then `.env` on top, stopped name remapping of Zitadel keys. Cloud mode no longer hardcodes a non-existent URL, uses `config.hostUrl` at runtime (#725)
- **Standalone Variables page**: new "Variables" webview accessible from sidebar footer for managing `ROCKETRIDE_*` environment variables per connection slot (Development/Deployment). `EnvironmentProvider` with per-slot client resolution, `EnvironmentWebview` with pill bar for slot selection. OSS servers show single "Server Variables" card; SaaS servers show Organization/Team/User cards gated by permissions. `set_env` now updates `os.environ` in-memory before writing `.env` file. Deploy connection fix: removed `isSharedMode()` guard that skipped engine status listener registration. `commonStyles.tabContent` now uses `border-box` sizing. Removed capabilities filter that hid Cloud option. All "Environment" labels renamed to "Variables"
- **`${ROCKETRIDE_*}` variable autocomplete**: node config fields now offer autocomplete suggestions for defined pipeline variables. `useEnvVarAutocomplete` hook detects `${` trigger and filters keys by partial match. `EnvVarSuggestions` popover with arrow-key navigation. Wired into `BaseInputTemplate`, `TextareaWidget`, and `ApiKeyWidget`. `transformErrors` suppresses RJSF validation errors for fields containing `${ROCKETRIDE_*}`. `rrext_validate` now resolves env vars before validation using the same merged env as pipeline execution. Fixed `getHttpUrl()` to normalize engineUri before parsing
- **Category headers in QuickAddPopup**: compatible services grouped by bold uppercase category headers with indented items. Shared `CATEGORY_TITLES` extracted to `categoryTitles.ts`. `CreateNodePanel` auto-expands matching categories during search, restores previous expand/collapse state when search is cleared. Environment protocol types extracted to prevent build errors
- **Server Monitor panel**: real-time dashboard showing connections, tasks, and aggregate metrics via new `getDashboard()` / `get_dashboard()` SDK methods (DAP `rrext_dashboard` command). Client identification (`clientName`/`clientVersion`) forwarded during auth handshake so server can distinguish "VS Code 0.9.4" vs "CLI 1.2.0". Python DAP client skips auth message when transport lacks `get_auth()` (fixes crash for non-WebSocket transports). Consolidated `ServicePython` log level into `DebugOut` (#595)
- **Other task viewer via ProjectWebview**: `PageStatusProvider` completely rewritten. Previously opened a lightweight `StatusWebview` that couldn't show the node graph (nodes squashed at top, no toolbar, missing servicesJson). Now fetches unresolved pipeline via `getTaskToken` + `getTaskPipeline`, creates panel using the full Canvas/ProjectView stack, sends `project:load` with `isReadonly:true`. Falls back to synthesized single-node project if fetch fails. `StatusWebview` deleted (#803)
- **Readonly canvas**: single `isReadonly` prop replaces two inconsistent lock mechanisms (14-boolean `IFlowFeatures` and partially-implemented `isLocked`). `effectiveLock = isReadonly || internalIsLocked`. Guards added to `addNode()`, `updateNode()`, `deleteNode()`, paste, context-menu, lane click, config panel Save, all previously unguarded. Lock button hidden when `isReadonly` (#803)
- **Save button in canvas toolbar**: always-visible floppy disk icon with dirty-state tracking; grayed when clean, brand-colored when dirty. `isDirty`/`isNew`/`onSave` threaded through `IFlowProps` → `FlowContainer` → `FlowProvider` → `FlowProjectProvider`. `FlowCanvas` defers ReactFlow render until container has non-zero dimensions via `ResizeObserver`. `canvas:requestSave` calls `document.save()` directly (#678)
- **Dirty-state save pattern for settings**: card header starts clean (no buttons); on edit, Cancel and Save appear; on save, buttons disappear and "Saved" flashes for 5 seconds then fades; Cancel reverts to last-saved snapshot. Applied to all 5 VS Code settings tabs and shell settings page (#877)
- **Play button shows actionable text**: renamed idle label from "Play" to "Run Pipeline". Added STOPPING state with "Stopping..." disabled button to prevent double-clicks. Widened hover expansion for longer label. Smooth CSS transitions with easing functions (#575)
- **Improved stop button feedback**: Pipeline Observability screen handles `TASK_STATE.STOPPING` with "Stopping..." disabled state and distinct orange styling, preventing duplicate clicks (#549)
- **Simplified sidebar footer**: replaced popup menu (three redundant gear icons all opening Settings) with flat layout when connection is shared and no cloud account. Documentation and Settings buttons rendered directly, connection status inline, announcements ticker rotates cards every 7 seconds. Full popup preserved for cloud account or independent connections. Panel sash restyled with native `--vscode-sash-hoverBorder` token, widened from 2px to 4px
- **Test Connection button**: available on service/docker/onprem panels via `ioControl('test')`
- **Docker GHCR tag fetching**: global cache for prerelease resolution with 15s timeout on HTTPS requests. Split-button dropdowns with grouped "Recommended" / "All versions" headers. Version metadata persisted per instance lifecycle. Linux package manager auto-detection (apt/dnf/yum/pacman) instead of hardcoded apt-get
- **Version tracking**: persistent `version.local.json`, `version.service.json`, `version.docker.json` files. PID liveness check before preserving `.pid` files during engine dir clear. Guard against phantom installs (missing binary). UAC-cancel fallback and uninstall.ps1 fixes
- **Event naming unification**: all connection events renamed to `shell:*` namespace matching cloud-ui vocabulary. `'event'` → `'shell:event'`, `'connected'` → `'shell:connected'`, `'connectionStateChanged'` → `'shell:statusChange'`, etc. All 10 providers renamed to drop redundant `Page` prefix. All 9 view directories renamed similarly (#803)
- **`.env` file management removed**: ~350 lines of env file handling removed from `ConfigManager` (envFileWatcher, envRawText, parseEnvFile, saveEnvFile, syncSettingsToEnv, etc.). Environment variables for pipeline variable replacement are now managed server-side (layered env in DB). Extension no longer maintains workspace `.env` file. URL resolution consolidated into `ConnectionManager` (per-group, not hardcoded to dev group) (#803)
- **On-demand env loading**: replaced 7 env-specific `AccountView` props with 2 generic callbacks (`onLoadEnv`, `onSaveEnv`) plus `refreshSignal`. Each `EnvScopeCard` requests its own data on mount. Promise-based messaging with 10s timeout. `shell:accountUpdate` as first-class event (no longer filtered from generic stream). Standalone `BillingProvider` deleted; billing is a tab inside Account (#803)
- **Welcome page simplification**: `welcomeDismissed` set automatically on save (no manual checkbox). Works from both Welcome and Settings pages (#803)

#### Shell UI (Web Host)
- **Shell-ui replaces cloud-ui**: new Module Federation host application served by Python `shell` module (`ai.modules.shell`) with public HTTP routes for SPA and all static assets under `/shell/`. Unifies OSS and SaaS into single codebase. Server-side app manifest delivery via `get_public_apps()` / `get_apps_for_user()` on AccountBase. Pre-auth info probe returns public apps for marketplace. Connect response includes authenticated user's full entitled app list (#803)
- **MUI removal**: replaced Material UI with plain CSS/HTML across entire shared package; runtime theme system with light/dark JSON tokens
- **Theme rebrand**: replaced legacy purple (#5900FF) with cyan (#00b9ec) TOKENS palette. Light theme updated to warm-neutral (cream/stone backgrounds instead of pure white) (#803)
- **Theme flash fix**: `index.html` inline script sets `--rr-bg-default` and body background synchronously before React renders. `createShellConfig` reads saved theme from localStorage instead of always defaulting to rocketride-light, eliminating tan background during 1.5s OAuth code-exchange window (#878)
- **Chat module**: host-agnostic chat surface following established module pattern (props-in, callbacks-out, `--rr-*` CSS tokens). `ChatView` (MessageList + ChatInputField), `MessageBubble` (user/bot/system/status with markdown), `MarkdownRenderer` (react-markdown + GFM + syntax highlighting + charts), `ChartRenderer` (chart.js with circular-reference guard), `TypingIndicator` (animated bouncing dots), `useChatMessages` hook (message state + sendMessage + monotonic IDs) (#724)
- **Canvas state persistence**: viewport (zoom/pan), lock state, snap-to-grid, and editor mode now persist in `.pipe` files via `PipelineConfig` schema (TypeScript + Python SDKs). New `isFlowReady` boolean state tracks when all nodes have been rendered/measured by ReactFlow, replacing scattered `setTimeout`/`requestAnimationFrame` workarounds. Centralized `loadCanvas(nodes, edges)` as single entry point for structural canvas changes. Viewport restored on load via `isFlowReady` cycle, falls back to fitView. Spiral search for non-overlapping node placement. `EmptyCanvasPrompt` only shown when `nodes.length === 0 AND isFlowReady` (#670)
- **ProjectView architecture**: decomposed monolithic `modules/flow/` canvas module into composable multi-view project architecture (#670)
- **Style consolidation**: added `buttonPrimarySmall`, `buttonSecondarySmall`, `buttonDangerSmall`, `modalDialog`, `modalHeader`, `modalBody`, `modalFooter` to `commonStyles`. Added `cardHeaderButton`/`cardBodyButton` size modifiers for card contexts. Eliminated `Btn` wrapper component. Account `shared.tsx` trimmed from ~30 to 9 entries. All emojis removed from account UI (#803)
- **Shared connection types**: `ConnectionState` enum, `ConnectionMode`, `IAuthProvider`, `IConnectionManager` interface, `ShellAppEntry`, `ShellConnectionEventMap` with typed payloads for all `shell:*` events. Index signature for app-defined events (#803)

#### Billing, Account & Auth
- **Billing detail**: `BillingDetail` type gains `planNickname`, `unitAmount`, `billingInterval`, `currentPeriodStart` in both SDKs. Subscription cards show detail grid with plan info. Cancel subscription requires confirmation modal. App display name shown instead of raw appId. Credit grant summary per subscription using `creditLabels` from Stripe metadata (#803)
- **Account/Billing merge**: Billing is now a tab inside Account (2nd pill) via `BillingPanel`. Standalone Billing page and provider deleted
- **Permission enforcement**: frontend computes `isOrgAdmin`/`isTeamAdmin` from profile; action buttons hidden for users without required permissions; `OrganizationPanel` read-only for non-admins; destructive actions go through confirmation modals. Team admin enforcement: must always have ≥1 admin (UI + server guard). Permission key fixed: `'admin'` → `'team.admin'`. `_require_team_admin` queries DB directly instead of stale cache (#803)
- **Team-based task permissions**: replaced all `control.userId == caller.userId` ownership checks with `resolve_task_permissions()` so teammates and org admins can monitor/control each other's tasks. Permission strings (e.g. `'task.control'`, `'task.monitor'`) checked against resolved list (#803)
- **Layered environment secrets**: pipeline variables (`ROCKETRIDE_*`) stored encrypted (Fernet) in database per org/team/user scope, merged server-side during task execution. Merge order: `.env` → org → team → user → caller env. `get_merged_env()` on `AccountBase` with OSS (`.env` only) and SaaS (DB) implementations. `client.use()` `env` param for caller overrides (only `ROCKETRIDE_*` accepted). Client-side `processEnvSubstitution` removed, resolution is server-only (#803)
- **Session keys**: API keys are now true PATs inheriting user identity. `is_session` flag on `ApiKey` model. `ensure_session_key()` on every OAuth login: refreshes 90-day expiry if active, creates fresh key if expired/missing. Session keys cannot be self-revoked. Admin revoke is hard-delete. Housekeeping: keys revoked >30d purged on login. UI shows "Session" / "Interactive login" badge (#803)
- **Scoped PATs**: PATs optionally restricted to single team with explicit permissions. Effective permissions intersected with user's actual permissions at auth time (can never escalate). Optional `team_id` on `ApiKey`. Create key modal: team dropdown + conditional `PermGrid`. Key list shows team scope badge (#803)
- **userToken → userId refactor**: server-side event tenant scoping uses `userId` instead of `userToken`. Fixes bug where two connections from same user with different keys wouldn't see each other's dashboard events (#803)
- **Account UI overhaul**: all card headers use `commonStyles.labelUppercase`. Save button pattern: hidden until dirty, shows [Cancel][Save], "Saved" green text with 5s timer. `ProfilePanel`: single "Organizations / Workspaces" card with nested teams. `TeamsPanel`: Delete moved to list with confirm modal. `PermGrid`: `PERM_DISPLAY` labels, alphabetized, added `task.store`, contrasting text on checked tiles (#803)
- **Client SDK attach/login split**: replace monolithic `connect()`/`disconnect()` with layered API: `attach(uri?)` opens WebSocket without auth (for public APIs like catalog), `login(credential?)` sends DAP auth, `logout()` sends new `deauth` command (reverts to unauthenticated without closing socket), `detach()` tears down WebSocket. Old `connect()`/`disconnect()` preserved as backward-compatible wrappers. Reconnection engine rewritten around `_desiredState` model ('detached' | 'attached' | 'authenticated'). Linear backoff (250ms increments, 15s cap), reconnection never gives up. Auth credential removed from transport layer (#803)
- **Server-driven appStatus**: replaced `subscriptionStatus` with server-computed `appStatus` ('auth' | 'free' | 'unsubscribed' | 'subscribed' | 'trialing' | 'past_due' | 'canceled') and `onDesktop` boolean per app manifest entry. Eliminates client-side reconciliation races (#803)
- **App mode & subscription gating**: `mode` field (free/subscription/paywall) in app manifests. Shell-level subscription gate blocks app iframe until active subscription exists. Desktop app management moved into account identity flow (#803)
- **Token storage hardened**: moved from `localStorage` to `sessionStorage` (cleared when tab closes) addressing CodeQL "Clear text storage of sensitive information" alert (#803)

#### Profiler
- **DAP-based cProfile system**: replaced HTTP-endpoint profiler module with per-process cProfile profiling over DAP connections. Any connected client can profile any process (task server, data engine subprocesses, model server). `CProfileManager` singleton with start/stop/status/report/release API. Owner tracking per connection with disconnect cleanup. SDK methods: `cprofileStart`/`cprofileStop`/`cprofileStatus`/`cprofileReport` (TS + Python) with optional `target` parameter for pipeline profiling. New `profiler-ui` Module Federation remote app with `ProfilerView`, `ConnectionManagerView`, and `ProfilerSidebar` (#803)

#### Module Federation
- **MF stability**: added `runtime: false` to all remote apps (shell provides shared runtime; without it each remote embeds its own runtime copy, causing remoteEntry.js to change on every rebuild and version-mismatch errors during HMR). Added `eager: true` to react/react-dom shared configs (breaks async shared-scope negotiation deadlock where host waits for remote's async chunk and remote waits for host). App loader filters out server-only entries with no `remoteEntry` URL (prevents `normalizeRemote()` crash on `undefined`) (#877)

#### Engine & Core
- **Database EXECUTE**: direct SQL/Cypher execution via `QuestionType.EXECUTE` with `client.database.query()` namespace on both SDKs, bypassing LLM translation and safety gating. Gated behind opt-in `allow_execute` config (default off). Results bounded with `fetchmany(max_execute_rows+1)` (default 25000). Neo4j results capped at same limit. `allow_execute` parses strings strictly: only `'1'`, `'true'`, `'yes'`, `'on'` (case-insensitive). EXECUTE output wrapped in try/except; serialized with `default=str`. SDK validates non-empty token/sql before dispatching
- **Database DIALECT**: `QuestionType.DIALECT` for engine capability discovery. SDK callers can ask which engine a database pipeline is connected to (`DatabaseDialect` enum). `_db_dialect()` abstract method on `DatabaseInstanceBase`. `services.json` now exposes UI-toggleable `allow_execute` boolean
- **Handle-based streaming I/O**: generic filesystem-style interface (`open`/`read`/`write`/`close`/`delete`/`stat`/`mkdir`/`list_dir`) on `FileStore`, replacing monolithic in-memory buffering. Domain methods become thin convenience wrappers on client SDKs. Supports S3 multipart upload (5 MB buffer), Azure staged blocks (4 MB buffer), and local filesystem. Handles tagged with owning `connection_id` and force-closed on connection termination (#600)
- **`@tool_function` decorators**: collapsed the two-class pattern (IInstance + ToolsBase driver) into a single class. Any `IInstanceBase` subclass can declare tool entry points with a decorator; the method name becomes the tool ID, decorator carries schema/description, base class `invoke()` dispatches automatically. Eliminates parallel driver classes, factory methods, and boilerplate delegation (#599)
- **Experimental + Deprecated capability flags**: `DEPRECATED = BIT(15)`, `EXPERIMENTAL = BIT(16)` in `PROTOCOL_CAPS`. Both flags wired through C++ parser, pybind11 bindings, both client SDKs, and shared. Yellow "EXPERIMENTAL" badge rendered on canvas nodes, Add Node slider, and Quick Add popup (#606)
- **Docker-compose and healthcheck**: `HEALTHCHECK` instruction in `Dockerfile.engine` using curl to `/ping`. `docker-compose.yml` with engine, PostgreSQL+pgvector, Milvus (+ etcd, MinIO), ChromaDB. Override file for dev hot-reloading. All images pinned to specific versions. Security warnings in `.env.example` (#496)
- **Billing commands mixin**: `BillingCommands` in TaskConn's MRO for `rrext_account_billing`. OSS implementation routes on `arguments.subcommand` with stubs so UI doesn't hang in half-rendered state (#692)
- **Task engine extraction**: `task_engine` and `cmd_data` extracted as standalone modules (#661)
- **GPU inference billing**: `metrics.resource('gpu')` context manager times inference. `CONST_RATE_GPU_INFERENCE_SECOND` for billing. Custom node counters (`pagesProcessed`, etc.) with configurable rates. All 9 AI model files wrapped with `metrics.counter('gpu_inference_count')` + `metrics.resource('gpu')`. Billing reports include `gpu_inference` and `custom` token fields (#803)
- **Metrics rewrite**: replaced Timer class and `resource()` context manager with flat `MetricsManager`: `timer()`, `add_time()`, `counter()`, `event()`. Thread-safe via single lock. Removed per-pipe `ContextVar`, metrics are per-subprocess. ModelClient auto-records server-reported perf dict (#803)
- **ModelClient refactor**: derived from `RocketRideClient` with `ws_path='/models'` so URI normalization, protocol selection, and auth are handled by SDK. Python SDK gains `ws_path` kwarg. Sync `disconnect()` override for worker thread callers. All 9 model wrappers updated. `get_model_server_address()` simplified to return raw string (#877)
- **Model server DAP namespace**: all model server commands renamed to `rrext_ms_*` prefix (load_model → rrext_ms_load_model, etc.) for disambiguation from core DAP commands (#803)
- **GPU guard**: `install_gpu_guard()` blocks direct torch/tensorflow imports in model server mode; all GPU inference must go through ModelClient RPC (#803)
- **Pipeline error surfacing**: `binder.cpp` sets `completionCode` on Entry when `callMethods` encounters error. `bindings.cpp` exposes `completionError` read-only property. `data_conn.py` rewrites `close_sync()` to always extract results even when end/close throws, surfaces `Entry.completionError` when `objectFailed` is True. Errors now reach dropper UI (#803)
- **`rrext_get_pipeline` DAP command**: returns task's unresolved pipeline (with `${...}` placeholders intact) so VS Code can reconstruct node graph without exposing secrets. `_build_task()` now accepts explicit resolved pipeline, `self._pipeline` retains original unresolved form (#803)

#### Client SDKs: New Features

**Layered connection API (both SDKs):**
- `attach()` / `detach()`: open/close the WebSocket without authentication. Enables unauthenticated operations (public catalog browsing, server probes) before the user logs in
- `login()` / `logout()`: authenticate/deauthenticate over an attached transport. `login()` returns `ConnectResult` with full user identity (userId, organizations, apps, teams, permissions). `logout()` sends new `deauth` DAP command, reverting to unauthenticated without closing the socket. Supports credential rotation (auto-logout if a different credential is supplied)
- `connect()` / `disconnect()` preserved as backward-compatible wrappers (`attach` + `login` / `logout` + `detach`), but `connect()` now returns `ConnectResult` instead of void
- `isAttached()`: true when WebSocket is open (regardless of auth)
- `isAuthenticated()`: true when auth handshake has succeeded

**Namespaced API accessors (both SDKs):**
- `client.account`: profile, API keys, org, members, teams, environment variables (`get_env()` / `set_env()` / `get_environment_keys()`)
- `client.billing`: subscriptions, checkout, credits, cancel
- `client.database`: `client.database.query()` for direct SQL/Cypher execution; `client.database.dialect()` for engine discovery (`DatabaseDialect` enum)

**New methods:**
- `RocketRideClient.getServerInfo(uri)` (static): probe a server for capabilities without authenticating. Returns `ServerInfoResult` with version, capabilities, platform, and public apps
- `getTaskToken(projectId, source)`: resolve a running task's session token
- `getTaskPipeline(token)`: retrieve the unresolved pipeline for a running task (placeholders intact, no secrets)
- `getDashboard()`: real-time server dashboard (connections, tasks, metrics)
- `cprofileStart/Stop/Status/Report`: per-process cProfile profiling over DAP
- `call(command, token?, **kwargs)` (Python): single public entry point for all typed DAP operations with optional `on_trace` callback

**TypeScript-specific additions:**
- `wsPath` config option for custom WebSocket paths (e.g. `'/models'` for model server)
- `onTrace` callback for observing all `call()` traffic
- `MonitorKey` type and `addMonitor()` / `removeMonitor()` for reference-counted monitor subscriptions
- `restart()` method for restarting pipeline tasks
- Filesystem API: `fsOpen()`, `fsRead()`, `fsWrite()`, `fsClose()`, `fsDelete()`, `fsListDir()`, `fsMkdir()`, `fsRmdir()`, `fsStat()`, `fsRename()`, `fsReadString()`, `fsWriteString()`, `fsReadJson()`, `fsWriteJson()`: replaces the old project store methods
- `getTaskStatus()` applies default 15s timeout (configurable via `options.timeout` or `{ timeout: false }`)
- `validate()` now returns typed `ValidationResult` (was `Record<string, unknown>`)
- `getServices()` now returns typed `ServicesResponse`; `getService()` returns `ServiceDefinition`
- `DataPipe.open()` sets `_opened` only after successful SSE setup with rollback on failure
- `normalizeUri()` preserves user-specified port (was being stripped for scheme-default ports like :443)

**Python-specific additions:**
- `ws_path` kwarg for custom WebSocket paths
- `client_name` / `client_version` kwargs forwarded in auth handshake for client identification
- `on_trace` callback for observing all `call()` traffic
- `public` mode for permanently unauthenticated connections (only `rrext_public_*` commands)
- `DashboardMixin`, `CProfileMixin`, `StoreMixin` added to MRO
- Improved `send()` pipe error context with `PipeException` (catchable as `RuntimeError`)

**New types (both SDKs):**
- `ConnectResult`, `ServerInfoResult`, `AppManifestEntry`, `StripePriceEntry`
- `AccountProfile`, `AccountOrganization`, `AccountOrgTeam`, `ApiKeyRecord`, `OrgDetail`, `MemberRecord`, `TeamRecord`, `TeamDetail`, `TeamMemberRecord`
- `BillingDetail` (extended with `planNickname`, `unitAmount`, `billingInterval`, `currentPeriodStart`, `credits`, `creditLabels`), `StripePlan`, `CreditBalance` (extended with `labels`), `CreditPack`
- `PROTOCOL_CAPS` enum with all 17 capability flags
- `SERVICE_DEFINITION`, `SERVICES_RESPONSE`, `VALIDATION_ERROR`, `VALIDATION_RESULT`
- `DASHBOARD_OVERVIEW`, `DASHBOARD_MONITOR`, `DASHBOARD_CONNECTION`, `DASHBOARD_TASK`, `DASHBOARD_RESPONSE`, `DASHBOARD_EVENT` and 7 event subtypes
- `TASK_EVENT`, `TASK_EVENT_FLOW`, `TASK_EVENT_RUNNING`, `TASK_EVENT_BEGIN`, `TASK_EVENT_END`, `TASK_EVENT_RESTART` (replace old `EVENT_TASK`)
- `EVENT_STATUS` (replaces `EVENT_STATUS_UPDATE`)
- `TASK_TOKENS` extended with `gpu_inference` and `custom` fields
- `CreateKeyParams` accepts optional `teamId` for scoped PATs
- `EVENT_TYPE.DASHBOARD` flag (bit 7) for server-level events; `EVENT_TYPE.ALL` updated to include it
- **Config**: `Config.getNodeConfig()` emits warnings for deprecated profiles with migration guidance from profile's `migration` field

#### MCP
- **MCP Resources and Prompts**: `rocketride://` URI resources (pipeline list, server status, node registry) with graceful error handling for disconnected clients. Three prompt templates (analyze-document, chat-with-data, evaluate-pipeline) with required argument validation and message rendering. 44 tests (#541)

#### Agents & Pipelines
- **Agent framework overhaul**: ProjectView architecture with shared migration (#670)
- **Example pipeline templates** for common AI workflows (#572)

#### Build System
- **Rsbuild upgrade**: all UI apps upgraded from pinned 0.4/1.1 to ~1.7.5, eliminating Node.js `DEP0180` deprecation warnings in Node 22+. ESM config migration (`.ts` → `.mts`). cmake minimum bumped from 3.14 to 3.19. `@rspack/binding-*` platform pins removed. Service config renamed `config.json` → `service-config.json` with migration (#905)
- **Build-input caching**: source fingerprinting (`buildInputHash()` + `hasBuildInputChanged()`) skips UI modules whose inputs haven't changed. `appModule.js` factory eliminates ~80 lines of boilerplate per app. Shell-ui tracks own src/ + shared/src + package.json. `--force` flag bypasses caching. Clean actions clear cached hashes (#877)
- **Builder CLI**: `server:run` action (build + run without shell dev server). `--taskserver=ADDR` replaces `--testport`. `--modelserver` semantics clarified (bare flag = start local, `=ADDR` = use existing). `--simulate-gpus=N` forwarded to model server. `parseServerAddress()` utility (#803, #877)

#### CI/CD
- **Cosign container signing**: keyless signing of rocketride-engine image via Sigstore + GitHub OIDC (signs by digest). GPG detached-signature step for server tarballs/zips, gated on `GPG_SIGNING_KEY` secret (#798)
- **Dependabot**: weekly version updates with smoke tests for litellm and pipeline-node deps. Blocked rsbuild/rslib/rspack 0.x churn and pip major bumps. Semver-major ignores across all 10+ ecosystems (#788, #843, #842, #862)
- **Experimental-release workflow**: `workflow_dispatch`-only, builds from arbitrary branch under configurable tag suffix. Per-product release jobs. No marketplace publishing. `prerelease: true`. First use case: workshop builds (#848)
- **Nightly prereleases**: initially from stage branch (#631), moved to develop on green CI (#713). `workflow_dispatch` expanded to develop/stage/main (#906)
- **Daily Actions storage cleanup** workflow (#636)
- **Discord notifications**: PRs, issues, discussions with live CI check status and PR state tracking in embed (#612, #614, #638). Duplicate posts on discussion edits prevented (#698). Retry/backoff for webhook calls (#797)
- **Ruff and gitleaks**: pre-commit checks (#722); gitleaks made blocking (#681); `ruff format` applied to all Python files (#723)
- **Sequential builder tests** to isolate cross-suite flakes (#734)
- **cmake 4** support (#807)
- **Actions pinned** to immutable commit hashes (#483)
- **Artifact retention** dropped to 1 day for 0.5 GB storage cap (#779)
- **CodeQL** switched from advanced to default setup (#768)

#### Documentation
- **Observability & tracing**: integration guide documenting how external services consume runtime logs, lifecycle events, and pipeline traces over the WebSocket DAP channel. Wired into all agent stubs (Claude Code, Cursor, Windsurf, Copilot) (#716)
- **Node usage guides**: `db_neo4j` with practical examples (#490), `llm_openai` with provider examples (#493), source connectors (#650)
- **Per-node documentation** overhaul, added and updated docs for each node (#639, #660)
- **Engine**: Tika ExternalParser media tool requirements (#729)
- **Python client**: clarified `send()` sources and `.pipe` usage (#705); updated Python 3.8 → 3.10 references (#657); added `.env.example` (#492)
- **Contributing**: require green CI checks before review (#627)
- **SOC2-ready SECURITY.md**: explicit triage/remediation SLA (critical 7d, high 30d, medium 90d), scanning toolchain documentation (CodeQL, Scorecard, Trivy, Dependabot, secret scanning), quarterly access reviews (#762)
- **Two-person control** on alert dismissals documented (#800)
- **Code of Conduct** (#591)
- **README improvements**: onboarding wording, absolute image URLs, GIFs, Product Hunt badge (#706, #506, #478, #590)

#### Security Policies
- **Workflow permissions**: top-level permissions added to 5 reusable workflows (#790); storage-cleanup narrowed to job-level (#794)
- **Stale lockfile removed**: `packages/client-typescript/pnpm-lock.yaml` deleted, override declared in root (#796)

### Changed

- **LLM provider migration**: all LLM providers migrated to `ai.common.LLMBase` (#719); automated LLM model sync tool fetches models from provider APIs, smoke-tests new ones, merges into `services.json` with smart deprecation and three-source token limit resolution (provider API → OpenRouter → LiteLLM). `modelSource` field tracks discovery origin. Weekly CI workflow opens PR with sync report. `builder models:update` command (#651)
- **llm_gemini model profiles**: added `gemini-3.1-pro-preview`, `gemini-3.1-flash-image-preview`, `gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`, `gemini-3-pro-image-preview`; standardized `gemini-2.5-*` dot notation; deprecated profiles retained with migration guidance
- **Removed `llm_vertex` node**: Vertex AI now supported via `llm_gemini`; migrated vision nodes to `LLMBase`; fixed `llm_gemini` API key validation (dropped strict `startsWith('AI')` check, added sub-key fallback for old pipe files where sub-key is `profile.split('_',1)[1]`); fixed `validateConfig` to early-return when apikey is empty (secure fields not decrypted at validate time); removed vertex icon from UI; bumped client-typescript SDK to 1.1.0 (#902)
- **OpenAI models** updated to latest (#503); deprecated Gemini models removed (#500)
- **Service config cleanup**: removed obsolete `input` section from 72 service configuration files (was duplicate of lane declaration, closes #629) (#728)
- **Milvus node**: configurable timeout (default 60s, was hardcoded 20), connection error handling with meaningful messages, bulk insert with configurable batch size (default 50, was one-at-a-time), `_batchUpsertResults()` helper for markDeleted/markActive, timeout on `remove()`, COSINE distance score range [0,2] rescaling documented (#562)
- **Node tests parallelized** with pytest-xdist (#700)
- **Tool input helpers**: `normalize_tool_input()` replaces 4 copy-pasted variants across tool nodes. `require_str`/`require_int`/`optional_str` replace local validators (44 callsites in `tool_github`). `require_str` now raises `ValueError` cleanly on non-string inputs (was `AttributeError`). `require_int` rejects `bool` (an `int` subclass). 41 unit tests (#759, #766)
- **Backward-compat DAP token fallback**: `get_task_token()` checks `arguments.token` first, falls back to `request.token` for older clients (#902)
- **pnpm** pinned via `packageManager` field (#623)
- **Version bump**: all release packages bumped to next minor (server 3.1.2 → 3.2.0, chat/dropper-ui 2.0.1 → 2.1.0, all others 1.0.x → 1.1.0)
- **engines.node** bumped from ≥18.0.0 to ≥20.0.0 (aligns with serialize-javascript@7 requirement and CI reality)
- **Provisioning**: creates Development + Production teams (Production default); `build_api_key` uses random nonce
- **VSCode detection**: chat-ui/dropper-ui changed from `window.parent !== window` to checking for `acquireVsCodeApi` (canonical detection)
- **Lefthook**: sequential mode; disabled colors to fix terminal corruption on Windows

### Fixed

#### Security
- **Critical: RCE**: prevent arbitrary module injection via `/use` endpoint. Added `ALLOWED_MODULES` frozenset whitelist restricting dynamic imports to 10 known service modules. Requests for any other module return 400 (#342)
- **Critical: Injection**: prevent filter expression injection in Milvus vector store (#355)
- **Auth**: require authentication for profiler endpoints; escape HTML output (#362)
- **Env expansion**: restrict `${VAR}` expansion in pipeline configs to allowlisted prefixes (`ROCKETRIDE_`, `PIPELINE_`, `NODE_`, `ROCKET_`); all others replaced with `<REDACTED>` to prevent exfiltration of AWS keys, DB URLs, tokens (#359)
- **Temp files**: use secure temporary file creation in task engine (#356)
- **SQL safety**: switch from blacklist to allowlist approach (#577)
- **Path traversal**: use `pathlib.is_relative_to` checks (#580)
- **Redaction**: expand sensitive field redaction patterns in VS Code logger (#578)
- **Input validation**: add validation/sanitization to LLM chat drivers (#559)
- **Rate limiting**: add rate limiting to `tool_http_request` node (#560)
- **Remote nodes**: improve error handling in remote node execution (#565)
- **Pinned deps**: handlebars + protobufjs via pnpm.overrides (#783)

#### Client SDKs: Fixes
- **Python client**: break drain cycle causing `RecursionError` on disconnect, `_drain_message_tasks` walks each candidate's `_fut_waiter` chain and excludes tasks that transitively await the drainer itself, so the gather can never close back on itself. `dap_client.request()`'s `ConnectionError` handler now uses fire-and-forget `self._transport.disconnect()` instead of `await self.disconnect()` (develop's `disconnect()` is sync-returns-Task). Two regression tests pinning each fix (#792)
- **Python client**: clean pending DAP request on send failure, prevents zombie futures accumulating on flaky connections when the WebSocket drops mid-request (#736)
- **Python client**: align `requires-python` with monorepo target (py310), was still declaring py38 (#491)
- **Python client**: `set_env` now updates `os.environ` in-memory (removes stale `ROCKETRIDE_*` keys, then sets new values) before writing the `.env` file, so `get_env` reflects changes immediately without a server restart. Uses `sys.executable` instead of `sys.argv[0]` for the `.env` file location
- **Python client**: `ws_path` composition uses `parsed._replace` instead of string concatenation to avoid malformed URIs
- **Python client**: popped consumed kwargs (`ws_path`, `client_name`, `env`, etc.) before passing to `super().__init__()` to avoid "multiple values for keyword argument" `TypeError`
- **TypeScript client**: preserve user-specified port in `normalizeUri`, the URL API silently strips scheme-default ports (:443 on https, :80 on http); now checks raw input for explicit `:digits` after the scheme before deciding whether to add default port (#377)
- **TypeScript client**: `DataPipe.open()` sets `_opened` only after successful SSE setup; on `setEvents` failure, rolls back via `close()` so the server pipe is not left half-open. `close()` now also handles the case where server assigned `pipe_id` but `_opened` was never set to true (#704)
- **TypeScript client**: `DataPipe.close()` sets `_opened = false` in the finally block, preventing double-close races
- **TypeScript client**: `connect()` treats empty or whitespace-only `ROCKETRIDE_APIKEY` in the client env snapshot as **unset**, so it does not override constructor-provided auth (#704)
- **TypeScript client**: `getTaskStatus` applies a default per-request timeout of 15s so CI doesn't hang indefinitely on a dead task; callers can pass `options.timeout` (ms) or `{ timeout: false }` to skip (#704)
- **Both clients**: pipe error messages now include common-cause diagnostics (pipeline not running, wrong source type, MIME mismatch) to reduce debugging time
- **SDK connect error callback type** corrected, was typed incorrectly in the TypeScript client (#576)
- **`CreditBalance` type** aligned with backend camelCase wire shape (#714)

#### VS Code Extension
- **Chat webview blank screen**: realigned `view:ready` handshake so chat panel renders after extension reload (#688)
- **Explorer empty-state**: clicking +File/+Folder on empty PIPELINES tree was silent no-op (input row gated on `entries.length > 0`). Now renders input when root-level create is pending. Stale `selectedPath` falls through to root when all entries deleted (#901)
- **Annotation double-click**: annotation nodes advertised "Double-click gear to add content..." but gear was hidden until hover (CSS opacity:0→1), opened on single-click not double-click, and body had no `onDoubleClick`. Added `onDoubleClick` on annotation root, updated placeholder text (#901)
- **Team selector**: cloud team selector not appearing after sign-in because team fetching was embedded inside cached `probeServerInfo()`. Decoupled into separate `fetchCloudTeams()` driven by `useEffect([isSaas, cloudSignedIn])` (#877)
- **Billing app names**: subscription cards showing raw `appId` instead of human-readable name. Added full `apps` manifest prop chain so components build own `appId → app` lookup map (#877)
- **Canvas-played pipelines** now register in sidebar menu (#571)
- **Missing hostname** handled in URI parsing (#530)
- **OSX Python path** for Python-EaaS debugger (#693)
- **Dark mode**: fixed icon and edge visibility in flow builder (#597)
- **UI validation** fixes (#767)
- **Icons and coloring** for Bland, GMI, and trash bin (#634)
- **QuickAdd popup** label copy improved (#679)
- **Product Hunt badge**: converted SVG to PNG (marketplace rejects SVGs)

#### Engine & Nodes
- **LLM**: clear correct `_chat` reference in `endGlobal` across all LLM nodes (#531)
- **Milvus**: apply `retrieval_score_threshold` filter in `searchSemantic` (#726)
- **Database**: bound Neo4j EXECUTE rows; parse `allow_execute` strictly (only '1'/'true'/'yes'/'on')
- **Frame grabber**: user-configured interval was being ignored (#675)
- **Pipeline configs**: error handling for missing configuration files (#544)
- **Mutable defaults**: replaced mutable default arguments with `None` across Python nodes (#582)
- **Chunk scoping**: `_processFullTables` used stale `doc` variable from outer loop and called `Doc()` with invalid constructor params. Fixed to reset `page_content` on chunk itself. Follow-up: fixed score assignment that replaced Doc with float, and first-chunk aliasing that dropped text (#776)
- **Mock truthiness**: `psycopg2`: `isinstance(False, int)` is True, so `isDeleted=False` was matched as LIMIT value (added `not isinstance(p, bool)` guard). `chromadb`: `if limit and ...` treated `limit=0` as falsy (changed to `limit is not None`). `weaviate`: `distance if distance else 1.0` collapsed 0.0 (exact match) to 1.0 (changed to `distance is not None`) (#748)
- **Async safety**: `_message_tasks` set accessed from multiple async contexts without a lock (#535)
- **CLI shutdown**: SIGINT/SIGTERM handlers with proper exit codes (130/143), double-signal force exit, 5s cleanup timeout, idempotent `cleanupClient` via dedup promise, `isCancelled` guards on command actions, `run()`/`main()` shutdown awareness via `awaitShutdown()` (RR-655, #891)
- **setuptools**: bootstrapped alongside wheel for `uv pip compile`, legacy sdists (e.g. `docopt 0.6.2` via kokoro → misaki → num2words chain) need setup.py but uv doesn't supply setuptools when build isolation is off (#871)
- **Cloud port**: corrected from 433 to 443 in `services.json` (#684)
- **LLM providers**: small cleanup across all LLM nodes (#645)
- **Auth token precedence**: URL auth param prioritized over stale sessionStorage token from previous task (#902)
- **AVIReader**: capture errors from background `_data_process` thread and re-raise on `stop()` so pipeline errors surface as task errors (#803)
- **Webhook/Telegram nodes**: removed `server.use('profiler')` calls (profiler module was deleted; these caused "Module 'profiler' is not allowed" crash) (#803)
- **Task auth**: removed early `ValueError` on empty credential that prevented anonymous/no-key OSS connections from reaching auth check (#803)

#### CI/CD
- **Open VSX**: handle 'already published' error in release workflow (#480)
- **Docs-only PRs**: build passthrough so they don't block CI (#607)
- **Flaky tests**: resolve timeouts and hanging in concurrent pipeline tests, shared hardcoded `project_id` caused server-side contention serializing subprocess launches (#561, #877)
- **Discord webhooks**: retry/backoff for webhook calls (#797); prevent duplicate posts on discussion edits (#698)
- **Nightly workflow**: explicit branch check on `workflow_run` trigger (#771); allow `workflow_dispatch` from stage and main (#906)
- **Release tags**: push via `WORKFLOW_PAT` with repo+workflow scope (#774)
- **pytest-xdist race**: all 6 path-traversal test methods shared same `outside.txt` in system temp root; fixed by wrapping `workdir` in per-test tempdir (#872)
- **pnpm-lock.yaml**: restore libc fields (#622); fix lucide-react dependency (#621)
- **CI API key**: use literal `ROCKETRIDE_APIKEY` in Test step instead of secret (#742); match GraphQL github-actions author login (#699)
- **ruff format**: pure whitespace fixes for vision node files that left develop CI red (#902)

#### Tests
- **AI unit-test coverage** grown from 8% to 43% (395 → 945 passing tests). Covers: sql_safety, common/util/validation/table, dap_conn, pipeline_validation, web endpoints, auth middleware, sandbox execution, profiler lifecycle, account/reporter/keystore, all command handlers, data_conn, task_engine state, task_server background loops, transports, task_http, store providers (S3 + Azure), DB base classes, dropper path-traversal guard. Assertions tightened per CodeRabbit review. CodeQL auth-callback URL assertions anchored (#831)
- **Tests realigned** with team-based permissions and metrics rewrite, updated mocks for `teamId`, `organizations`, `resolve_task_permissions`, `tokens.gpu_inference`/`tokens.custom`, renamed `apikey` → `user_id`. Dropped tests for deleted code. Added `test_cmd_public.py` (#870)
- **Node tests**: full improvements and mock cleanup (#687)

### Dependency Updates
- litellm ~1.50 → ~1.83 (#816)
- DOMPurify → 3.4.x (resolves 16 alerts / 8 GHSAs) (#886)
- cryptography pinned to 46.0.7 (#884)
- SQLAlchemy owned at ai layer, pinned ≥2.0,<2.1 (#804)
- Patched via pnpm.overrides:
  - **Routing**: react-router 6.26→6.30.3, @remix-run/router inlined (#914)
  - **Parsers**: ajv@8→≥8.18.0, markdown-it→≥14.1.1, postcss→≥8.5.10, prismjs→≥1.30.0, yaml@1→≥1.10.3 (#915)
  - **Middleware**: koa→≥2.16.4 (3 advisories), qs→≥6.14.2 (#916)
  - **Util/SVG**: svgo@2→≥2.8.1, flatted→≥3.4.2, immutable@5→≥5.1.5, underscore→≥1.13.8 (#917)
  - **Security**: picomatch@2→≥2.3.2, picomatch@4→≥4.0.4, fast-uri→≥3.1.2, serialize-javascript→≥7.0.5 (#890)
  - **Minimatch**: all 4 major lines patched (3→≥3.1.4, 5→≥5.1.8, 9→≥9.0.7, 10→≥10.2.3) (#887)
  - **Core**: undici→≥7.24.0 (6 advisories), lodash→≥4.18.0, lodash-es→≥4.18.0 (#888)
  - handlebars→≥4.7.9, protobufjs→≥7.5.5 (#783)
- Bumped: aiohttp, pygit2 1.15→1.19, soundfile 0.12→0.13, requests, ws 8.19→8.20, postcss 8.5.6→8.5.10, nltk, spacy, spacy-transformers, cymem, murmurhash, preshed, srsly, thinc, psycopg2-binary, pymysql, opensearch-py, npm-production group (adm-zip, tar, lucide-react, dockerode, web-vitals), shared devDependencies (rollup, @types/react, @types/react-dom), cosign-installer, ossf/scorecard-action, gh-actions group (pnpm/action-setup, github/codeql-action, softprops/action-gh-release, dorny/paths-filter)

## [1.0.3] - 2026-03-01

### Added

- Docker image for one-click deploy (#126)

### Fixed

- Performance metrics reset on tab switch (#137)
- Engine crash on malformed pipeline input (#134)

## [1.0.2] and earlier

See [GitHub Releases](https://github.com/rocketride-org/rocketride-server/releases) for previous release notes.

[Unreleased]: https://github.com/rocketride-org/rocketride-server/compare/server-v1.0.3...HEAD
[1.0.3]: https://github.com/rocketride-org/rocketride-server/compare/server-v1.0.2...server-v1.0.3
