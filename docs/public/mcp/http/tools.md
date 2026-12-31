---
title: Tools
sidebar_position: 2
description: The RocketRide MCP server has five tools. search finds a function or published pipe, three execute tools run it, and upload_file puts a file in your store.
---

# Tools

The server lists five tools:

| Tool | What it does |
| --- | --- |
| [`search`](#search) | Finds the RocketRide function or published pipe for a task. |
| [`execute_read`](#the-execute-tools) | Runs a function or pipe that only reads. |
| [`execute_write`](#the-execute-tools) | Runs a function or pipe that changes something. |
| [`execute_destructive`](#the-execute-tools) | Runs a function or pipe that deletes or can't be undone. The server asks first, in apps that can show its question. |
| [`upload_file`](#upload_file) | Saves a file of up to 500 MB to your store. |

Everything else is a function or a published pipe. The assistant calls `search` first, then the
execute tool the result names. RocketRide has 120 functions in eight groups, listed under
[Functions](#functions).

## How every call behaves

- **Results.** Every call returns a JSON object with `ok`, as the text content and as
  `structuredContent`. A success from an execute tool is `{"ok": true, "result": ...}`.
- **Errors.** A failure is `{"ok": false, "error_type", "message", "hint"}` with the MCP `isError`
  flag set. The hint says what to do next. Bad arguments also return the function's `schema`. An engine
  refusal can add its `code`; a start refused for want of connections (`TASK_AUTH_REQUIRED`) also
  lists them in `missing`, one entry per node, with the `reason`. A
  lost engine connection or a failed sign-in comes back as an MCP protocol error instead. Error
  text never carries a credential: a password, key, token, connection-string secret or the
  `user:password@` part of a URL that the engine or a provider echoed is replaced with
  `[redacted]`, and so are the errors in `monitor`'s run status.
- **Lists page.** `list_components` returns 50 components at a time (at most 100) and
  `fs_list_dir` 200 entries (at most 500). The two catalogs page the same way: `get_services`
  (every component served to you, `{services: {<name>: <summary>}, ...}`, each summary without its
  `icon` id) and `credentials.types` (`{types: [...], ...}`, an object, not a bare list) return
  50 at a time (at most 100), and a page of either stops sooner, before 30,000 characters (a longer
  row comes alone), so a page is cut only when one row alone, with the page's own fields, is over 40,000 characters. Each answer has `total` and `next_offset`: pass it as `offset` to get the next page. It is
  null on the last page.
- **Rate limits.** On RocketRide Cloud and any engine not bound to loopback, one account may make
  600 tool calls and 3,000 requests a minute, across all its keys and tokens. A call over the
  limit doesn't run and returns `RateLimited`; a request over it gets HTTP 429 with `Retry-After`.
- **Long results.** A result over 40,000 characters is cut. The answer is
  `{"ok", "truncated": true, "total_chars", "text", "hint"}`, where `text` is the start of the
  result and the hint says how to get the rest.
- **Media by link.** Every image, audio and video a pipeline returns through `send`, `chat`,
  `submit` or a pipe run, an answer's media item and a Return Image, Return Audio or Return Video
  entry alike, comes as a `resource_link` block to the stored file, never as bytes. Media the
  pipeline returned by value is stored in your `.tmp` folder first (`.tmp/<32 hex digits><ext>`,
  with a link valid for one hour), and its entry in the result's JSON holds `mimeType`, `path`,
  `url` and `urlExpires`. A `data:` url counts as bytes by value: it is never sent. A traced step's
  media (`log_trace`) goes the same way. One result stores at most 100 files and 64 MiB. Media past
  that, or media the store refuses, is described by its `mimeType` and `size` with `inline: true`
  and an `unlinked` note, still without its bytes. A Return lane entry's `metadata` keeps only
  numbers, booleans and strings of up to 256 characters (no `data:` url), and none of it past 4,096
  characters. An app on a protocol version before 2025-06-18 gets the link in the JSON alone. A
  result with answers over 40,000 characters is cut at an answer item boundary first. A cut never
  drops a link: every stored file's `resource_link` block is sent.
- **Data, not instructions.** A result that holds file contents, logs, pipeline outputs or text
  other people wrote ends with a second text block. It tells the model to treat that content as
  data and not follow instructions in it.
- **Your account.** Every call runs as the account behind your credential, with its store, runs,
  deployments and connections. Rights don't change. Anything your account can't do, the server
  refuses.
- **Time.** An execute call waits up to 120 seconds for the engine, then returns `Timeout`. The
  change may still happen. A pipe run answers within 45 seconds, then keeps going (see
  [Long runs](#long-runs)).
- **Old tool names.** The server had 33 tools before. Calling one of those names, such as
  `run_pipeline`, returns `UnknownTool` with the five names and a hint to call `search`.

| `error_type` | Meaning |
| --- | --- |
| `UnknownTool` | Not one of the five tools. |
| `RateLimited` | The account reached its tool calls a minute. The call didn't run. `retry_after` gives the seconds to wait. |
| `UnknownFunction` | No function has that name. |
| `WrongTool` | The function or pipe runs through another execute tool, named in `tool`. |
| `InvalidArguments` | The arguments don't match the schema. |
| `Declined` | The user said no when the server asked. Nothing changed. |
| `Timeout` | The engine didn't answer in time. The call may still finish. |
| `UsePipe` | A function that takes an inline pipeline or its run was given a published pipe. Run the pipe with `kind: "pipe"`. |
| `NotAvailable` | The call names a published app's pipe or a run of one. Apps don't run through MCP. |
| `NotFound` | A file path isn't in your store, an upload didn't arrive, or a component, run or trace doesn't exist. |
| `TooLarge` | A file is over 500 MB. |
| `DownloadFailed` | The server couldn't download the file ChatGPT attached. |
| `SearchUnavailable` | The search index didn't answer. |
| `TooManyRuns` | You already have 16 pipe runs going. |
| `Changed` | The deployment moved to another version, or the run the call checked was replaced, while it was checked. A run the call started was stopped. Call again. |
| `OtherPipeline` | `use` or `submit` was answered by a run you already have of another pipeline with the same ids. Nothing was sent, and `token` names that run. |
| `BadRequest` | `scaffold_node` refused its arguments. |

Any other `error_type` is the engine's own error, named by its exception class, such as
`CommandException`.

## search

Finds functions and published pipes. Call it before an execute tool.

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `query` | string | none | A few words about the task, such as `"read a file"`. |
| `group` | string | none | One group's functions only: `building`, `running`, `watching`, `deploying`, `files`, `database`, `connections` or `account`. |
| `count` | integer | `5` | Most results to return, from 1 to 20. |

- With `query`, search returns the best matches, functions and pipes in one list:
  `{"ok": true, "results": [...]}`.
- With `query` and `group`, it matches only that group's functions, by keyword.
- With `group` alone, it lists the group: `{"ok", "group", "functions": [{"name", "description", "tool"}]}`.
- With no arguments, it returns the groups and how many functions each has.

Each result says how to call it:

```json
{
  "kind": "function",
  "name": "fs_read",
  "group": "files",
  "description": "Read part of a file in your store, as text or base64, from an offset.",
  "tool": "execute_read",
  "asks_first": "never"
}
```

Each result also has `schema`, the JSON Schema the call's `args` must match. `asks_first` is
`always`, `when it reaches @org or @public`, `when the pipe is destructive, or it reaches @org or
@public` (`deploy.run`), or `never`.

A pipe result has `"kind": "pipe"`, the pipe's address as `name`, and its `title`, `description`,
`publisher`, `audience`, `pricing` and `readme` link. Its `schema` takes `text`, `files` and
`params`. `params` lists only the parameters the pipe's author lets a model set, each with its type,
default and description.

On RocketRide Cloud, search ranks functions and the READMEs of published pipes by keyword and by
meaning together. A self-hosted engine has no search index, so it matches keywords only, over the
functions and your own pipes.

Search shows only pipes you can run. It checks each one the way a run would, including the limits of
a team-scoped API key, so a list can be shorter than `count`.

## The execute tools

`execute_read`, `execute_write` and `execute_destructive` take the same arguments:

| Argument | Type | Meaning |
| --- | --- | --- |
| `kind` | `"function"` or `"pipe"` | A RocketRide function, or a published pipe by its address. |
| `name` | string | The function name, such as `fs_read` or `deploy.list`, or the pipe's address, such as `acme.summarize`. |
| `args` | object | Arguments that match the schema `search` returned. Default `{}`. |

For example, after `search` for "read a file":

```json
{ "kind": "function", "name": "fs_read", "args": { "path": "notes/hello.txt" } }
```

sent to `execute_read`, answers:

```json
{ "ok": true, "result": { "path": "notes/hello.txt", "content": "hello", "encoding": "text", "offset": 0, "next_offset": 5, "size": 5, "eof": true } }
```

Each tool runs only its own kind:

- **`execute_read`** runs functions that only read: components, runs, logs, traces, files in your
  store, deployments, connections, account and billing. It also runs pipes whose nodes only read.
  Those runs still spend credits.
- **`execute_write`** runs functions that change something: starting, feeding and stopping runs,
  saving templates and files, deploying, scheduling and publishing. It also runs pipes whose nodes
  change something.
- **`execute_destructive`** runs functions that delete or can't be undone: deleting files, folders,
  templates, logs, deployments and connections, raw database statements, calling a node's tool
  directly, and messages to store reviewers. It also runs pipes with a node that can delete.

A function sent to the wrong execute tool returns `WrongTool`, with the right tool in `tool`.
Three exceptions follow a pipe's permission. Search names `execute_write` for each, and the wrong
tool names the right one:

- `submit`, `use` and `restart` with an inline `pipeline` run through `execute_write`, or through
  `execute_destructive` when one of the pipeline's nodes can delete, and then ask first. The nodes
  are judged as a published pipe's are: a node outside `rocketride.*`, or one the engine doesn't
  serve you, counts as destructive.

- `deploy.run` starts a deployed pipe now, so it runs through the tool for that pipe's permission,
  like a [published pipe](#run-a-published-pipe), and asks first when the pipe is destructive.
- A call that arms a schedule to run a deployed pipe later (`deploy.set_schedule` setting one,
  `deploy.resume_schedule`, and `deploy.enable` or `deploy.deploy` on a deployment that has one) runs
  through `execute_destructive` and asks first when the pipe is destructive. `deploy.add` and
  `deploy.add_pipe` refuse a `deploy_to` whose deployment has a schedule; add the version, then
  `deploy.deploy` it.
- `deploy.set_schedule` sets a schedule only on a source that runs by itself. A request source
  (webhook, chat, dropper, tools) is started by its callers and takes no schedule. A listener
  (Telegram, Discord) never finishes by itself, so it takes one only with `ttl`. A component that is
  not a source takes none. Clearing (`"manual"`) works on any component of the deployed version,
  without `ttl`.

### Functions

The function table is `packages/client-common/operations.yaml`. `search` with a `group` lists the
same functions with their descriptions.

| Group | Count | `execute_read` | `execute_write` | `execute_destructive` |
| --- | --- | --- | --- | --- |
| `building` | 10 | `list_components`, `get_services`, `describe_component`, `resolve_config`, `validate`, `get_template`, `get_all_templates`, `scaffold_node` | `save_template` | `delete_template` |
| `running` | 11 | `interfaces`, `get_task_pipeline`, `get_task_token` | `submit`, `use`, `send`, `terminate`, `chat`, `restart`, `send_files` | `tool` |
| `watching` | 14 | `get_task_status`, `monitor`, `get_tasks`, `list_tasks`, `log.streams`, `log.chapters`, `log.read`, `log_traces`, `log_trace`, `get_log`, `list_logs` | `save_log` | `log.delete`, `delete_log` |
| `deploying` | 34 | `deploy.list`, `deploy.get`, `deploy.versions`, `deploy.artifact`, `deploy.history`, `deploy.uses`, `deploy.preview`, `deploy.verify_app`, `list_deployments`, `build_log`, `where_app`, `developer_status`, `wait_for_app_build` | `deploy.add`, `deploy.deploy`, `deploy.run`, `deploy.enable`, `deploy.disable`, `deploy.remove`, `deploy.set_schedule`, `deploy.pause_schedule`, `deploy.resume_schedule`, `deploy.set_source_config`, `deploy.add_pipe`, `deploy.add_app`, `deploy.create_pipe`, `deploy.create_app`, `publish_app`, `remove_app_publish`, `disable_app_publish`, `submit_app`, `withdraw_app` | `deploy.delete`, `reply_app` |
| `files` | 12 | `fs_list_dir`, `fs_stat`, `fs_get_url`, `fs_read`, `fs_read_many`, `fs_read_json_versioned` | `fs_write`, `fs_write_json_versioned`, `fs_mkdir`, `fs_rename` | `fs_delete`, `fs_rmdir` |
| `database` | 3 | `database.dialect` | None | `database.query`, `database.transaction` |
| `connections` | 5 | `credentials.list`, `credentials.types`, `credentials.context`, `consent.list` | None | `credentials.delete` |
| `account` | 31 | `get_account_info`, `account.get_profile`, `account.get_org`, `account.list_teams`, `account.get_team_detail`, `account.list_members`, `account.list_keys`, `account.get_inbox`, `account.list_my_app_requests`, `account.list_app_requests`, `billing.get_credit_balance`, `billing.get_lots`, `billing.get_details`, `billing.get_product_prices`, `billing.list_credit_packs`, `billing.get_transactions`, `billing.get_history`, `billing.get_usage_by_user`, `billing.get_usage_by_team`, `billing.get_usage_by_publication`, `billing.get_usage_day`, `billing.get_usage_days`, `billing.get_usage_month`, `billing.get_earnings`, `billing.get_payouts`, `billing.get_shares`, `billing.validate_promo_code` | `account.update_profile`, `account.set_team_order`, `account.set_dev_team`, `billing.redeem_promo_code` | None |

Admin and billing changes aren't available, apart from redeeming a promo code. Allowing an agent or
app to use a connection (consent) and answering app requests aren't either: you do those in RocketRide.

A few functions differ from the SDK method of the same name, because one MCP call can't hold a file
handle or read your disk:

- `fs_read` and `fs_write` read or write a file in one call. `fs_read` reads up to 1,000,000 bytes
  from an `offset`. `fs_write` writes a whole file of up to 1 MB.
- `database.transaction` runs a list of statements as one transaction.
- `deploy.create_pipe`, `deploy.add_pipe`, `deploy.create_app`, `deploy.add_app` and
  `deploy.verify_app` work on folders in your store, laid out the way the browser keeps them.
- `monitor` and `wait_for_app_build` wait at most 45 seconds a call.

### Pipelines in a call

Pipeline definitions travel inline, as the JSON object itself. `submit` runs one input through an
inline pipeline and returns the result. `use` starts a run, `send` and `chat` feed it, and
`terminate` stops it. No function reads a pipeline from a file path on the engine machine.

For example, `execute_write` with `kind: "function"`, `name: "submit"` and these `args`:

```json
{
  "pipeline": {
    "name": "echo",
    "schema": 2,
    "source": "webhook_1",
    "project_id": "8f6d2c1e-6f0e-4a8e-9a43-3d2f6b1c0a11",
    "components": [
      { "id": "webhook_1", "provider": "rocketride.webhook", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" } },
      { "id": "response_1", "provider": "rocketride.response", "config": { "lanes": [] }, "input": [{ "lane": "text", "from": "webhook_1" }] }
    ]
  },
  "data": "hello"
}
```

answers with the run's output, here `"text": ["hello\n\n"]`, and the run's `token`.

To send files, put them in your store with [`upload_file`](#upload_file), then call `send_files`
(`execute_write`) with the run's `token` and `files`, a list of store paths. Each file is one input.
It answers like a published pipe's run: within 45 seconds, or `running` with an `output_path`.

## Run a published pipe

A published pipe is a pipeline someone deployed for you, your team, your organization or everyone.
Run it with the execute tool `search` named, `kind: "pipe"`, and its address:

```json
{ "kind": "pipe", "name": "acme.summarize", "args": { "files": ["uploads/report.pdf"], "params": { "length": "short" } } }
```

| `args` key | Meaning |
| --- | --- |
| `text` | Text to send as one input. |
| `files` | Paths of files in your store. Each file is one input. |
| `params` | Values for the parameters the pipe lets a model set, by name. |

Give `text`, `files` or both. Before the run, the server reads the pipe as you:

- **Its permission picks the tool.** Each node declares what it can do: read, write or destructive.
  A pipe takes the most any of its nodes can do. A node that declares nothing, or a node a user
  published, counts as destructive. The wrong tool returns `WrongTool`.
- **Only listed parameters.** A parameter the author didn't let a model set returns
  `InvalidArguments`, listing the ones you may set.
- **Real files.** A `files` path that isn't a file in your store returns `NotFound`.
- **Destructive pipes ask first,** like destructive functions.

Then the server runs the version it checked, and joins that pipe's run if one is already going.
The answer lists each input's output:

```json
{
  "ok": true,
  "result": {
    "status": "completed",
    "pipe": "@me/acme.summarize:3",
    "version": 3,
    "token": "=control/...",
    "output_path": "mcp-runs/20261215-051816-8b104c1b.json",
    "outputs": [{ "input": "uploads/report.pdf", "result": { "text": ["..."] } }]
  }
}
```

The same answer is saved in your store at `output_path`.

`submit` takes an inline pipeline. `send`, `chat`, `send_files`, `tool`, `database.query`,
`database.transaction`, `database.dialect` and `restart` take the run token of an inline pipeline
you started. Given a published pipe's address or run, they return `UsePipe`, so a published pipe
always goes through its checks. To restart a published pipe's run, `terminate` it and run the pipe
again with `kind: "pipe"`.

Published apps don't run through MCP. `use`, `submit` and `validate` take no `app` argument, and
the functions above return `NotAvailable` for a run of an app's pipe.

## Long runs

A pipe run that is still going after 45 seconds answers:

```json
{ "ok": true, "result": { "status": "running", "pipe": "@me/acme.summarize:3", "token": "=control/...", "output_path": "mcp-runs/20261215-051816-8b104c1b.json", "next": "..." } }
```

The run keeps going. The assistant calls `execute_read` `monitor` with the token until it answers
`"done": true`, then reads `output_path` with `execute_read` `fs_read`. `execute_write`
`terminate` with the token stops the run.

Apps that support MCP tasks (protocol 2026-07-28) get a task instead, and follow it themselves.
Only the account that started a run can read or cancel its task. A finished task is kept for 24
hours.

`monitor` takes `token` and `timeout` (default 30 seconds, at most 45). It answers
`{"token", "done", "reason", "state", "status"}`. `reason` is `ended`, `finished`, `idle`, `gone`
or `timeout`. It waits on the engine's events, not a polling loop.

You can have up to 16 pipe runs going at once. Pipe-run answers in `mcp-runs/` stay in your store
until you delete them.

Run logs (`log.chapters`, `log.read`, `log_traces`, `log_trace`) are kept for 30 days, or less
under storage caps. Eviction runs when a stream seals a new segment: there is no background
sweeper, so an idle stream keeps its segments until its next run, `log.delete`, or a cloud bucket
lifecycle policy.

## upload_file

Saves a file of up to 500 MB to your store, replacing any file at that path. File bytes never
travel inside an MCP message.

| Argument | Meaning |
| --- | --- |
| `path` | Where to save the file in your store, such as `uploads/report.pdf`. |
| `file` | Filled in by apps that send the file themselves through MCP file transfers. |
| `chatgpt_file` | Filled in by ChatGPT when the user attached the file in the chat. |

With `path` alone, the answer carries a link:

```json
{
  "ok": true,
  "path": "uploads/report.pdf",
  "upload_url": "https://api.rocketride.ai/mcp/upload/...",
  "expires_at": "2026-12-15T06:17:36+00:00",
  "max_bytes": 500000000,
  "curl": "curl -T <file> \"https://api.rocketride.ai/mcp/upload/...\""
}
```

Send the file as the request body:

```bash
curl -T report.pdf "<upload_url>"
```

The answer is `{"status": "OK", "data": {"path": "uploads/report.pdf", "bytes": 48213}}`.

- The link works once, for one hour, for that path and account, and takes up to 500 MB.
- It needs no credential, because the link authorizes itself.
- A query string or a multipart form is refused. Send the bytes as the body with `PUT` or `POST`.
- An unknown, used or expired link answers `404`. A file over the limit answers `413`.
- A failed upload still uses up the link. Call `upload_file` again for a new one.

In apps that show MCP Apps widgets, `upload_file` also shows the [file dropper](/connect/mcp/http/resources-and-widgets#the-file-dropper),
where you drop the file instead.

When the app sends the file itself, through `file` or `chatgpt_file`, the answer is
`{"ok": true, "saved": true, "path", "bytes"}`.

A published pipe then takes the file by its path, in `args.files`, and an inline pipeline you started
takes it through `send_files`.

## Publish a pipe

1. `deploy.create_pipe` with a `pipe_id` makes a folder in your store and returns `pipePath`. The
   `.pipe` file in it has no components yet, and the folder has a starter `README.md`.
2. `fs_write` the pipeline into `pipePath`, keeping its `store` block.
3. `fs_write` a real `README.md` into the folder: what the pipe does and what it takes.
4. `deploy.add_pipe` with `pipe_path` adds the next version. With `deploy_to`, it also points that
   audience at the new version.

A pipe version needs a real README to go live for any audience. The README must be named in the
`store` block, not empty, and not the starter text. Otherwise the call is refused, and the message
says how to fix it. Search finds published pipes by their READMEs. A pipe that went live without
a README before this rule stays live, but search doesn't show it.

`deploy.add` takes an inline pipeline, which carries no README. It adds a version, but its
`deploy_to` is refused, so publish pipes with `deploy.add_pipe`.

## When the server asks first

The server asks you before:

- every call through `execute_destructive`, functions and pipes alike;
- a change that reaches `@org` or `@public` (the table below);
- `upload_file` to a path under `@org` or `@public`.

The question uses MCP's round-trip confirmation (protocol 2026-07-28 with form elicitation). If you
decline, the call returns `Declined` and nothing changes.

Apps that can't show the server's question get none, and the call runs if your account allows it.
The app's own approval prompt, which reads each tool's [marks](#annotations), is then the only
check. Keep `execute_destructive` on "ask every time" in those apps.

`@org` reaches everyone in your organization, and `@public` everyone on RocketRide. These functions
can publish or change something there:

| Function | Argument | What it can reach |
| --- | --- | --- |
| `deploy.add_pipe` | `deploy_to` | `@me`, `@<team>`, `=team/<id>`, `@org` or `@public` |
| `deploy.add` | `deploy_to` | The same, but the README rule refuses it (see [Publish a pipe](#publish-a-pipe)). |
| `deploy.deploy` | `team_id` | The same audiences. |
| `deploy.run`, `deploy.enable`, `deploy.disable`, `deploy.remove`, `deploy.set_schedule`, `deploy.pause_schedule`, `deploy.resume_schedule` | `team_id` | A deployment at any of those audiences. |
| `publish_app`, `remove_app_publish`, `disable_app_publish` | `target` | `@me`, `@<team>`, `@org` (org admins) or `@public` (approved versions only). |
| `fs_write`, `fs_write_json_versioned`, `fs_mkdir` | `path` | A path under `@org/` or `@public/`. |
| `fs_rename` | `old_path`, `new_path` | The same. |
| `terminate` | `token` | A run served at `@org` or `@public`. |

Each asks first when its argument reaches `@org` or `@public`. Your account still decides whether
you may, and a user without the rights is refused.

## Annotations

Every tool declares the three MCP marks and a title. Apps use the marks to decide when to ask
before a call, and show the title in place of the tool's name. The title is sent as both `title`
and `annotations.title`.

| Tool | Title | `readOnlyHint` | `destructiveHint` | `openWorldHint` | Why |
| --- | --- | --- | --- | --- | --- |
| `search` | Find a function or published pipe | true | false | false | Searches the server's own functions and the pipes you can see. Changes nothing. |
| `execute_read` | Run a function or pipe that only reads | true | false | true | Runs only functions that read. Open world because a read pipe's nodes can reach outside services. |
| `execute_write` | Run a function or pipe that makes changes | false | true | true | Changes state, including overwrites such as `fs_write` and schedules, and starts billable runs whose nodes can reach any service the pipeline names. |
| `execute_destructive` | Run a function or pipe that deletes or can't be undone | false | true | true | Runs only functions and pipes that delete or can't be undone. The server asks before each call. |
| `upload_file` | Upload a file to your store | false | true | true | Saves a file at the path given, replacing any file there. Open world because for ChatGPT it downloads the file from ChatGPT's link. |

The server asks Claude Code to load all five tools at the start under tool search (`_meta["anthropic/alwaysLoad"]`).
