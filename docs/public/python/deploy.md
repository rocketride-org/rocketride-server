---
title: "Deployments (Python SDK)"
sidebar_label: Deployments
description: "Deploy pipelines from Python: immutable versions, teams as environments, schedules, run-now and the failure history."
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
move. Deploy targets are always explicit; there is no default-team fallback. A deploy
reads the version's stored artifact first, and is refused when it is missing, changed
or cannot be read, or when another request moved the deployment to another version
than this one, or removed it, between the deploy's look at it before that read and its
last look after it. A change after that last look, in the moment before the registry
writes the pointer, is overwritten.
`add(..., deploy_to=)` makes these two checks only for `@public`: to any other target it
deploys the version it has just stored without them. Every
registry add and pointer change lands in an immutable audit history
(`deploy.history`, rows carry `seq` as the stable append-order identity).

`deploy.add` refuses a pipe with any of these faults, naming it: no format marker
(`"schema": 2`), a `$ENV[...]` macro, `nan` or an infinity, a component its node
refuses, a shape the engine refuses at every start (two components with one id, an
input, a control or a `source` naming no component), a `source` that is a number,
`true` or a non-empty list or object, or whose node is not a source (also when a
call by the address of another source would start the pipe), a `roots` that is not a
list of team or org paths (only its first 1,000 entries are checked: a bad entry after
them is refused when the pipe starts), no source any address can start, lanes nested deeper than
the engine's 64 calls (a response node makes one call itself, so at most 63 lanes
lead to it), more than 2,000 components or 10,000 lane inputs, or an invalid
`parameters` map. A wiring fault only `validate` reports (a lane a node does not
take, say) does not refuse it.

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
shared engine failed to start, stopped unexpectedly or exited with an error, a
node of it failed to start for a request, or its schedule was refused. It returns the same envelope as `deploy.history`,
newest first, and takes the same paging and filter arguments. Each row is a
history row with the action `engine_failed` and its record in `data`: `kind`,
`sentence`, and when known `text`, `startedBy`, `audience`, `source` and
`repeated` (how many more like it, of the same version, kind and sentence and with or
without `text`, were held back since the last row; one row in ten minutes is
written for each).

`text` is the engine's own text of a failed start the publishing side
started, or the server's own refusal of a scheduled run. A node that failed to
start for a request is a `failed_to_start` row with the sentence "A node failed
to start for a request" and the node's error as `text`, for a request of the
publishing side. `startedBy` stands in place of `text` on a failed start that a
caller outside the publishing team started. A crash or an error exit carries
neither. An engine that ends while the server stops is not listed.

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
scheduler uses) returning `{token, address, version}`, and `deploy.set_source_config` sets
per-source execution settings for deploy runs (trace level, debug output). A manual
run has no run window (the schedule's `ttl` applies to scheduled fires only): it
runs until the pipeline finishes or its token is terminated.

### Run a deployed source now with `deploy.run()`

A complete program that starts one deployed source now and then takes a
snapshot of the source's deploy stream in the team's run log: the traces open
and recently closed at that moment. The snapshot is not limited to this run: it
can include earlier runs and miss traces this run writes later. To follow the
new run, keep reading the session. The deployment must be enabled, and the
source must be a scan or listener source: a request source (webhook, chat,
dropper, tools) is refused by name.

```python
import asyncio
import os

from rocketride import RocketRideClient


async def main():
    async with RocketRideClient(uri='https://api.rocketride.ai', auth=os.environ['ROCKETRIDE_APIKEY']) as client:
        project_id = 'proj-1'
        source_id = 'files_1'
        # A row's teamId from deploy.list() (=team/<tid> or your own =user/<uid>), passed back unchanged. The log reader refuses @public, so this example does not cover a public deployment.
        team_id = '=team/team-1'

        run = await client.deploy.run(project_id, source_id, team_id)
        print(f'started version {run["version"]} at {run["address"]}')

        # A snapshot of the team's deploy stream for this source, not only this run.
        session = client.log.open_event_stream(project_id, source_id, team_id=team_id)
        await session.seek('live')
        traces = await session.get_traces(5)
        print(f'{len(traces["open"])} traces in flight, {len(traces["closed"])} recently closed')
        session.close_event_stream()


asyncio.run(main())
```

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

## Permissions

Each mutation names the permission it needs. An org admin holds all of them on every team.

- Publishing needs the publish permission of the artifact's kind: `pipeline.publish` for a pipeline, `app.publish` for an app, `node.publish` for a node. Adding a version (`deploy.add`) needs it on at least one of your teams. Pointing a team at a version, enabling, disabling or removing that deployment, and reading what publishing to a team would use, need it on the TARGET team.
- Running needs `task.control` on the TARGET team: starting a deployed source now (`deploy.run`), setting, pausing or resuming its schedule, and changing its source settings.
- Deleting a version (`deploy.delete`) needs `task.control` on at least one of your teams.

A key made with `task.control` alone can run and schedule what is published, but cannot add a version or publish one.

Reads follow the visibility model: an org admin sees every team and every personal space; a user sees their own personal space and the teams they are a member of.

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

Pipeline deployment rows carry the composed audience (`=user/<uid>`,
`=team/<tid>`, `=org/<oid>`, `@public`) in `teamId` (replacing the retired
tilde-delimited spellings and bare team ids) alongside `audience`, `rung`, and
`handle`; pass `teamId` or `audience` back unchanged, and read `rung` and
`handle` instead of parsing `teamId`. App publication rows returned by
`where_app` carry `audience`, `rung`, and `handle` with no `teamId` (pass
`audience` back as the publish target), while `list_deployments` returns
version-rail rows without audience fields. Team names are unique per org
ignoring case, and `me`, `org`, `spec`, `public`, `team`, and `user` are
reserved team names (case-insensitive).

Apps, pipelines, and nodes share one namespace per **developer id**: every
registry name is `<developerId>.<name>` (one short id per org, with a fixed
kind), so publishing a pipe under an app's short id in the same org (or the
reverse) is refused. Inside a `.pipe` file, `project_id` holds only the short
`<name>` without the `<developerId>.` prefix (a dotted value is rejected on
deploy).
The deployment verbs (`list_deployments`, `build_log`, `submit_app`,
`withdraw_app`, `reply_app`, `publish_app`, `disable_app_publish`,
`remove_app_publish`, `where_app`) also accept the slug alone for one of your own
apps and read it as `<developerId>.<slug>`; in an org without a developer id the
slug is used as sent.
Deploying an app, or publishing one from your own namespace, requires the org to
have claimed a developer id (pinning another organization's store app to `@me`
or `@team` does not): an org admin claims it once, permanently, with
`client.register_developer(id)` (RocketRide Cloud only), and
`client.developer_status()` reads it back. A self-hosted server registers
nothing: its namespace is `rocketride`, and `client.developer_status()` reports
that.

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
their sign-in: publish a corrected version. The 2.0 Python client drops
`DevEntry` and removes `dev` and `devEntries` from `AppManifestEntry`.

The four `deploy.`-prefixed verbs live on `client.deploy`; every other verb is a
method on the client itself (`client.list_deployments(...)`,
`client.publish_app(...)`), not on `client.deploy`.

Serving needs no verb: a version's bundle loads from the stable
`/apps/<app_id>/v<N>/remoteEntry.js` URL constructed from its registry
version number, with entitlement enforced by the serve route on every
request (registry ints ONLY, semver is display).

Full signatures: [API reference](/clients/python/reference#app-publish-ladder).

See the [Shell API guide](/guides/apps) for the app model itself.
