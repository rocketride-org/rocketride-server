# RocketRide — The `rocketride` command line

The `rocketride` command is installed with the SDK in either language
(`pip install rocketride` or `npm install rocketride`; use `pnpm exec
rocketride` / `npx rocketride` for local installs). The two packages do not
ship the same set of commands. This table lists every command and flag that
only one package has:

| Command or flag | TypeScript (`npm`) | Python (`pip`) |
|---|---|---|
| `app dev`, `app publish`, `app unpublish`, `app disable`, `app versions`, `app where`, `app log`, `app submit`, `app withdraw`, `app reply`, `app developer status`, `app developer register` | Yes | No |
| `app verify --store`, `app deploy --publish`, `init --deploy` | Yes | No |
| `diff`, `otel` | No | Yes |

Both packages ship every other command and flag in this document, so a
recipe that uses only those ports between languages unchanged. With only
the Python package installed, run the TypeScript-only commands through
`npx rocketride`.

<!-- scripts/validate-cli-docs.py checks this table and every command in this document against both CLIs. Keep the table to commands and flags that only one package has. -->

**When to use it.** You have a shell. Prefer the command for every one-shot
lifecycle operation — validate, run, upload, store, deploy, publish,
schedule, scaffold — and write SDK code only for what the command cannot
do. It reads the workspace `.env`, works against a local engine with no
network, and needs no client configuration of any kind.

**Common options** (every command except `app verify`, `diff`, and `otel`;
`app verify` needs no connection and takes only `--json` of these, and
[Python-only commands](#python-only-commands) covers the other two): `--uri <uri>` (default:
`ROCKETRIDE_URI`, or `http://localhost:5565` when it is unset or empty), `--apikey <key>` (default:
`ROCKETRIDE_APIKEY`), and `--json [file]` — the command's entire result
as one JSON value on stdout (or written to `file`; `-` is stdout), built for scripts and
agents; failures become an `{"error": {"message", "hint"}}` envelope with
a non-zero exit. Deploy verbs (`deploy *`, `app deploy`) use the
`ROCKETRIDE_DEPLOY_*` pair instead and refuse to run without it. A variable
exported in your shell takes precedence over the same one in `.env`.
Flags are never abbreviated: write `--uri`, not `--ur`.

## The loop, as commands

| Step | Do this |
|---|---|
| Set up or refresh the workspace | `rocketride init` (first time and whenever the server changes); `rocketride login --apikey ""` when development credentials are rejected, `rocketride login --deploy --uri <uri> --apikey ""` for deployment ones (see `login` below) |
| Find components and their config fields | Read `.rocketride/services-catalog.json` and `.rocketride/schema/` — synced by `init` (and by the editor on connect); each schema file is the node's full definition as the server serves it to the workspace's connection, and `getService(name)` is the live source; there is no lookup command (ROCKETRIDE_COMPONENT_REFERENCE.md explains the shapes) |
| Validate a pipeline | `rocketride validate path/to/pipeline.pipe` (globs allowed) |
| Run a pipeline | `rocketride start --pipeline file.pipe` prints the task token; `rocketride upload files/* --pipeline file.pipe` starts, uploads, and terminates in one go |
| See what is running, stop it | `rocketride list`, `rocketride stop --token TOKEN` |
| Read run logs and traces | No CLI verb — use the SDK (`client.log`, API doc §Templates & Run Logs) or ROCKETRIDE_OBSERVABILITY.md |
| Files in the account store | `rocketride store` with `dir`, `type`, `write`, `rm`, `mkdir`, or `stat` |
| Start a new pipeline | `rocketride pipe new <id> [--name <text>]` — `pipelines/<id>/<id>.pipe` with its `store` block, `README.md` and `assets/` (no connection) |
| Deploy, publish, schedule | `rocketride deploy …` (deployment target); a pipeline deploys from its `.pipe`: `rocketride deploy add pipelines/<id>/<id>.pipe` |
| Apps | `rocketride app` with `create`, `dev`, `verify`, `deploy`, `publish`, `versions`, `where`, and more (`dev` uses the development connection; lifecycle verbs use the deployment target; the Python package has only `create`, `verify`, and `deploy`) |
| Review what changed in a pipeline | `rocketride diff old.pipe new.pipe` (Python package only) |
| Find what is slow | `rocketride profile run --token TOKEN --duration 30`, then `rocketride profile tree --token TOKEN` |

Two things the table cannot hide: component discovery is file-based, and
run logs need the SDK. Everything else in the build-validate-run-deploy
loop is a command.

## Workspace commands

- `rocketride init` — provision the workspace end-to-end: sign in (see
  `login`), sync the services catalog + schemas, vendor `shell.tgz` and
  `rocketride.tgz` into `.rocketride/`, install this documentation set and
  the CLAUDE.md stub, and ensure `.gitignore` covers `.rocketride/` and
  `.env`. Idempotent — re-run any time to refresh against the connected
  server.
- `rocketride login [--deploy] [--apikey <key>]` — (re)authenticate and
  save credentials to `.env` (and make `.env` git-ignored in the same
  step). OSS servers take an API key; saas servers open the browser to
  sign in and mint a durable personal API key. The browser tab waits
  until the key is minted, then closes itself where the browser allows it (Chrome, Edge); elsewhere
  (Firefox only lets scripts close windows scripts opened) it shows a
  RocketRide-branded "You're signed in" page, in your light/dark setting,
  with a link to the web app. A waitlisted account sees its access-queue
  notice there, and a failed sign-in (including a failed key exchange)
  shows the reason there and in the terminal. Run it whenever a command
  reports rejected credentials. Without `--apikey`, `login` first tries the
  key already in `.env`, so when that key is the rejected one, pass a new
  key with `--apikey <key>`, or pass `--apikey ""` to sign in again (or be
  prompted for a key on a self-hosted server). `--deploy` targets the
  `ROCKETRIDE_DEPLOY_*` pair. Pass the deployment server's `--uri` with it,
  because `--uri` defaults to `ROCKETRIDE_URI`, the development server. `--apikey <key>` saves that key without
  opening a browser, on either kind of server, which is how to sign in
  from CI or an agent.

## Validate

```bash
rocketride validate pipelines/ingest.pipe            # one file
rocketride validate "pipelines/*.pipe"               # a glob
rocketride validate ingest.pipe --source <id>        # override the source component id
```

Validates against the connected server without executing anything. Exit 0
when every file passes; failures name the file and the problem. Run it
after every edit to a `.pipe` file — it is the fastest health check there
is.

A file holding a number the CLI cannot read back as written is reported
invalid by both CLIs before the pipeline is sent (in `validate`, and for
the `--pipeline` file of `start` and `upload`): `NaN`, `Infinity`, a literal
that overflows (`1e400`) or a nonzero one that underflows to zero. The
TypeScript CLI also refuses an integer beyond 2^53 - 1, which it would
round; the Python CLI keeps those digits exactly.

## Task commands

```bash
rocketride list                                            # one-shot list of your active tasks
rocketride start --pipeline ./my-pipeline.pipe             # start; prints the task token and exits
rocketride upload files/*.csv --pipeline ./pipeline.pipe   # start + upload + terminate
rocketride upload files/*.csv --token TASK_TOKEN           # upload into an already-running task
rocketride stop --token TASK_TOKEN                         # terminate a task
```

- `start` options: `--pipeline <file>` (or `ROCKETRIDE_PIPELINE`; required), `--token <id>` (overrides the pipeline-id segment of the run's address, the pipeline's `project_id`, so one pipe can run twice at once; one segment of letters, digits, `_` and `-`; not a credential, and not read from `ROCKETRIDE_TOKEN`, which names an existing task), `--threads <num>` (default 4), `--args <args...>`
- `upload --pipeline` runs its own private task under a fresh pipeline id and terminates it when the upload ends
- `upload` options: `--pipeline <file>` or `--token <token>` (one required), `--threads <num>` (default 4), `--max-concurrent <num>` (default 5), `--args <args...>`
- In the Python package, `--args` takes every argument after it, flags
  included, so put the other flags first:
  `rocketride start --pipeline p.pipe --json --args a b`.

There is no live-monitor command: continuous monitoring belongs to the
platform's event monitor and server monitor apps — the CLI is one-shot,
line-oriented output by design.

## Store commands (`rocketride store ...`)

File store operations against the account cloud store:

```bash
rocketride store dir [path]                       # list directory contents (DOS-style listing)
rocketride store type <path>                      # print file contents
rocketride store write <path> --file local.bin    # upload a local file
rocketride store write <path> --content "text"    # write inline text
rocketride store rm <path>                        # delete a file
rocketride store mkdir <path>                     # create a directory
rocketride store stat <path>                      # file/directory metadata
```

All store subcommands take the common `--uri`/`--apikey` options.

## Pipeline commands (`rocketride pipe ...`)

Workspace operations on pipelines; deploying and publishing them is
`rocketride deploy`. Both packages ship the command.

- `rocketride pipe new <id> [--name <text>] [--dir <dir>] [--workspace <dir>]`
  — scaffold a new pipeline under `./pipelines/<id>/` (or `--dir`): the
  `<id>.pipe` carrying `components: []`, `schema: 2`, `project_id: <id>`, `name`,
  `description` and the default `store` block (`version: "1.0.0"`, `tagline: ""`,
  `categories: ["pipeline"]`, `tags: []`, `readme: "./README.md"`,
  `links: {}`, `mode: "free"`, `billing: { plans: [] }`), a `README.md`
  stub, and an empty `assets/` directory. The block names no icon and no
  icon file is written. `<id>` is one dot-free segment of letters, digits,
  `_` or `-`; the organization that deploys the pipeline attaches its
  developer id. Needs no connection. Refuses an existing `<id>.pipe`.

```bash
rocketride pipe new ingest --name "Document ingest"
rocketride deploy add pipelines/ingest/ingest.pipe --deploy-to @me
```

The `store` block is the pipeline's store listing, and every deployed
pipeline carries one: `rocketride deploy add` packs a pipe that has no
block with the default block added (its `readme` kept only when
`README.md` sits beside the pipe; the file on disk is not rewritten).
`icon` and `readme` are paths relative to the pipe file; `icon` is
optional, and a pipeline without one leaves it unset. The pack carries the
pipe, the declared files, and every file the README references (markdown
images and links, HTML `<img src>`), laid out as they sit beside the pipe.
A declared or referenced file that is missing, or that resolves outside
the pipe's directory, fails the deploy by name (ROCKETRIDE_PIPELINES.md,
"The `store` block").

## Agent commands (`rocketride agent ...`)

One prompt in, the answer out. Both packages ship the command.

- `rocketride agent ask <address> "<prompt>" [--source <id>] [--param name=value]... [--param-json name=<json>]... [--quiet] [--json]`
  — ask a published pipeline one question and print its answer.
- `rocketride agent ask --pipeline <file> "<prompt>" [...]` — ask a local
  `.pipe` the same question, under your own `@spec` control. With
  `--pipeline` the prompt is the only operand.

Both forms go through `submit`, the server's one-request door: nothing is
started and torn down, the control that answers expires on its own idle ttl,
and a second `ask` reuses it. The call runs until the pipeline answers or
fails — the server adds no deadline and neither does the command.

The source asked is `--source` when given, else the source segment of the
address (`acme.brief.agent_1`), else the pipeline's default. `interfaces()`
does not say which source is a published pipeline's default, so a
published pipeline with several sources needs the source named (by
`--source` or in the address); one with a single source is asked at it. A
local `.pipe` follows the server's rule: `--source`, then its `source`
field, then its one component whose `config.mode` is `Source` (several are
refused, naming them).

What the prompt is sent **as** comes from the source itself, from the lanes
its service declares: a source that reads `questions` is sent a question
(`application/rocketride-question`), one that reads `text` is sent the text,
and one that reads neither is refused by name rather than sent something it
cannot read. A source that is not caller-driven is refused too, published or
local, saying what it is: `"<name>" is a listener source: it waits on its
own channel, so a caller does not send to it`, and the same sentence for a
scan. An **Agent** source (`sourceKind: dispatched`) and a request source
are both asked normally.

`--param name=value` sets one of the parameters the pipeline exposes
(`interfaces()` lists them, and a required one must be given) to the
literal text `value`, always a string. For any other type use
`--param-json name=<json>`: the value is parsed as JSON and sent as that
type, so `--param-json timeout=30` sends the number 30, and `true`,
`null`, `[...]` and a quoted `"string"` send those types (the server
takes a scalar or a whole list as a parameter value and refuses an
object). A
`--param-json` value that is not JSON is refused, naming the option and
the entry, and so is a name given by both options. The command does not
read the parameter's declared type and does not convert: a string sent to
a number parameter is refused by the server. Repeat either flag once per
parameter.

Progress lines come from the run itself (its SSE narration) unless `--quiet`
or `--json` is given. In human mode the command prints the close body's
`answers`; a body with no `answers` prints the other results its response
nodes wrote (`text`, tables, JSON; an image, audio or video result by name
only), and only a body with no result data prints `The pipeline produced no
answer.` `--json` prints the whole close body, which is the CLI envelope and
not `Question.expectJson`. A close body that carries `error` is a failed
run: the command exits 1 in every mode, prints `The run failed: <error>` on
stderr, and under `--json` still prints the whole body.

```bash
rocketride agent ask acme.researchBrief "Research IBM Q4 and cite sources"
rocketride agent ask acme.researchBrief "Research IBM Q4" --param notifyEmail=me@example.com --param-json maxResults=5
rocketride agent ask --pipeline pipelines/brief/brief.pipe "What changed this week?" --json
```

A deployment's own stored question, on the other hand, is the schedule's:
`rocketride deploy source-config` stores it and the schedule fires it (see
the deploy commands).

## App commands (`rocketride app ...`)

The terminal twin of the App Builder. Every lifecycle verb (`deploy`,
`publish`, `unpublish`, `disable`, `versions`, `where`, `log`, `submit`,
`withdraw`, `reply`, `developer`) is a **deployment-target** verb: it
defaults to the `ROCKETRIDE_DEPLOY_URI` / `ROCKETRIDE_DEPLOY_APIKEY` pair
(`rocketride login` writes it) and refuses to run when no deployment target
is configured. `app create` reads the development connection
(`ROCKETRIDE_URI` / `ROCKETRIDE_APIKEY`) for vendoring and for the
developer id; `app verify` needs no connection.

The Python package has only `app create`, `app verify`, and `app deploy`,
and its `app verify` has no `--store` and its `app deploy` has no
`--publish`. Every other command in this section needs the TypeScript
package.

`[app]` takes an app folder, an app id (`personal.clock`), its name part
(`clock`), its folder name (`clock-ui`), or nothing — the current
directory is the app. A lone number is read as the version, so
`rocketride app publish 3` works from inside an app folder. In the Python
package, `app verify` and `app deploy` take only an app folder, and it is
required.

- `rocketride app create <slug> [--template Blank|Dashboard] [--name <text>]
  [--sidebar] [--no-status-footer] [--doc-tabs] [--workspace <dir>]
  [--no-install]` — scaffold a new app under `./apps/<slug>-ui` with the
  same scaffold as the App Builder wizard (one SDK implementation serves
  both), vendoring the platform packages from the development server. The
  files carry the slug only; the organization that deploys the app
  attaches its developer id, so the registry name becomes
  `<developerId>.<slug>` at deploy. SDK equivalent:
  `client.deploy.createApp(slug, options)` / `client.deploy.create_app`.
  Scaffolding only — nothing deploys.
- `rocketride app dev [app] [--open] [--no-auth] [--port <port>]
  [--no-install] [--workspace <dir>]` — live preview from the terminal, the App Builder's
  dev loop: runs `rsbuild dev` for the app as the preview's front door
  (local-first — the dev server proxies the shell from the development
  connection and serves the app's bundle itself) and prints the preview URL
  (`--open` opens it; opening the bare `localhost:<port>` also works — it
  redirects to the preview URL). The preview's signed-in/out state is the
  browser's own session — but the printed URL carries the workspace
  credential in its `#fragment` (never sent on the wire), so the tab opens
  already signed in; `--no-auth` hands no credentials over and clears any session the browser remembers for that origin — the preview runs the app's own first-run sign-in
  instead, and the footer's Log in button runs the real browser sign-in
  either way (the shell relays it through the server's registered web
  origin). `--port`
  overrides the app's pinned dev port. The preview
  updates on every save — edit in any editor. The preview tab is a full
  shell workspace: Home and other apps are reachable, the Switch App menu
  lists your app marked "(dev)" so you can always come back, and a hard
  reload (Ctrl+F5) boots back into your app. Ctrl+C stops the server —
  nothing to unregister, the server holds no dev state; the server is
  tethered to the command, so it never outlives it. Several editors and
  terminals can serve the same app at once: each dev server is its own
  origin, and the preview tab registers whatever origin it was opened on.
- `rocketride app verify [app] [--store] [--workspace <dir>]` — the
  no-side-effect precheck: manifest shape, id grammar, declared assets,
  include entries, and a pack dry run against the caps; `--store` adds the
  public store-submission bar (description, pricing plans). Exit 0 when
  ready, 1 with FAIL lines when not. Needs no server connection at all.
- `rocketride app deploy [app] [--comment <text>] [--publish <target>]
  [--verbose] [--workspace <dir>]` — pack the app's source (App Builder
  rules: workspace-rooted layout, `appManifest.include`, gitignore +
  baseline filtering, size caps) and deploy it as the next registry
  version; the server then builds it. `--publish @me|@<team>|=team/<tid>|@public`
  waits for that build and publishes the new version in the same command.
  Without it, deploying activates nothing.
- `rocketride app publish [app] [version] [--to <target>]` — bind a
  version to an audience: `@me` (default), `@<team>` (a team by name) or
  `=team/<tid>`, or `@public`; the retired `@team/<name>` and `@user` are refused
  (`@public` needs an approved version on a reviewing server). Without a
  version, the newest version that has not failed; it waits for that
  version's build first.
- `rocketride app unpublish [app] --from <target>` / `app disable [app]
  --from <target>` — stop serving to an audience (unpublish hides the
  binding; disable keeps it listed, switched off — publishing again
  re-enables it). Versions and history survive both.
- `rocketride app versions [app]` — the version rail, newest first:
  version, app version, review state, build status, and live audiences.
- `rocketride app where [app]` — which audiences serve which version.
- `rocketride app log [app] [version]` — a version's server build log
  (default: the newest version).
- `rocketride app submit [app] [version]` / `app withdraw [app] [version]`
  — enter or leave public store review (submit waits for the version's
  server build first); `rocketride app reply [app] [version] -m
  <text>` posts on the review thread.
- `rocketride app developer status` / `app developer register <id>` —
  your organization's developer id (the `<developerId>` in every app id);
  registering is an org-admin step.

```bash
# The whole loop, from a fresh workspace
rocketride login
rocketride app create clock
rocketride app dev clock --open                # live preview; edit, save, watch it update; Ctrl+C to stop
rocketride app deploy clock --publish @me      # waits for the server build, then publishes
rocketride app versions clock
rocketride app where clock

# CI: precheck, then deploy the packed source as the next registry version
rocketride app verify ./apps/reports-ui
rocketride app deploy ./apps/reports-ui --comment "ci: $GITHUB_SHA"
```

## Deploy commands (`rocketride deploy ...`)

Deployment-target verbs (the `ROCKETRIDE_DEPLOY_*` pair), following the
platform vocabulary — **deploy** = version to the server's registry,
**publish** = bind a rung to a version. Every `--team` / `--deploy-to`
takes `@me` (your personal space), `@public` (the store: a `ready`
version, which on a server that reviews means approved), `@<team>` (a team
by name, in any case), or `=team/<tid>` (a team by id, as a row's `teamId`
carries it). A bare team id is refused, and so are the retired
`@team/<name>` and `@user`. `deploy interfaces` takes no `--team`: root the
address instead (`@Production/acme.docBrain`), or leave it bare to let your
team order decide. Output shows each row's handle (`@me`, `@<team>`,
`@public`; `--json` keeps `teamId` and adds `teamName`). An unnamed
pipeline deploys under its file name.

```bash
rocketride deploy add pipelines/ingest/ingest.pipe --comment "v2 parse" [--deploy-to <team>]   # next registry version from ONE .pipe: the pipe plus the readme, icon and README-referenced files its store block names; a folder argument is refused (--kind pipe|node; --deploy-to also points a team at it in the same call)
rocketride deploy publish <projectId> 3 --team <team>             # point the team at version 3
rocketride deploy list                                              # deployments overview
rocketride deploy get <projectId> --team <team>                   # one deployment's state + schedules
rocketride deploy versions <projectId>                              # registry versions
rocketride deploy artifact <projectId> <version>                    # fetch one registry version's artifact JSON
rocketride deploy interfaces <address>                              # the callable nodes of the publication that answers the address (a rooted one, @<team>/..., reads one rung), by classType (no engine started)
rocketride deploy history <projectId>                               # deploy/publish audit trail
rocketride deploy failures <projectId> [version]                    # why the deployed engine failed or its schedule was refused: when, version, kind and sentence, then the real text (only when the failed run was the publishing side's own) or who started it; readable by an org admin, or, for a caller with task.monitor on some team, by the version's publisher or by a caller with task.monitor on a team someone else pointed at the deployment
rocketride deploy run <projectId> <sourceId> --team <team>        # run now; no run window: ends when the pipeline finishes or is terminated; a request source (webhook, chat, dropper, tools) is refused
rocketride deploy schedule set <projectId> <sourceId> "0 9 * * 1-5" --team <team> --ttl 32400   # a request source is refused; a listener (telegram, discord) needs --ttl
rocketride deploy schedule pause <projectId> <sourceId> --team <team>
rocketride deploy schedule resume <projectId> <sourceId> --team <team>
rocketride deploy schedule preview "0 9 * * 1-5"                    # validate a cron + next firings
rocketride deploy source-config <projectId> <sourceId> --team <team> --trace-level summary --debug-out   # per-source run settings (none|metadata|summary|full); a flag left out keeps its current value
rocketride deploy source-config <projectId> <sourceId> --team <team> --payload "Brief me" --param notifyEmail=me@example.com --param-json maxResults=5   # what every firing of a dispatched (Agent) source asks: --param stores text, --param-json stores the JSON value's type, and together they replace the stored values; --clear-params stores none (not with --param or --param-json); none of the three keeps the stored values
rocketride deploy log <appId> <version>                             # read an app version's build log (or: rocketride app log)
rocketride deploy enable|disable|remove <projectId> --team <team>
rocketride deploy delete <projectId> <version> [--yes]                # delete one deployed version from the server (apps and pipes); refused while a rung pins it, it is in review, or its build runs; confirmed on a terminal, --yes elsewhere; the number is never reused
```

A run-now, a schedule and a call by name that starts a team pipe whose source runs on its own (a listener or a scan) all need `task.control` on that team; calling a request source (a webhook, a chat, tools) by name needs `task.data`.

Every verb here fronts a `client.deploy.*` SDK method — prefer the API in
application code; the CLI is the one-shot form for terminals, CI, and
quick lifecycle operations (all verbs support `--json`).

## Profile commands (`rocketride profile ...`)

Where does the time go? `--token <token>` profiles a running pipeline's
engine subprocess, where its nodes run; the token is the one `start`
prints and `list` shows. Without `--token` the server process itself is
profiled; unlike the task commands, `--token` here does not default to
`ROCKETRIDE_TOKEN`.

```bash
rocketride profile start --token TOKEN [--session NAME]   # start, return at once
rocketride profile stop --token TOKEN                     # stop; results stay readable
rocketride profile run [--token TOKEN] [--duration 30]    # start, wait for Ctrl+C or --duration, stop
rocketride profile status [--token TOKEN]                 # active session, or whether a report exists
rocketride profile list [--active]                        # the same for the server process and every task
rocketride profile report [--token TOKEN]                 # text report of the last session
rocketride profile threads [--token TOKEN]                # threads, busiest first: ID, name, tid, time, share
rocketride profile tree [--token TOKEN] [--thread ID] [--min-pct 0.1] [--max-depth 50] [--no-include-system]
```

- `start` and `stop` need `--token`: a session on the server process ends
  when the connection that started it closes, and each command is its own
  connection. Profile the server process with `run`, which holds its
  connection until Ctrl+C or `--duration` and then stops the session.
- `report`, `threads` and `tree` read the last completed session, so run
  them after `stop` or `run`. `--thread` takes an ID from `threads`; without
  it the tree covers every thread. With no completed session, `report`
  prints `No profiling data available. Run a session first.` and exits 0,
  while `threads` and `tree` fail with the same message, exit 1.
- `tree` hides calls below `--min-pct` percent of the total time.
  `--min-pct 0` prunes nothing down to `--max-depth`, and the task answers
  nothing else while it builds the tree, so keep it to a few seconds of a
  quiet process: on one 27 s document-processing session, `--max-depth 80`
  took minutes and 8.9 GB. `--no-include-system` drops stdlib code while
  keeping the project code it calls. A function can appear under several
  callers; the profiler records caller → callee totals, not paths, so each
  copy shows its share of them and the copies add up to the function's
  totals. `report` has the exact per-function numbers.
- `--session` only names the session in the report
  (default `session_<timestamp>`).
- A task's session belongs to the server's link to that task, not to your
  connection: it outlives your CLI, and `stop --token` ends it whoever
  started it. A colleague's `stop` therefore pulls the session out from
  under a running `run`, which waits out its Ctrl+C or `--duration` as
  usual and only then fails with `No active profiling session`, exit 1.
  Ctrl+C in `run` stops the session first; killing the command instead
  leaves it profiling until `profile stop --token TOKEN` or the task ends.

## Python-only commands

`diff` and `otel` ship with the Python package only.

```bash
rocketride diff old.pipe new.pipe                # semantic diff: nodes, edges, config; canvas moves collapse to one line
rocketride diff --git HEAD pipelines/rag.pipe    # working-tree file against a git ref
rocketride diff old.pipe new.pipe --markdown     # PR-comment form (or --json)
rocketride otel --endpoint https://collector.example.com --no-metrics   # stream traces to an OTLP collector until Ctrl+C
```

- `diff` runs locally. It never connects to a server, takes no `--uri` or
  `--apikey`, and does not read the workspace `.env`. Exit 0 when nothing
  changed, 1 when something did, 2 on a usage error or an unreadable file.
  `--exit-zero` makes a run that finds changes exit 0, and
  `--include-layout` counts canvas moves as changes.
- `otel` needs `pip install 'rocketride[otel]'`. It subscribes to every
  task your API key owns and exports spans and metrics over OTLP until you
  stop it. It has no `--json`. Pass collector secrets through
  `OTEL_EXPORTER_OTLP_HEADERS`, not `--headers`, so they stay out of shell
  history. Per-component spans appear only for runs started with a
  `pipelineTraceLevel`.

The site's Python SDK guides, Pipeline Diff and OpenTelemetry Bridge,
cover every flag.

## MCP, if your harness has a client for it

Every RocketRide engine also serves the build loop as MCP tools at
`http://<host>:5565/mcp` (`https://api.rocketride.ai/mcp` for cloud):
component lookup, validation, runs, logs and traces, store, and deploy —
but not `init`, `login`, or the app verbs. Claude Code, Cursor and others
can be pointed at it; setup and the tool list are on the site under
Connect → MCP → HTTP. The command line needs none of that setup, which is
why this document leads with it.
