# MCP Tool Contract (frozen)

The tool-name/result-shape contract between these skills and the RocketRide HTTP MCP server.
Derived from the registrations in `rocketride-server`'s `packages/ai/src/ai/modules/mcp/tools/*.py`
on `develop` (merged in PR #2315), where `register_all` wires **33 tools** — every
one of them listed below. Deploy tools are on the deploy-2 SDK API.
**Maintainer note:** this file is regenerated from the registrations, not pinned to a commit. The
previous `origin/develop @ eb67ddea` pin was already inaccurate; if a pin is wanted, use the
PR #2315 merge commit or a later one. The check that actually matters is `register_all` still
registering exactly these 33 names.
The skills reference **only** names and shapes in this file; anything not listed here does not
exist — never invent a tool.

## Result envelope (every tool)

Every result is a JSON object with `ok`. `ok: false` carries `error_type`, `message`, and usually a `hint`;
the MCP `is_error` flag mirrors it, and `structured_content` mirrors the text JSON.
**Check `ok` — a successful tool *call* is not a successful *result*.**

## Introspection

| Tool | Input | Result (key fields) |
|---|---|---|
| `list_components` | — | `{ok, components: [{name, category, summary, connectionType?, connectionName?}], note?}`. **No `lanes`/`invoke`** — wire from the bundled L1 index. `connectionType` (a connection type) marks a node that takes a connection, and `connectionName` is that type's standard name. Such a node is **hidden** until the standard name finds an active connection of the type for the caller, with `note` pointing at `list_integrations`. Write `"connection": "<connectionName>"` (or another name the user holds) in the node's config. |
| `describe_component` | `{name}` | Full service definition (the L2 schema), plus `credentials: {status, connectionType, connectionName, scopes, setup}` for a node that takes a connection (`scopes`: the settings the connection narrows). Never a value. |
| `resolve_config` | `{provider, config?}` | `{ok, provider, resolved, paths, params, paramKeys, hint?}` — what a component config actually becomes at load: schema defaults applied, the selected branch flattened; omit `config` for defaults. `paths` maps each key to where it is stored; `paramKeys` (with a `hint`) names the per-call parameters. A config that does not fit the schema is an error naming the key. |
| `validate_pipeline` | `{pipeline}` (inline object) | `{ok, errors, warnings, credentials}` — the compiler. Zero errors before any run, and every `credentials` entry `bound` (see Integrations / credentials). A deprecated setting or choice in use is a warning. |
| `describe_pipeline` | `{pipeline}` | Static per-node summary (preflight aid, not a gate). |

## Execution

| Tool | Input | Result / semantics |
|---|---|---|
| `run_pipeline` | `{pipeline, inputs?, ttl?, use_existing?, source?, threads?, pipelineTraceLevel?}` | `{ok, address, reused, projectId, source, result?}`. Inline pipeline **only** (no filepath). With `inputs` it is a **one-shot**: the string is sent, `result` comes back inline, and the token is finished — don't poll it. `reused: true` means the engine answered with a run you already had (same configuration; with `use_existing`, same `project_id`). `use_existing` onto a live run of a **different** pipeline is refused (`BadRequest`, nothing sent): call without it, or `terminate` that run. **Keep `projectId` + `source`**: they key the log tools. `pipelineTraceLevel?`: `none\|metadata\|summary\|full`, server default `summary`. |
| `run_dropper_pipe` | like `run_pipeline` (incl. `pipelineTraceLevel?`), minus `inputs` | `{ok, address, reused, upload_url, dropper_url, projectId, source}`. The pipeline's source must take data (dropper, webhook, chat); a self-running source (scan, listener) or a Tools endpoint is refused (`BadRequest`) and the run it started is terminated. Out-of-band file ingress: multipart-POST files to `upload_url` with **no credential** (it is the MCP server's one-time `/mcp/upload/<nonce>` link, bound to the task and billed to the caller; the response carries the next link and a used, terminated or foreign nonce answers `404`), or hand the user `dropper_url` (browser drag-drop; the address, no credential). |
| `send_data` | `{address, input}` | Sends to a running task; result inline. `input` is a **string** — serialize JSON; there is no chat operation (chat pipelines → SDK fallback). |
| `send_files` | `{address, files: [path]}` | **Local (loopback-bound) engines only** — paths on the engine host's filesystem. Deployed engines don't list it and refuse it (`Unavailable`); use `run_dropper_pipe`. A file the task refused makes the call `ok: false`, `UploadFailed`, the server's reason per file in `message`. |
| `terminate` | `{address}` | Stops the task. |

## Visibility

| Tool | Input | Result |
|---|---|---|
| `monitor` | `{address, timeout? ≤300, interval?}` | Bounded poll, returns a snapshot: `{ok, state, state_label, completed, terminal, status, counts: {completedCount, failedCount, totalCount}, errors, warnings, polls, poll_timed_out?}`. `terminal: true` means done; `poll_timed_out: true` means the *poll* hung, not the task. |
| `list_running_pipelines` | — | `{ok, tasks, count}`. |

## Run logs (DVR — the debugging evidence)

All keyed by `(projectId, source[, teamId])` **returned by `run_pipeline`/`run_dropper_pipe`** —
never by task token. Omit `teamId` for your own runs of pipelines you sent. Works for past and live runs.
Retention: 30 days (an age limit; byte or segment-count budgets may evict sooner), evicted on segment seal (no background sweeper for idle streams; there is no MCP log-delete tool — delete via SDK `client.log.delete()` or bucket lifecycle policies). A run whose chapter says `traceLevel` `none` has
chapters/console but usually **empty traces**.

| Tool | Purpose |
|---|---|
| `log_chapters` | Run/chapter listing — find the run. |
| `log_read` | Paged events (≤200 events / 1 MiB per page, cursor to continue). |
| `log_traces` | Per-object trace summaries (1–50, default 20). |
| `log_trace` | One object's full node/lane trace — the per-node enter/leave evidence. |

## Capability

| Tool | Purpose |
|---|---|
| `store_read` | `{path}` → `{ok, path, content}`. Text only, inline and uncapped — prefer `store_stat` + `store_get_url` for big objects. |
| `store_list` | `{path?}` (default `''` = root) → `{ok, path, listing}`. |
| `store_stat` | `{path}` → `{ok, path, stat}` — exists, type (`file\|dir`), size, modified. |
| `store_get_url` | `{path, expires_in?, download_name?}` → `{ok, path, url, expires_in}`. Signed URL — artifact-by-reference for large results. |
| `save_template` | `{template_id, pipeline}` → `{ok, template_id}`. Gate D "save to cloud". |
| `load_template` | `{template_id}` → `{ok, template_id, pipeline}`. |
| `deploy_add` | `{pipeline, comment?, deploy_to?}` → `{ok, artifact, deployment?}`. Gate D "publish": registers the pipeline (needs `name` + `project_id`) as the next immutable version → `artifact.version`. Runs nothing by itself; a failed call may still have registered a version — check `deploy_versions` before retrying. |
| `deploy_to_team` | `{project_id, version, team_id}` → `{ok, deployment}`. Point a team (`team_id`, or `"@me"`) at a `version` — first deploy, promotion and rollback; revives a removed deployment. `deploy_add`'s `deploy_to` does this in the same call. |
| `deploy_list` | `{team_id?, page?, page_size?, search?, filters?, sort?}` → `{ok, deployments, count, total, page, pageSize}`. One row per (projectId, teamId); `count` is rows returned, `total` every match. |
| `deploy_status` | `{project_id, team_id}` → `{ok, deployment}` — version, state, per-source schedules, who deployed it when. |
| `deploy_versions` | `{project_id, page?, page_size?}` → `{ok, project_id, versions, count, total, page, pageSize}`. Newest first: `version`, `pipelineName`, `comment`, `publishedAt`. |
| `deploy_set_schedule` | `{project_id, source_id, schedule, team_id, ttl?}` → `{ok, deployment}`. Cron per source. To set one, `source_id` must be a source of the deployed version that runs by itself: never a request source (webhook, chat, dropper, tools), and a listener (Telegram, Discord) only with `ttl`. `"manual"` clears, on any component of the deployed version and without `ttl`. Schedules fire only while enabled. |
| `deploy_enable` | `{project_id, team_id}` → `{ok, deployment}`. Re-arms a disabled deployment's schedules. |
| `deploy_disable` | `{project_id, team_id}` → `{ok, deployment}`. The kill switch: schedules stop, manual runs refused. |
| `deploy_remove` | `{project_id, team_id}` → `{ok, deployment}`. Soft remove: leaves listings and its schedules stop firing (running tasks are not terminated); versions and audit history are kept. |

## Node authoring

| Tool | Input | Result |
|---|---|---|
| `scaffold_node` | `{name, lane_in?, lane_out?, class_type?}` (`lane_in` defaults to `text`, `lane_out` to `lane_in`, `class_type` to `lane_in`) | `{ok, name, provider, files, next_steps}`. `files` maps `nodes/<name>/...` paths to contents — it **writes nothing itself**; you write **every** returned path relative to the folder that holds the engine's `nodes/` directory (`nodes/src` in a source tree). `lane_in`/`lane_out`/`class_type` are validated against the live catalog, so an unknown value comes back as `ok: false` listing what is in service. The engine reads node manifests once at startup: restart it after writing. A node written there runs only on that engine: RocketRide Cloud loads none and store review rejects pipelines that use one, so never scaffold one for an app headed for the store. |

## Integrations / credentials

| Tool | Purpose |
|---|---|
| `list_integrations` | Bare: per-integration readiness rows `{name, title, status, connectionType?, connectionName?}`. With `{name}`: `{ok, name, title, fields, status, setup}`, plus `connectionType`, `connectionName` and `scopes` for a node that takes a connection. Status: `connected` (the standard name finds an active connection of the type for the user), `not active` (it finds one that is disabled or needs signing in again: a run naming it is refused), `available` (it finds none), `unconfirmed` (a read failed), `unavailable here` (this server does not serve the type). Relay `setup`: the user adds a connection of that type in Settings > Agent Connections, under the standard name or one they choose, and the pipeline writes that name in the node's config, `"connection": "<name>"`. A run finds the name as the user's own, then their home team's, then the workspace's. Connection rows in a reply are `{id, name, level, status}` only. Values never transit MCP, and no reply proposes a placeholder: nothing fills a `${...}` in a pipeline. |
| `validate_pipeline` (connections) | Its result carries `credentials`: one entry per node that takes a connection, `{node, type, label, name, status: bound \| unbound \| insufficient \| unchecked, reason?, message?, level?, connection?, missing?}`. A tool error from a refused run carries `code`, and for `TASK_AUTH_REQUIRED` its `missing` entries (`{node, type, label, name, reason, level, credentialId, scopes, text}`) and a hint to write `"connection": "<name>"`. |

## Gaps the skills must compensate for (server-verified, current)

1. **`run_pipeline` does not validate first** — the skills' mandatory `validate_pipeline` +
   re-validate loop is the only guard. Never run without a clean result in hand.
2. **No cost preflight** — Gate C.5 stays a skills-side estimate and hard stop.
3. **Strings-only input, no chat tool** — serialize JSON; drive chat pipelines via the SDK.
4. **`list_components` has no lanes** — select from it if live, but **wire** from the bundled
   L1 index / `describe_component`.
5. **No `get_run_result` and none planned** — results are inline; evidence is `log_*`.
6. A known node missing from `list_components` usually means its integration isn't configured —
   check `list_integrations` before concluding it doesn't exist (the bundled index still lists it).
