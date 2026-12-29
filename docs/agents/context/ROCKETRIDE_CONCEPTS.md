---
description: "The shared RocketRide model for agents: apps, pipelines and components, the workspace, the connection and credentials, and the deploy and publish lifecycle."
---

# RocketRide Concepts — the shared model

Everything in this file is true across the whole platform — apps, pipelines,
and every artifact you deploy. The vertical guides (ROCKETRIDE_PIPELINES.md,
ROCKETRIDE_APPS.md) assume you know this file.

## The solution model

A person uses an **app**. The app runs **pipelines**. Pipelines compose
**pipeline components**. Three layers, three contracts between them:

```text
person ──> app (React, shell UI) ──> pipeline (.pipe, runs on the server)
                                          └──> pipeline components (catalog)
```

- The **app ↔ pipeline seam** is the SDK: the app bundles the pipeline's
  `.pipe` JSON, starts it with `client.use({ pipeline })`, holds the returned task
  token, and talks to the running task with `send` / `chat` / file uploads
  while streaming results back through events.
- The **pipeline ↔ component seam** is the catalog: each component in a
  `.pipe` names a `provider` from the server's catalog (`getServices()`), its
  config obeys that provider's schema (`getService(provider)`), and
  connections are typed lane matches. A local checkout also keeps copies in
  `.rocketride/services-catalog.json` and `.rocketride/schema/<provider>.json`:
  a cache of what the server serves the workspace's connection, each schema
  file the node's full definition. `rocketride init` and the editor (on
  connect) fetch only the nodes that are missing or whose digest changed,
  and leave the folder holding exactly the nodes the server serves;
  `getService(provider)` is the live source.
- The **app ↔ platform seam** is the shell: apps import UI components, hooks,
  and the connection from the `'shell'` package and render inside an
  `AppLayout`.

## The workspace

A RocketRide workspace has three project directories by convention — `./apps`
(app projects), `./pipelines` (standalone `.pipe` files), and `./nodes`
(reserved for future custom pipeline components) — plus the `.rocketride/`
directory the platform maintains for you: this documentation and, in a local
checkout, copies of the component catalog and schemas and the vendored `shell`
package that apps build against. Treat `.rocketride/` as read-only; it is
refreshed by the platform.

## The connection

All client traffic — SDK, apps, CLI, monitoring — travels over **one
websocket connection speaking DAP** to a RocketRide server (default port
5565). There is no REST API surface to discover: if you find yourself
composing HTTP requests, you are off the paved road. (The one exception:
file-download URLs handed out by the platform are plain HTTP redirects.)

- **Where**: `ROCKETRIDE_URI` — your own server (`ws://host:5565`) or
  RocketRide Cloud. In apps, the shell owns the connection; use the connection
  hooks rather than constructing clients.
- **Who**: `ROCKETRIDE_APIKEY` for scripts and headless services; interactive
  cloud login (OAuth/PKCE) for people. Both end in the same authenticated
  session.
- **Secrets are connections, held server-side**: API keys for LLM
  providers, database logins and every other secret live in connections,
  kept in the server's keyring (Settings > Agent Connections). A connection
  has a type (`openai`, `postgres`), a name, an owner (a person, a team or
  the workspace), its fields, and what it allows. A node never holds a
  secret in its settings. A node that takes a connection names it in the
  pipeline file, `"config": { "connection": "OpenAI", ... }`, and a run
  looks that name up as the person's own connection of the node's type,
  else their home team's, else the workspace's. See
  ROCKETRIDE_PIPELINES.md "Connections" for the whole rule. Every
  other value is written in the node's settings, or passed per call as a
  pipeline parameter where the node marks the field as one. Nothing fills
  a `${ROCKETRIDE_...}` placeholder: it is text like any other in its
  setting (a setting that takes a number refuses it).
  A pipeline can therefore run with no local secrets at all.

### Credentials and the two-pair contract

You never construct an auth flow. A client your host hands you already
signed in needs no credentials. In a local checkout,
credentials come from `.env`. The platform maintains the workspace `.env` on
every connection, and it can hold **two variable pairs**, one per
connection the editor manages:

| Pair | Connection | Use it for |
|---|---|---|
| `ROCKETRIDE_URI` / `ROCKETRIDE_APIKEY` | The **development** server (local engine, docker, or cloud) | Running, validating, iterating: `use()`, `send`/`chat`, uploads, monitors, the app dev loop |
| `ROCKETRIDE_DEPLOY_URI` / `ROCKETRIDE_DEPLOY_APIKEY` | The **deployment target** | Lifecycle verbs: `deploy.*` (versions, schedules, run history), `publishApp`/`submitApp`/review, build logs |

The rules:

- **A key you pass in code wins over `ROCKETRIDE_APIKEY`.** Both SDKs send
  the `login()`/`connect()` credential, else a key given later with
  `set_env()`/`setEnv()`, else the credential the client holds
  (seeded by the constructor `auth`, updated after each successful login),
  else `ROCKETRIDE_APIKEY` from the environment; an empty value counts as not
  given. So a client built with the deploy key sends the deploy key even
  when `.env` also holds the development key.
- **Build clients from the pair that matches the verb family** — the two
  servers can be different machines (local dev engine, cloud deploy target).
- **Deploy only to a configured target.** A client your host hands you
  already signed in deploys to the server it is connected to. With `.env`,
  the deploy pair is the target. If `ROCKETRIDE_DEPLOY_*` is absent, `.env`
  configures no deployment target, so never deploy or publish to the
  development pair as a guess. Ask the user to pick a target only when none
  is configured.
- **Both credentials are ordinary keys to you.** A cloud connection's value
  is the same persistent key the editor itself connects with; usage is
  identical to a self-hosted key. On an authentication error, do not retry
  or invent a flow — tell the user to sign in again (in a local checkout,
  reconnecting in the editor rewrites `.env`).
- **Never copy `.env` credentials into CI or anything long-lived.** Headless
  automation (CI smoke tests, external schedulers, monitoring daemons) uses
  a key minted in Account → Keys, stored in that system's own secret store.

Mixed topology (local dev, cloud deploy) changes semantics, not just
addresses: a deployed artifact is self-contained payload and may not assume
local resources exist on the deploy server; schedules run on the **deploy
server's** clock and find the connections their nodes name on **that**
server, starting at the level the pipeline was published on (never your
local `.env`); and task tokens returned
by lifecycle verbs belong to the deploy server — monitor those runs with a client on the deploy pair.

## Artifact lifecycle — deploy, publish, version

The same lifecycle vocabulary applies to every artifact kind the platform
serves (apps today, pipelines on the same rail, custom components in the
future). Learn it once:

- **Deploy** — copy an artifact to the server as the **next immutable
  registry version** (an integer: v1, v2, …). Deploying binds nothing and
  changes nothing a user sees. For apps the server also *builds* the deployed
  source; a failed build leaves the version unservable, with a build log to
  read. The registry version is not your semver — your package's display
  version rides along as metadata. A **pipeline deploys per `.pipe`**: the
  file itself (what runs) plus what its root `store` block names — the store
  listing (`tagline`, `categories`, `tags`, `icon`, `readme`, `links`,
  `mode`, `billing`; `project_id`, `name` and `description` stay at the
  pipe's root). `icon` and `readme` are paths relative to the pipe file, and
  the pack carries them with every file the README references, laid out as
  they sit beside the pipe; two pipes in one folder are two pipes and may
  share files. Every pipeline carries the block when it is deployed (a version
  stored by an earlier release can lack it): `rocketride pipe
  new` writes it, and a pipe deployed without one (`rocketride deploy add
  <pipe>`, the DEPLOY card, a pipeline dict sent to `deploy.add`) gets the
  default block. `icon` is optional: a pipeline without one leaves it
  unset. A short id is one thing per
  developer id across apps, pipes and nodes: the first deploy fixes the
  kind, and version numbers are never reused.
  The server records what each version uses: for every node that takes a
  connection, the connection's type and name, the node's scoped settings,
  and whether it is a platform node. It is kept in the version's metadata
  under `uses`; the author cannot set it. A pipeline (or any pipeline in an
  app's bundle) with a node that takes a connection and names none is
  refused at deploy, naming the node.
- **Publish** — bind one deployed version to one **audience rung**. The same
  verb covers first release, update, promotion, and rollback: publishing is
  *repointing*, never rebuilding. The publish reply lists, under
  `unavailable`, each connection the version uses that no active connection
  provides at that rung or above it. It warns; it does not block.
- **Rungs** — `@me` (only you), `@<team>` (a team in your org, by name in
  any case; `=team/<tid>` by id), `@org` (your active org; `=org/<oid>` by
  id; org admins publish there), `@public` (the store). Internal rungs
  serve immediately; the public rung adds a **review ladder**. The retired `@team/<name>` and `@user` are
  refused, naming their replacement. A row's `audience` (`=user/<uid>`,
  `=team/<tid>`, `@public`) is a valid target too: pass it back unchanged and
  show its `handle`.
- **Review state vs build status — two independent axes.** Review state is
  the human ladder: `private` → `submit` → `ready` (approved) or `rejected`, with a
  two-way message thread between developer and reviewer. Build status is the
  machine axis: queued → building → ok or failed. An approved version with a
  failed build still cannot serve; a green build in review still waits for a
  human.
- **Versioned serving** — published apps serve from versioned, immutable
  URLs (`/apps/<appId>/v<N>/…`); which version an audience gets moves with
  its binding. This is why rollback is instant and why two users can be on
  different versions of the same app at once.

### Scheduled execution

Deployed pipelines (and only deployed pipelines — a pipeline embedded inside
an app package can never be scheduled) can run on a schedule:

- A schedule attaches to **one source of one team deployment** — each source
  of a project schedules independently.
- **`cron` fires the start; `ttl` bounds the window.** A cron start
  (`0 8 * * 1,3,5` for Mon/Wed/Fri 08:00) plus a ttl of 25200 seconds ends
  the run after approximately seven hours with no pipeline data request.
  Each such request restarts the timer; emitted pipeline events and status
  polling do not. A late data request extends the window, so there is no
  fixed stop time. Standard crontab syntax,
  validated at set time.
- Pausing a schedule keeps its cron and ttl configured; resuming picks them
  back up. An empty schedule means manual-only.

## Vocabulary that must stay precise

| Term | Means exactly | Never confuse with |
|---|---|---|
| deploy | version an artifact into the server registry | publish |
| publish | bind a deployed version to a rung | deploy |
| registry version | server-assigned integer (v1, v2 …) | your package semver |
| review state | private / submit / ready / rejected | build status |
| build status | queued / building / ok / failed | review state |
| rung | `@me`, `@<team>` / `=team/<tid>`, `@org` / `=org/<oid>`, `@public` | an organization itself (`@org` is the rung of your active org's publications, served like the others; org admins publish there) |
| pipeline component | a node in a `.pipe` (`provider`) | UI component |
| UI component | a shell React component in an app | pipeline component |
| `.pipe` | the pipeline file format (JSON) | `client.use()` — the verb that runs one |
| task / token | one running pipeline instance and its handle | the pipeline definition |
| lane | a typed connection port on a pipeline component | React props |
| connection (of a node) | a keyring entry of one type, owner and name that a node names in its config (`"connection": "<name>"`) | the client's websocket connection to the server; a lane |

Two more rules of the road: app ids are `<developerId>.<name>` and an org can
only deploy into its own claimed developer namespace; and version URLs are
constructed by the client from the version number — if you see code minting
or requesting signed entry URLs, it predates the current platform.

## Where execution happens

- **Pipelines run on the server** — always. Your script or app is a remote
  control holding a task token, not the executor. Closing your laptop does
  not stop a server task (unless its ttl ends it).
- **There is one kind of run.** A pipeline you send (`use(spec)`, `submit`
  with a pipeline) runs as your own run on `@me`, like any run of yours.
  A call answers with what already serves that pipe for you: the same
  pipeline uses your run as it is, and another pipeline restarts your run in
  place (same control id), except your Play run, which answers as it runs
  until it ends. A call by name is resolved rung by rung (`@me`, your teams
  in team order, `@org`, `@public`): on each rung your run there answers as
  it is, else that rung's publication starts one, before any later rung is
  looked at. A call by name that names a version (`acme.docBrain:2`) is
  always answered by a run of that published version, never by a pipeline
  you sent. Only your own run is ever changed by what you send.
- **Engines are shared by shape.** An engine process is keyed by the
  pipeline's SHAPE (its nodes, wiring and source) and the version of every
  node, never by configuration, owner or app. Runs of one shape share ONE
  engine for every caller, a pipeline you send included: each caller has
  their own control, configuration, environment and billing (a run pays for
  the CPU its own requests used), and each control its own set of node
  globals inside that process. A shared engine runs on standard settings: a
  call's `threads` and `args` for a run on it are not applied and come back
  in `ignored`. The builder's Play runs on an engine of its own, where the
  task arguments and thread count apply. A source that drives itself (a
  listener or poller such as Discord, Telegram, a mailbox or a scan; any
  source that is not a webhook, chat, dropper or tools door) gets an engine
  per running pipe, paid by its owner. No node certification decides
  sharing. On a shared engine, engine-level output (bare `print`,
  counts, exit codes) goes to the operators' ops stream, never to a caller:
  debug your node with Play, on its own engine, and report to callers through
  `self.debug/warning/error`.
- **Credit and limits.** Every start and restart checks the organization's
  credit. An organization's plan sets how many runs it may have active at
  once (idle runs count until their ttl ends); a start past it is refused.
  Open source sets no limit.
- **Consent.** Before the first run of an agent or app published by another
  organization, and of any run in which a node that is not a platform node
  takes a connection, the owner of each connection it would use is asked.
  Until they allow it, the start is refused with `TASK_AUTH_REQUIRED`
  (reasons `consent_needed`, `admin_consent_needed`). A pipeline you build
  and run yourself, one published in your organization, and one published by
  RocketRide ask nothing while every node that takes a connection is a
  platform node. A run with no person behind it and the open-source server
  never ask. See ROCKETRIDE_PIPELINES.md "Connections".
- **Apps run in the browser** (or a VS Code webview) against the shell.
  During development the App Builder serves your app live with hot reload;
  deployed versions are served from the store's immutable version
  directories.
- **Long CPU work in your own script blocks its websocket** — the connection
  keepalive will kill an event-loop-starved client. The API docs' Best
  practices sections carry the load-bearing guidance; read them before
  writing tight loops around SDK calls.
