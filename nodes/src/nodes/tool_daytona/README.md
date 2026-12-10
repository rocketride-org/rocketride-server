# tool_daytona

A RocketRide tool node that gives each caller an ephemeral Daytona sandbox of their own for remote code, shell commands, and text-file operations.

## About Daytona

Daytona is the external sandbox service this node accesses through its Python SDK. This node creates an ephemeral sandbox for each caller and uses it for code execution, shell commands, and file transfer.

## What it does

Use this node when an agent must execute generated code or commands outside the engine host and retain files or installed packages across related tool calls. It exposes tools only, with no pipeline lanes, and creates a sandbox only when a tool first needs it. Pick it over a local execution tool when remote sandbox isolation and an automatically cleaned-up working area are required.

## As a tool

The node registers five functions. Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_daytona_1.run_code` for a node with id `tool_daytona_1`).

| Function | Description |
|---|---|
| `run_code` | Runs source code in the configured sandbox language. |
| `run_command` | Runs a shell command, optionally in a sandbox working directory. |
| `upload_file` | Creates or overwrites a UTF-8 text file in the sandbox. |
| `download_file` | Reads a text file from the sandbox. |
| `end_sandbox` | Deletes the caller's sandbox now. |

### `run_code`

`code` is required and must be a non-empty string. The function returns `exit_code`, captured `output`, and `truncated`. A Daytona SDK failure instead returns `error`, `exit_code: -1`, empty output, and `truncated: false`.

### `run_command`

`command` is required and non-empty; optional `cwd` must be a string and is passed as the sandbox working directory when non-blank. The result and failure shape match `run_code`. Use it to install dependencies, build, or invoke shell programs in the same sandbox session.

### `upload_file`

`path` and string `content` are required. The function encodes content as UTF-8, creates or overwrites the file, and returns `success` with `path`. A Daytona failure returns `success: false`, the requested path, and `error`.

### `download_file`

`path` is required and non-empty. Successful output has `content` and `truncated`; missing files and SDK failures return empty content, `truncated: false`, and `error`. When the saved sandbox has already gone before the call, finding the request's sandbox creates and saves a new, empty one first (billed like any other), and the read then reports the file missing. When the sandbox expires during the read, the read is not retried on a replacement, unlike the other stateful calls, because an empty replacement cannot recover the file.

### `end_sandbox`

Takes no arguments. Deletes the caller's sandbox, with its files and installed packages, instead of waiting for the auto-stop interval, and returns `ended` with the `sandbox_id`. `ended: false` means no sandbox was ended: either no running sandbox was found (none saved, or the saved one is no longer running, as a stopped sandbox is while Daytona deletes it; its id is forgotten), or the delete failed, reported with `sandbox_id` and `error`; after a failed delete the id is kept, so calling `end_sandbox` again retries it, and until then later calls keep using that sandbox and its files. The sandbox ended is the one the caller's saved id names: a request whose handle names an older sandbox, which expired and was replaced by another request of the caller, ends the replacement. Only after a successful end does the next call that needs a sandbox start a fresh, empty one.

## Configuration

Provide the API key (or a Daytona connection, below), then keep the defaults unless a particular sandbox workload needs a different image, language, lifetime, or output budget.

### API URL, Target Region, and Snapshot

Leave **API URL** blank to use Daytona's cloud API (`https://app.daytona.io/api`); set it only for a different Daytona endpoint. Because the node sends its API key to that endpoint, an `http://` API URL is accepted only for a Daytona on this machine (`localhost`, `127.0.0.1` or `::1`); anywhere else it must be `https://`, and the node refuses to start, in words, before the key is sent. Leave **Target Region** blank to use the organization's default target, or select a target for a specific region: a blank target is the organization's default region; the Daytona SDK then reads `DAYTONA_TARGET` if the operator passed it to tasks. **Snapshot** is also optional and is passed when creating the sandbox; use it when a known snapshot supplies the runtime state your workload requires.

### Language

This sets the sandbox language used by `run_code` and defaults to `python`. The supported configured values are `python`, `javascript`, and `typescript`. `run_command` remains the tool for shell commands regardless of this setting.

### Auto-stop (minutes)

This is how long a caller's sandbox lives without use, and it defaults to 5 minutes. Every sandbox is created as ephemeral: after this many idle minutes Daytona stops it and deletes it with its files. Until then the caller's later requests reconnect to it. Use a longer value when a caller's requests come further apart and should keep their files and installed packages. The node clamps configuration from 1 through 120 minutes, never allowing zero, because nothing else ends a sandbox its caller stopped using.

### Execution Timeout (seconds) and Max Output (characters)

Both `run_code` and `run_command` use **Execution Timeout**, which defaults to 120 seconds and is clamped from 1 through 1,200. **Max Output** defaults to 50,000 characters and is clamped from 1,000 through 1,000,000; longer command output and downloaded file content are returned only up to that cap with `truncated: true`. Increase either only when the agent needs it, because timeout limits wait time and output limits protect its context window.

## Authentication

Provide a Daytona API key in **API Key**, or leave **API Key** empty and use a Daytona connection (below).

### Agent Connections

With **API Key** empty, the node holds no key of its own: it uses the one a **Daytona** connection holds (Settings > Agent Connections > Add connection > Daytona, then choose it for the node, for yourself, your team or the workspace). The connection holds the API key and, optionally, an **API URL** (empty is Daytona's cloud API, `https://app.daytona.io/api`) and the **Target Region** the key is scoped to. The node fetches the connection when the pipeline starts and keeps its client until the pipeline ends; the key goes only to the connection's API URL, under the same `http://` rule as the node's own (only a Daytona on this machine may take it over plain `http://`). On a connection the API URL is the connection's: an **API URL** set on the node (other than Daytona's cloud API) fails the start saying so. The region is the connection's when it names one, and the node's own **Target Region** otherwise; a node **Target Region** other than the connection's fails the start. A pipeline whose node has neither a key nor a connection fails to start with a sentence naming what to do. Every pipeline saved with a key runs exactly as before and asks for no connection.

## Notes

### The caller's sandbox

The sandbox is the caller's working area, never shared with another caller of the same pipeline. The node keeps its id in the caller's node state (key `tool_daytona.sandbox.<digest of the account and sandbox settings>`), so a caller's pipelines with the same Daytona settings share one sandbox. Each request reconnects to it by that id, creates a new one when it has gone, and holds the handle only for that request; ending the request lets go of the handle and leaves the sandbox running. The saved id is kept for the auto-stop interval, restarted when a request reconnects to the sandbox and by each call that completes on it, as the sandbox's own idle timer is, so it normally expires with the sandbox. A call that fails before that refresh leaves the saved id's expiry as it was: a `download_file` of a missing file, or a call whose sandbox call raised. A refresh is only a write to the node state, though: one that fails is logged and the call's result stands, and a refresh is skipped while the saved id names another sandbox or none. In those cases the id can expire while the sandbox and its files still exist, and the caller's next request then creates a new sandbox instead of reconnecting; the old one ends at its auto-stop.

What ends a sandbox is Daytona's auto-stop, or `end_sandbox`: nothing tells the node that a caller has left. A lock prevents simultaneous tool calls of one request from creating two sandboxes, and two first requests of one caller that each create one keep the first saved and delete the other. `run_code`, `run_command`, and `upload_file` retry once on a fresh sandbox when the prior one has expired; any state from the old sandbox is gone and must be restored.

## Upstream docs

- [Daytona documentation](https://www.daytona.io/docs)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `tool_daytona.api_url` | `string` | **API URL**<br/>Daytona API endpoint. Leave empty for the default cloud (https://app.daytona.io/api); set for self-hosted Daytona. | `""` |
| `tool_daytona.apikey` | `string` | **API Key**<br/>Daytona API key (app.daytona.io → Keys). Leave it empty to use a Daytona connection (Settings > Agent Connections) instead. | `""` |
| `tool_daytona.auto_stop_minutes` | `integer` | **Auto-stop (minutes)**<br/>How long a caller's sandbox lives without use: after this many idle minutes Daytona stops it and, being ephemeral, deletes it with its files. Until then the caller's later requests reconnect to it. This is what ends a sandbox nobody uses any more. | `5` |
| `tool_daytona.exec_timeout_secs` | `integer` | **Execution Timeout (seconds)**<br/>Max seconds a single run_code/run_command call may take. | `120` |
| `tool_daytona.language` | `string` | **Language**<br/>Language runtime for run_code in the sandbox. | `"python"` |
| `tool_daytona.max_output_chars` | `integer` | **Max Output (characters)**<br/>Output longer than this is truncated before being returned to the agent. | `50000` |
| `tool_daytona.snapshot` | `string` | **Snapshot**<br/>Daytona snapshot to create the sandbox from. Leave empty for the default snapshot. | `""` |
| `tool_daytona.target` | `string` | **Target Region**<br/>Sandbox region, e.g. "us" or "eu". Leave empty for the organization default. | `""` |

## Dependencies

- `daytona` `==0.140.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_daytona)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
