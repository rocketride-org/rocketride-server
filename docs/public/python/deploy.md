---
title: Deployments
sidebar_position: 4
---

# Deployments

Persist pipelines server-side and run them on a schedule. Accessed via
`client.deploy`; full method tables in the
[API reference](/clients/python/reference#deploy-clientdeploy).

## Teams as environments

`deploy.add` snapshots a pipeline as an **immutable, sha256-locked artifact
version** in the org registry; `deploy.deploy` points a **team** (the environment:
Staging, Production, …) at a version. Promotion and rollback are the same pointer
move. Deploy targets are always explicit; there is no default-team fallback. Every
registry add and pointer change lands in an immutable audit history
(`deploy.history`, rows carry `seq` as the stable append-order identity).

`deploy.add` refuses a pipe that can never start, naming why: no format marker
(`"schema": 2`), a `$ENV[...]` macro, `nan` or an infinity, a component its node
refuses, a shape the engine refuses at every start (two components with one id, an
input, a control or a `source` naming no component), no source any address can
start, lanes nested deeper than the engine's 64 calls, more than 2,000 components or
10,000 lane inputs, or an invalid `parameters` map. A wiring fault only `validate`
reports (a lane a node does not take, say) does not refuse it.

```python
result = await client.deploy.add(my_pipeline, comment='v2 prompt fix')
await client.deploy.deploy('proj-1', result['artifact']['version'], '@Staging')
await client.deploy.set_schedule('proj-1', 'files_1', '*/15 * * * *', '@Staging')

# Promote the same version to Production later — the identical gesture.
await client.deploy.deploy('proj-1', result['artifact']['version'], '@Production')

live = await client.deploy.list()
for dep in live['rows']:
    print(dep['teamId'], dep['projectId'], 'v', dep['version'], dep['state'])
```

`add(..., deploy_to=<team>)` collapses add + deploy into one step. Listings
(`deploy.list`, `deploy.versions`, `deploy.history`, `deploy.failures`) return the standard
`{rows, total, page, pageSize}` envelope, server-paged. `deploy.list` and
`deploy.history` take an optional `team_id` to scope the listing to one team.
`deploy.artifact(project_id, version)` fetches one immutable version's pipeline
JSON, sha256-verified server-side.

## Failures

`deploy.failures(project_id, version=None)` says why a deployment failed: its
shared engine failed to start, stopped unexpectedly or exited with an error, one
of its nodes could not start for a request, or its schedule was refused. It returns the same envelope as `deploy.history`,
newest first, and takes the same paging and filter arguments. Each row is a
history row with the action `engine_failed` and its record in `data`: `kind`,
`sentence`, and when known `text`, `startedBy`, `audience`, `source` and
`repeated` (how many more like it were held back since the last row).

A `failed_to_start` row is for the whole engine, or for one node whose failed
start failed a request while the engine ran on ("A node failed to start for a
request"): the caller got the error, and the row tells the side that publishes
the pipe. A node that the server gave no connection, or that failed on one in a
run that a caller outside the publishing side started, leaves no row: the
caller's error says which to fix. An engine that ended because the server
stopped is no failure and leaves no row.

`text` is the engine's own text, or the node's error, when the publishing side
started the engine or the run, or the server's own refusal of a scheduled run.
`startedBy` stands in place of `text` when a caller outside the publishing side
started it. A crash or an error exit carries neither, and nor does a node that
failed on a connection that is, or may be, a colleague's own: its error could
name their host or user.

One server process writes at most one row in ten minutes for the same version,
kind and sentence, with text and without it counted apart.

A version's rows are readable by an org admin. Any other caller needs
`task.monitor` on at least one team, and then reads a version it published
itself, or every version of a deployment that someone else pointed (a deploy or
a rollback) at a team the caller monitors; a pointer the caller set does not
count. A version the caller may not read is answered as one that does not
exist. `deploy.history` shows the same rows without their `data`.

```python
failures = await client.deploy.failures('proj-1', 3)
for row in failures['rows']:
    print(row['at'], row['data']['kind'], row['data']['sentence'])
```

## Schedules

`deploy.set_schedule(project_id, source_id, schedule, team_id, ttl=None)` sets (or
clears with `None`/`'manual'`) one source's 5-field cron schedule.
`pause_schedule`/`resume_schedule` stop and restart a single source's firing without
touching its cron. `deploy.preview(schedule, count=None)` is **the** single cron
evaluator, validity plus next occurrences; never parse cron client-side.

What a source takes depends on its kind. A **request** source (webhook, chat,
dropper, tools) takes no schedule and no run-now: its callers start it, so
`set_schedule`, `resume_schedule` and `run` refuse it by name (clearing or pausing
a stored schedule is always allowed). A **listener** (Telegram, Discord) never
ends by itself, so its schedule needs a run window (`ttl`); its run-now runs
until stopped. A **scan** source (file system, object store, …) takes both, and
so does a source that declares no kind. A component that is not a source (a
parser, a response node) takes neither. A scan that finishes cleanly before
it is seen running (a small folder) counts as a run that started, scheduled or
run-now, not as a failure; a run that fails is reported as one.

Scheduled runs execute **as the team** (no stored user credential); their logs land
in the team's [run-log continuum](/clients/python/logs), readable by teammates via
`client.log` with `team_id`. `deploy.run(project_id, source_id, team_id)` triggers
one deployed source **now** (the same trusted, actor-free team dispatch the
scheduler uses) returning `{token, version}`, and `deploy.set_source_config` sets
per-source execution settings for deploy runs (trace level, debug output). A manual
run has no run window (the schedule's `ttl` applies to scheduled fires only): it
runs until the pipeline finishes or its token is terminated.

A run started by `deploy.run` or by a schedule keeps the version it started on.
While it runs in your personal space and another version is published there, a
call to that version of the same source is refused with `TASK_ENGINE_UNAVAILABLE`
until the run ends; on a server with one user, the same holds for `@public`.
Anywhere else it is in nobody's way: each caller has a run of their own there.

## States

| State | Meaning |
| --- | --- |
| `enabled` | Schedules fire per cron. |
| `disabled` | The kill switch (`deploy.disable`): nothing runs until enabled again. |
| `errored` | A scheduled dispatch failed, on permissions or on an unusable artifact (missing or sha256-tampered), or on a version whose deploy failed, and the scheduler stopped retrying. |
| `removed` | Soft delete (`deploy.remove`): hidden from listings, history and artifacts survive; re-deploying revives it. |

## Deleting a version

`deploy.delete(project_id, version)` removes one deployed version from the
server, apps and pipes alike, but only while nothing points at it: the call is
refused by name when any rung pins the version (unpublish it first), when it is
in the review queue (withdraw it first), or while its build is queued or
running. Every `deploy.versions` row carries `deletable`, the same check
evaluated for you. What goes is all of the version's server storage; the history
keeps the deploy line and gains a `delete` line (who, when), and the version
number is never reused, so a later deploy can never be mistaken for the deleted
one. The CLI form is `rocketride deploy delete <project> <version>`, confirmed on
a terminal and `--yes` in scripts.

A run still on the version takes no new request once the delete returns, by a
name that gives the version (`:1`) or by run id: it is refused with
`TASK_NOT_REGISTERED`. Another process of the same server refuses it once the
delete has reached it, normally a moment later. Requests already open finish. A
run of an app's own pipe is not covered: it goes on until it ends.

To use the version published in one place now, call the pipe by that place and its
name, without a version (`@me/acme.docBrain`), and go on with the run id the call
returns. That can be the id you had: a run such a call started earlier on the
same source is moved to the published version. A run is never moved when its
source, or the one that replaces it, drives itself (a listener, a scan): a call
by name that finds such a run on the old version is refused until that run ends.

## Permissions

Mutations require `task.control` on the TARGET team. Reads follow the visibility model: an org admin sees every team and every personal space; a user sees their own personal space and the teams they are a member of.

## App publish ladder

Typed wrappers over `rrext_deploy_app`: the publish ladder for RocketRide apps.
**Deploy** copies code to the server as the next immutable registry version
(`client.deploy.add`); a deployment carries the review lifecycle in its own `state`
(`private` → `submit` → `ready` | `rejected`). **Publish** binds a deployment to
an audience — `@me`, `@<team>` (a team by name) or `=team/<tid>`, or `@public` — as a pure pointer
(a pin's `audience` is a valid target too: pass it back unchanged; the retired `@team/<name>` and
`@user` are refused, naming their replacement);
repointing it covers first publish, update, promote, and rollback alike.

The review state lives on the **deployment**, not the binding: an app deploys
`private`, the developer `submit`s it, an admin approves (`ready`) or rejects
(`rejected`). A `@public` binding may only point at a `ready` deployment;
`@me`/`@team` accept any non-`failed` deployment.

App ids are partitioned by the caller org's **developer id**: every app is
`<developerId>.<name>` (globally unique), so an org can only deploy/publish
ids inside its own namespace (the platform holds `rocketride`). Deploying an app, or
publishing one from your own namespace, requires the org to have claimed a
developer id (pinning another organization's store app to `@me` or `@team`
does not): an org admin claims it once, permanently, with `client.register_developer(id)`
(RocketRide Cloud only), and `client.developer_status()` reads it back. A self-hosted
server registers nothing: its namespace is `rocketride`, and `client.developer_status()`
reports that.

The lifecycle, verb by verb: scaffold with `deploy.create_app`, pre-check with
`deploy.verify_app`, then pack and deploy with `deploy.add_app` (or the raw
`deploy.add(kind='app', data=...)` door for a zip you packed yourself). Watch
the build on the version rail (`list_deployments`, `build_log`), take a version
through store review (`submit_app`, `withdraw_app`, `reply_app`), and bind it to
an audience with `publish_app`. `where_app` shows which audiences serve which
version. `disable_app_publish` pauses a binding (its row stays visible, marked
disabled) and `remove_app_publish` drops it; both are soft, and publishing to the
audience again restores it.

The server holds the `appManifest` fields every caller's app entry carries
(`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`,
`requiredPermissions`, `authenticated`, `public`, and `configuration`, read from
`contributes.configuration` when the manifest has a `contributes` block) to their
declared types, strictly: a list of strings is a JSON list of strings, a flag is
`true` or `false`, and `mode` is `free`, `paywall` or `subscription`; a field set
to `null` counts as left out. `deploy.add_app` is refused with
`package.json appManifest cannot be deployed: appManifest.<field>: <why>`, and
`publish_app` of a version deployed before the check with
`Version <n> of <appId> cannot be published: ...`, each naming every field that
does not fit. An entry already stored that the type cannot carry is left out of
the sign-in of the users it reaches, with a server warning, rather than failing
their sign-in: publish a corrected version.

The four `deploy.`-prefixed verbs live on `client.deploy`; every other verb is a
method on the client itself (`client.list_deployments(...)`,
`client.publish_app(...)`), not on `client.deploy`.

Serving needs no verb: a version's bundle loads from the stable
`/apps/<app_id>/v<N>/remoteEntry.js` URL constructed from its registry
version number, with entitlement enforced by the serve route on every
request (registry ints ONLY, semver is display).

Full signatures: [API reference](/clients/python/reference#app-publish-ladder).

See the [Shell API guide](/guides/apps) for the app model itself.
