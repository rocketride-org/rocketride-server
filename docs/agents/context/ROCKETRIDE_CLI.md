# RocketRide — The `rocketride` command line

The `rocketride` command is installed with the SDK in either language
(`pip install rocketride` or `npm install rocketride`; use `pnpm exec
rocketride` / `npx rocketride` for local installs). The two packages do not
ship the same set of commands. This table lists every command and flag that
only one package has:

| Command or flag | TypeScript (`npm`) | Python (`pip`) |
|---|---|---|
| `app dev`, `app publish`, `app unpublish`, `app disable`, `app versions`, `app where`, `app log`, `app submit`, `app withdraw`, `app reply`, `app developer status`, `app developer register` | Yes | No |
| `deploy source-config` | Yes | No |
| `app verify --store`, `init --deploy` | Yes | No |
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
`ROCKETRIDE_APIKEY`), and `--json` — the command's entire result
as one JSON value on stdout (or written to a file with `--json=<file>`; `--json=-` is stdout), built for scripts and
agents; failures become an `{"error": {"message", "hint"}}` envelope with
a non-zero exit. A bare `--json` never takes the next argument as its
file (`rocketride validate --json a.pipe b.pipe` validates both files);
`--json -` is stdout, as `--json=-` is. A `--json=<file>` naming a local
file the command reads (a `.pipe` it validates, starts or deploys, a file
it uploads) is refused before the command runs; a store path is never one
of those, so `rocketride store type data.json --json=data.json` writes the
result to the local `data.json`. Deploy verbs (`deploy *`, `app deploy`) use the
`ROCKETRIDE_DEPLOY_*` pair instead and refuse to run without it. A variable
exported in your shell takes precedence over the same one in `.env`, even when
empty, except that a connection setting (`ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY`
and the `ROCKETRIDE_DEPLOY_*` pair) exported empty (or as whitespace alone)
counts as unset, and `.env` fills it. Whitespace around a key is never sent.
On an `https://` address or this machine the key also rides the connection as
an `Authorization: Bearer` header. Behind a proxy that injects the real key as
that header, set `ROCKETRIDE_APIKEY` to a placeholder such as `placeholder`.
Flags are never abbreviated: write `--uri`, not `--ur`.

## The loop, as commands

| Step | Do this |
|---|---|
| Set up or refresh the workspace | `rocketride init` (first time and whenever the server changes); `rocketride login --apikey ""` when development credentials are rejected, `rocketride login --deploy --uri <uri> --apikey ""` for deployment ones (see `login` below) |
| Check the setup works | `rocketride status`: server, API key and account; exit 1 with the reason when one fails |
| Find components and their config fields | Read `.rocketride/services-catalog.json` and `.rocketride/schema/` — synced by `init` (and by the editor on connect); each schema file is the node's full definition as the server serves it to the workspace's connection, fetched only when the node has no file or its digest or the server's version changed, and the folder holds exactly the nodes the server serves. A failed fetch leaves the previous file (or none) and `init` reports the catalog as incomplete (exit 1, `catalog` in its `--json` result); a linked `.rocketride` or `.rocketride/schema` is refused. Restart a local server after editing a node's definition before syncing. There is no lookup command (ROCKETRIDE_COMPONENT_REFERENCE.md explains the shapes) |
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
  the CLAUDE.md stub, install the RocketRide agent skills into
  `.claude/skills/` (Claude Code) and `.agents/skills/` (Codex, Cursor;
  `--no-skills` skips them), and ensure `.gitignore` covers `.rocketride/` and
  `.env`. Idempotent — re-run any time to refresh against the connected
  server. A working pair from `--uri`/`--apikey` or the shell is saved only
  into a `.env` with no development pair; a `.env` holding another pair is
  left as it is (`login` replaces it). Neither `init` nor `login` writes a
  key into a `.env` that git tracks.
  The catalog step fetches each node's full definition with
  `getService(name)`, only for a node with no file, a changed digest or
  server version, or a file that is not the one the sync wrote. A node that
  could not be fetched makes the run degraded: the other steps still run,
  `init` exits 1, and the `--json` result carries `initialized: false` and
  `catalog` (`{fetched, kept, removed, failed, skipped}`). Run `init` again
  to retry. A `.rocketride` or `.rocketride/schema` that is a link, is not a
  folder, or resolves outside the workspace stops `init` (at its start, or
  when the catalog step or the check before the package and docs writes
  finds it) before it writes anything more, with the same exit code and
  `catalog: {refused}` with the reason.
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
- `rocketride status` — check the development connection without changing
  anything: whether the server answers (and whether it is RocketRide Cloud
  or self-hosted, and its version), whether it accepts the API key, and
  the account, organization and team the key signs in as. Exit 0 when all
  pass; exit 1 at the first that fails (server or sign-in not answering
  within 15 seconds, the server speaks another protocol than this CLI, no
  `ROCKETRIDE_APIKEY`, key refused, account waitlisted), with the reason and
  the fix on stderr. `--json` gives `{"server": {...}, "account": {...}}`.
  It does not read the deployment pair; to check that target, with both
  of its variables exported in the shell (an empty one falls back to the
  development value in `.env`), run
  `ROCKETRIDE_URI="$ROCKETRIDE_DEPLOY_URI" ROCKETRIDE_APIKEY="$ROCKETRIDE_DEPLOY_APIKEY" rocketride status`,
  which keeps the key off the command line.

## Validate

```bash
rocketride validate pipelines/ingest.pipe            # one file
rocketride validate "pipelines/*.pipe"               # a glob
rocketride validate ingest.pipe --source <id>        # override the source component id
```

Validates against the connected server without executing anything. Exit 0
when every file passes; failures name the file and the problem. Run it
after every edit to a `.pipe` file — it is the fastest health check there
is. For each node whose connection cannot serve it, it prints
`    connection: <node>: <sentence>` under the file (a node that names no
connection, a name no connection of the node's type has for you, a
disabled connection, one that does not allow the node's value; see
ROCKETRIDE_PIPELINES.md "Connections"). A node whose connection is found
and allows it prints nothing. The `--json` report does not carry these lines.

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
- `upload` arguments are files, folders or wildcards; one that matches no file stops the command with an error naming it, before anything is uploaded. A folder leaves out hidden files and folders (names starting with `.`) and the folders under it that cannot be read, and says on stderr how many of each; a hidden file named explicitly is uploaded

A start (or upload) the server refuses because a node's connection cannot
serve it prints the `Error:` line on stderr, then one line per node:
`  <node>: <sentence>` (for example `  llm_1: no OpenAI connection called
"OpenAI" is available to you`). The CLI has no connection commands: add and
change connections in Settings > Agent Connections, or with
`client.credentials` from the SDK.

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
`store write --file` reads the local file before it opens the store file,
so a missing or unreadable local file leaves the store file as it was. A
write that is not closed is not saved: an upload cut off partway (a lost
connection) sends no commit, and the server discards a write still open
when the connection ends, so the store file keeps its previous content (a
new file is not created). Re-run the write.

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
and its `app verify` has no `--store`. Its `app deploy` takes the app folder
only (not an app id, and not the current directory by default). Every other
command in this section needs the TypeScript package.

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
  version; the server then builds it. `--publish @me|@<team>|=team/<tid>|@org|@public`
  waits for that build, publishes the new version in the same command, and
  prints the link that opens it (`Open: <web app>/?appid=<developerId>.<slug>`;
  `url` in `--json`). A failed build prints its log on stderr (with
  `--json` too) and publishes nothing. Ctrl+C during the wait exits 130
  with an error that says the version is deployed but not published.
  Without `--publish`, deploying activates nothing. It reads the
  organization's developer id before packing, and stops with nothing packed
  or uploaded when there is none (an org admin sets it once with
  `npx rocketride app developer register <id>`).
- `rocketride app publish [app] [version] [--to <target>]` — bind a
  version to an audience: `@me` (default), `@<team>` (a team by name) or
  `=team/<tid>`, `@org` (the whole organization; org admins only), or
  `@public`; the retired `@team/<name>` and `@user` are refused
  (`@public` needs an approved version on a reviewing server). Without a
  version, the newest version that has not failed; it waits for that
  version's build first, and prints the same `Open:` link as `app deploy
  --publish` (`url` in `--json`).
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
rocketride deploy add pipelines/ingest/ingest.pipe --comment "v2 parse" [--deploy-to <team>]   # next registry version from ONE .pipe: the pipe plus the readme, icon and README-referenced files its store block names; a folder argument is refused (--kind pipe|node; --deploy-to also points a team at it in the same call, says whether it is live there, and adds the `deployment` to --json)
rocketride deploy publish <projectId> 3 --team <team>             # point the team at version 3
rocketride deploy list                                              # deployments overview
rocketride deploy get <projectId> --team <team>                   # one deployment's state + schedules
rocketride deploy versions <projectId>                              # registry versions, each with its state (private, submit, ready, rejected, failed; none on a version stored before versions had one)
rocketride deploy artifact <projectId> <version>                    # fetch one registry version's artifact JSON
rocketride deploy interfaces <address>                              # the callable nodes of the publication that answers the address (a rooted one, @<team>/..., reads one rung), by classType (no engine started)
rocketride deploy history <projectId>                               # deploy/publish audit trail, every row (list, versions, history and failures read the server's pages in turn)
rocketride deploy failures <projectId> [version]                    # why the deployed engine failed or its schedule was refused: when, version, kind and sentence, then the real text (only when the failed run was the publishing side's own) or who started it; readable by an org admin, or, for a caller with task.monitor on some team, by the version's publisher or by a caller with task.monitor on a team someone else pointed at the deployment
rocketride deploy run <projectId> <sourceId> --team <team>        # run now; no run window: ends when the pipeline finishes or is terminated; a request source (webhook, chat, dropper, tools) and a component that is no source are refused
rocketride deploy schedule set <projectId> <sourceId> "0 9 * * 1-5" --team <team> --ttl 32400   # a request source and a component that is no source are refused; a listener (telegram, discord) needs --ttl; "none" clears and asks none of this
rocketride deploy schedule pause <projectId> <sourceId> --team <team>
rocketride deploy schedule resume <projectId> <sourceId> --team <team>
rocketride deploy schedule preview "0 9 * * 1-5"                    # validate a cron + next firings
rocketride deploy source-config <projectId> <sourceId> --team <team> --trace-level summary --debug-out   # per-source run settings (none|metadata|summary|full); a flag left out keeps its current value; TypeScript package only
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
