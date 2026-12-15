# Pipes

A user's app runs any pipe it can see by its address, through the execute tool that matches the pipe's permission (the most permissive of its nodes'), with text, stored files and the parameters its author exposed. Long runs finish as an MCP task or through `monitor` and the store.

## Sub-features

- `p03-pipe-permission`: a pipe runs only through the tool for its permission; a node with no permission counts as destructive; the wrong tool names the right one; a destructive pipe asks first; its run's token takes no input through `send` or `chat`; an app's own pipe neither starts (`use` or `submit` with `app`) nor takes input here. Body written.
- `p04-node-permission`: every node shipped with the engine declares `permission`. Body written.
- `p11-monitor-events`: `monitor` reports a finished run from events. Body written.
- `p13-pipe-by-address`: a pipe runs by address with text, stored files and its exposed parameters. Body written.
- `p14-long-run`: a run over 45 seconds finishes as a task and through `monitor` plus `fs_read`. Body written.

## How to get to it (user POV)

- The model finds a pipe with `search`, which names its execute tool and parameters, then calls that tool with `{kind: "pipe", name: "<developerId>.<pipelineId>", args: {text, files, params}}`. `interfaces` shows the same permission and parameters.
- A run still going after 45 seconds answers `{status: "running", token, output_path}`; the model calls `monitor` on the token, then `fs_read` on the output path. An app that declares the MCP tasks extension gets a task instead and polls `tasks/get`.

## Driving it with rrv

Preconditions:

- The redesign surface is listed and `packages/ai/src/ai/modules/mcp/runs.py` exists.
- Each journey has alice publish its pipes to her `@me` with a README (`deploy.add_pipe` through `ctx.sdk`, files under `ctx.scratch`), and terminates the runs it started.
- The "node with no permission" is a node alice publishes herself (`bin/py/sleep_node.py`, a fresh name per journey): its `services.json` declares no `permission`, and it sleeps the seconds its text starts with (`sleep N ...`). A node a user published counts as destructive whatever it declares, so any pipe that uses it runs through `execute_destructive`.

- **Node permission (p04).** `nodes/test/test_permission.py` passes on the worktree's engine. Every `nodes/src/nodes/*/services*.json` that names a protocol has a top-level `permission` of `read`, `write` or `destructive` (`nodes-without-permission.json`); the `core/services.common*.json` property files are left out, since the engine allows only `propertyDefinitions` in them. alice's `get_services` on the SaaS engine lists each seeded node with its declared value (`listed-permissions.json`). A pipe she publishes to `@me` (webhook, `anonymize_text`, response, exposing `maskChar` and `entities`) answers `interfaces()` with the most permissive of its nodes' values, and each parameter's `tool` flag (`entities` is `false`). The seed's and an upload's own summary functions, run on the worktree's engine, carry `write` and refuse `admin` with the engine's sentence (`permission-doors.json`).
- **Permission routing (p03).** Three pipes: echo (webhook, response: read), webhook, `filestore`, `response_json` (write), and webhook, alice's sleep node, response (destructive). `interfaces` names each permission. The other two tools answer `WrongTool` naming the right one. The read and write pipes run through theirs; the file the `filestore` node wrote is read back from `.node-storage/`. The destructive one asks through `ctx.mrtr` (2026-07-28): a decline answers `Declined` and `get_tasks` shows no run of it; an accept runs it. Then `send` and `chat` (`execute_write`) with that run's token answer `UsePipe`, naming the pipe and pointing to `kind: "pipe"` with `@me/<address>`, and an accepted `kind: "pipe"` call with that name answers with the same token (it joins the run). Last, alice deploys an app (`deploy.create_app`, its pipe written with `fs_write` under `pipelines/`, `deploy.add_app`, `wait_for_app_build`; the build takes seconds once the engine's toolchain cache exists) whose one pipe uses her sleep node. `use` and `submit` with `app: {appId, pipe, version}` answer `NotAvailable` (running published apps isn't available through MCP, plan section 2) and start no run. She then starts it outside MCP (`ctx.sdk` `use(app=...)`, as the app's UI does): `interfaces` of the token answers `rung: "spec"` with `app` naming the version, and `send` and `chat` with it answer `NotAvailable` naming the app.
- **By address (p13).** webhook, `preprocessor_langchain`, `response_documents`, exposing `chunk` (`split_1.strlen`, tool true) and `key` (`response_1.laneName`, which the response node marks `"tool": false`). Seed `rrv/in.txt` with `fs_write`. Run with `text`, `files: ["rrv/in.txt"]` and `params: {chunk: 60}`: both inputs come back cut into pieces of at most 60 characters, and without the parameter into one piece. The same answer is at `output_path` (`fs_read`). `key` is refused by name, listing `chunk`.
- **Long run (p14).** webhook, alice's sleep node, response, so `execute_destructive`. Path 2 first, on the TypeScript client (2025-11-25, no tasks, no question): `sleep 55 ...` answers "still running" with a token and an output path after about 45 seconds; `monitor` on the token answers done (`finished`) past 55 seconds; `fs_read` on the output path returns the answer. Path 1 through `ctx.tasks('alice', calls, 'carol')` (`bin/py/tasks_call.py`): the call is asked first (accept), handed a task, polled with `tasks/get` until `completed` past 45 seconds, and its result is the answer; carol's `tasks/get` and `tasks/cancel` on alice's task are refused (`task.json`).
- **Monitor (p11).** alice starts the echo pipe with `execute_write use` and lets one short `monitor` take its start-up events. A `monitor` (40 s) on it answers done (`ended`) when she terminates it 3 s later; `monitor` on the finished run answers at once (`gone`); on a second run, a `monitor` running while she sends one input answers done (`idle`) once that request finishes, with the run still `running`.

## Gotchas

- The TypeScript SDK's tasks API targets the 2025-11-25 tasks types, which the server does not offer; the server's tasks extension is 2026-07-28 (SEP-2663). The task path runs on `bin/py/tasks_call.py`: the official Python client with a `ClientExtension` that declares the extension, claims `resultType: "task"` and polls `tasks/get`, as Claude web does. Claude web itself stays a manual check (hosted apps need a public address).
- The SDK's default request timeout is 60 seconds; pass `{ timeoutMs }` to `ctx.call` for anything longer.
- A first run that uses `embedding_transformer` downloads MiniLM (about 90 MB) into `~/.cache/huggingface`.
- A user node's version is held by any run still using it, and a run that needs another version of that node waits, so each journey publishes its sleep node under a fresh name.
- A filter that calls `writeText` itself also has its input passed on, so the sleep node only sleeps.
