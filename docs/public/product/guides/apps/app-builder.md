---
title: App Builder
description: The App Builder is the workspace in the RocketRide VS Code extension that takes an app from an empty folder to a version your team can open.
---

# App Builder

The App Builder is the workspace in the RocketRide VS Code extension that
takes an app from an empty folder to a version your team can open. It owns
the work that sits between an app that runs on your machine and one your
team can use: scaffolding the project, previewing it against a real engine
while you edit, packaging it, and deploying versions you can publish, all
without leaving the editor. If you are not yet sure what an app is or
whether you need one, read [Apps](/concepts/apps) first. Switch the
RocketRide sidebar to apps mode and pick an app, or open its `<name>.rrapp`
file, and the builder opens on it.

Where a step has a command-line equivalent, it is shown after the step, so
the same loop runs from a terminal or CI.

## Before you start

- The extension, installed and signed in
  ([installation](/clients/vscode/installation)).
- Node and **pnpm**. Use pnpm, not npm: running `npm install` inside an app
  folder can corrupt the workspace layout. Dependencies install once at the
  workspace root.
- A developer id for your organization, on RocketRide Cloud. Every app id
  is `<developerId>.<name>`. Your organization claims its developer id
  once: an org admin registers it on the page RocketRide shows while the
  organization has none (connected, RocketRide and the extension's
  tool views show only that page until it is set; Settings, sign-out and
  organization switching stay available), or with the npm CLI's
  `rocketride app developer register <id>`, which talks to the deployment
  target named by `ROCKETRIDE_DEPLOY_URI` and `ROCKETRIDE_DEPLOY_APIKEY`
  (the pip CLI has no `app developer` verbs). The id is lowercase letters
  and underscores, starting with a letter; `local`, the prefix of an app
  scaffolded before registering, is reserved, so pick another id.
  Registering is an org admin's step, and permanent. The organization can
  then deploy only apps inside that namespace. A self-hosted server
  registers nothing: it publishes under the fixed id `rocketride`. The
  app's files carry only its slug: the developer id of the organization
  that deploys it is attached at deploy, so every tab works on any app.
- Public nodes only, if the app is headed for the store. Pipelines in a
  store app use the nodes that ship with the engine and custom nodes that
  are public; see
  [Adding a pipeline to your app](#adding-a-pipeline-to-your-app).

## The loop

The builder has three tabs: **Design**, **Package** and **Deploy**. Before
them comes creating the app; after that, you come back to Design and Deploy
most often.

### Create

Choose **New app** in the apps sidebar, or run **RocketRide: New App** from
the command palette. The wizard asks for a name and a template (Blank or
Dashboard) and scaffolds the app under `apps/<slug>-ui`. Always create apps
this way; a hand-made folder fails later with symptoms far from the cause.
On RocketRide Cloud your organization has its developer id before you get
here: while connected, the App Builder shows the page that registers it in
place of the wizard until an org admin has. The app's files carry only its
slug, and the developer id is attached when you deploy.

The `<name>.rrapp` file it creates holds only the app id. Opening it opens
the App Builder; the app's identity lives in `package.json`.

What you will edit:

| File | What it is |
| --- | --- |
| `package.json` | the app manifest (`appManifest`): id, name, icon, README, included folders |
| `README.md` | your listing text |
| `icon.svg` | your listing icon |
| `src/App.tsx` | the screens |
| `src/AppDescriptor.ts` | how the app presents itself to the shell |

```bash
rocketride app create reports --template Dashboard
```

Both the wizard and the command create the app in `apps/reports-ui`, with
the slug (`reports`) as its id in the files; the developer id is attached
when you deploy.

### Design

The Preview pane is the real shell, running against your connected engine,
with your app loaded inside it. Every save rebuilds and reloads. The
bundle you are previewing is a personal overlay that only you can see, and
it disappears when the panel closes or the connection drops, so
development work never reaches other users. Beside **Preview**,
**Components** is a live gallery of everything importable from `shell`; the
console, docked under the preview and opened from its toolbar, shows your
app's own console output as it runs.

Your app's state does not disappear with the bundle: what the preview saves
(`prefs`, `appState`) lives in the signed-in user's file store on the
connected engine (with **Inherit Auth** on, the preview is signed in as you
are), in a file named after the app id, and survives closing the panel.
A copy of the app opened on another server, or a working copy under a
different app id than the published app, has its own state, so edits in
one do not show in the other. Deploying a new version keeps the state. On
the same server, user and app id the two read one file but nothing syncs:
the last save wins, so finish in one, close it, then reload the other
before editing there. Files your app writes itself through the shell
connection are stored per server and user only, so a development build
and the published version on the same server share them.

:::note If the preview keeps showing a sign-in screen
With **Inherit Auth** off, an app that requires sign-in boots signed out on
purpose; turn it on to reuse your session. If it still bounces, the host
session is stale: sign out of VS Code and back in, then reload the preview.
:::

### Package

The Package tab edits the `appManifest` block in `package.json`, in side
tabs: **Identity**, **Assets**, **Build**, **Store**, **Requirements** and
**Review**. The file is the truth, so editing it by hand is fine. Verification needs no server:

```bash
rocketride app verify ./apps/reports-ui
```

### Your listing

Your listing is `README.md` and `icon.svg`, declared in `appManifest`
(`readme` and `icon`) and editable on the Package tab or by hand. Both
files must live inside the app folder. Versions are immutable, so replace
the scaffold README before your first deploy.

### Deploy

Two verbs, and they are not the same:

- **Deploy** uploads your app's source; the server builds it into the next
  immutable version. Deploying activates nothing.
- **Publish** points an audience at a version: `@me` for your own desktop,
  `@<team>` (by name) or `=team/<tid>` for a team. First release, update, and rollback are all
  the same move: repoint, never rebuild. The org rung (`@org`) is not served yet; an
  org-wide audience is a team your admin maintains.

A deploy returns as soon as the server accepts the upload; the version
can be published, and served, only once its server build finishes. The
version card shows the build's progress (`queued`, `building`, …) until
then. If the build fails, the version's state badge on the Deploy tab opens
the server's build log, with the reason at the end (so does **View build
log** on the Package tab's **Review** side tab). From the
terminal, run `rocketride deploy log <appId> <version>`. Once you publish,
**Where this app is live** on the Deploy tab shows
what a browser in each audience actually gets: `serving`, or why not
(`not serving: still building`, `not serving: build failed`, `disabled`,
`in review`). Every open App Builder updates when a build lands or anyone in your
organization publishes or disables a version.

A deploy packs the app folder plus any folders listed under
`appManifest.include`, and nothing else. Every `include` entry must exist.
The App Builder in the browser packs the app folder only: it warns that the
listed folders are left out, so deploy an app that needs them from VS Code or
with `rocketride app deploy`.

A declared icon or README must be a file inside the app folder that the deploy
carries: not a folder, an absolute path, a path with `..`, or a file under
`node_modules/` or `dist/`. **Requirements** on the Package tab names each of
these faults, and Deploy refuses the app for the same ones. That is the App
Builder in the browser. VS Code does not notice a declared file under
`node_modules/` or `dist/`: the app deploys without it. `rocketride app verify`
names it.

A deploy never carries a `.env` file or a credentials file. If the app or an
`include` folder holds one (`.env`, `.env.local`, `env.local`, `prod.env`,
`x.env.json`, `.envrc`, or the credentials files `.dev.vars` and `.netrc`),
the deploy is refused and names the file: remove it or add it to
`.gitignore`. The templates `.env.example`, `.env.sample` and `.env.template`
are fine, and so is an `.npmrc` that holds registry settings and no token; one
holding an `_authToken`, `_auth` or `_password` line is refused too, unless the
value is only an environment reference such as `${NPM_TOKEN}`. The server build does not read
`.env` files either, so `PUBLIC_*` values in one never reach the bundle.
Credentials live in Agent Connections; public build-time settings go in the
app's own source, such as a config module.

The server build uses the platform's own toolchain: TypeScript is the
platform's version, `.npmrc` files and pnpmfiles are removed, install scripts
do not run, and postcss, tailwind and babel configs are not applied. A
dependency that resolves to a local path (`link:`, `file:` or `git+file:`)
outside the build workspace fails the build. The server places the platform's
`shell` and `rocketride` packages inside that workspace, so the paths the
scaffold writes to them work.

```bash
rocketride app deploy ./apps/reports-ui --comment "first version"
```

To preview from the terminal instead of the App Builder, run `rocketride app
dev reports --open`: it serves the app, opens the preview, and updates it on
every save, whichever editor you use. Ctrl+C stops it.

Publishing happens on the Deploy tab, or from the terminal:

```bash
rocketride app deploy reports --publish @me   # deploy, wait for the build, publish to your desktop
rocketride app publish reports 2 --to @QA
rocketride app versions reports                # the version rail
rocketride app where reports                   # which audiences serve which version
```

The deploy and publish commands need a deployment target
(`ROCKETRIDE_DEPLOY_URI` and `ROCKETRIDE_DEPLOY_APIKEY`, written by
`rocketride login`) and refuse to run without one; `app create` uses the
development connection (`ROCKETRIDE_URI`) to vendor platform packages, and
`app verify` needs no connection.

## Adding a pipeline to your app

There are two ways, and they are different features. See
[Apps and pipelines](/concepts/apps#apps-and-pipelines) for the idea; this
is the how-to.

Either way, a pipeline in an app you intend to publish to the store may use
the nodes that ship with the engine, listed in the [node catalog](/nodes), and
custom nodes that are public. A custom node starts private to its author. On
RocketRide Cloud, making it public needs a RocketRide review first, as an app
does, so submit the node before, or together with, the app. A self-hosted
server has no review step. A few catalog nodes are marked
unavailable on RocketRide Cloud. No preflight checks which nodes a pipeline
names, so read your `.pipe` files before you submit.

### Inside the app: runs per user, on demand

Put the `.pipe` file in the app folder and import it. The scaffold's build
treats `.pipe` as JSON. Start it from the shell connection:

```typescript
import summarizer from './summarizer.pipe';
import { useShellConnection } from 'shell';

const { client } = useShellConnection();
const { token } = await client.use({ pipeline: summarizer });
```

Every signed-in user gets their own instance. Start it once per session and
keep the token. Calling `use()` again with the same pipeline returns the same
instance (`reused: true`), so a reload re-attaches by itself. Leave
`useExisting` off: it attaches to the user's live instance even when the
pipeline differs (ignoring the new pipeline), so after you ship an updated
`.pipe` a reloading user would keep running the old one. To run two instances for the
same user at once, give each `use()` its own `token`: it replaces the
pipeline-id segment of the run's address (`developerId.<token>.source`), one
segment of letters, digits, `_` and `-`, and is not a credential. The
instance stops by itself after about `ttl` seconds with
no pipeline data request and no pipeline activity event (`apaevt_*`).
The default is 15 minutes; `ttl: 0` disables the timeout. Status polling
and raw stdout/debugger events do not reset the timer. The check runs when
`ttl` runs out, so the stop begins within a fraction of a second after it,
never before. A data request still in flight is never stopped, and the
timer starts over when it ends, so `ttl` does not limit how long one
request runs. A request that is still waiting for its engine to start
again is not in flight yet: when the remaining idle time runs out during
that wait, the instance ends and the request fails. The token you kept no
longer names a run then: call `use()` again and retry with the token it
returns. The pipeline ships
with the app on deploy. Use this for work that happens when the user
asks for it; it is the default, and the right choice unless the pipeline is
a service shared by a whole team.

### Outside the app: shared, on a schedule

Build the pipeline as its own project and deploy it separately:

```bash
rocketride deploy add pipelines/nightly-report.pipe --comment "v1"
rocketride deploy publish <projectId> 1 --team <teamId>
```

The app does not start this pipeline. Keep the deployed pipeline's
`project_id` as a constant inside the app folder and ask the shell client
for the running task's token (`getTaskToken`) to attach to the instance
the team is running:

```typescript
// Matches `project_id` in pipelines/nightly-report.pipe (deployed separately)
export const NIGHTLY_REPORT_PROJECT_ID = 'nightly-report';
```

Do not import a `.pipe` file from outside the app folder. App Builder's
browser packer packages only files under `apps/${folder}` and does not honor
`appManifest.include`, so adding a sibling pipeline folder to `include` still
leaves an external import missing in the server build (the `include` option
applies only to CLI/workspace deploys that honor it, and packs that `.pipe`
into the app artifact). Keeping the `project_id` as a constant inside the app
lets the app build without carrying the pipeline, so deploy it on its own
whenever it changes.

When no run is active, there is no token. That is a normal state, not an
error; show the feature as offline and check again later. A cron start and
`ttl` do not define fixed opening hours: pipeline data requests extend a
scheduled run's timeout, and a manual run has no timeout.

Deployed runs do not inherit the default development idle timeout. To
limit a scheduled run, configure `--ttl`: it stops after approximately
that many seconds without a pipeline data request. Emitted events do not
reset this timer, so a long processing step can still be interrupted.
An omitted or zero `ttl` disables the timeout. `rocketride deploy run`
starts a manual run without a timeout, even when a schedule is set. A
long-lived pipeline started this way can keep running and billing until
it finishes or someone terminates it. Use a schedule with `ttl` when you
need the automatic timeout.

| | Inside the app | Outside the app |
| --- | --- | --- |
| Where the `.pipe` lives | in the app folder | its own project |
| Who runs it | one instance per signed-in user | one instance for the team |
| When it runs | when the app asks | on its schedule |
| When it stops | finishes, is terminated, or reaches its activity timeout (`ttl`) | finishes, is terminated, or reaches a scheduled run's configured timeout; manual runs have no timeout |
| How it deploys | with the app | separately, `rocketride deploy` |

## Next steps

- [Shell API](/guides/apps): hooks, the descriptor, and the manifest, when
  you code by hand.
- [CLI](/connect/cli): the full command reference.
- Building with a coding agent? The bundle the extension installs already
  contains the complete app reference; point your agent at
  `ROCKETRIDE_APPS.md`.
