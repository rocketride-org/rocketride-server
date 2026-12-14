# Pipes

A user's app runs any pipe it can see by its address, through the execute tool that matches the pipe's permission (the most permissive of its nodes'), with text, stored files and the parameters its author exposed. Long runs finish as an MCP task or through `monitor` and the store.

## Sub-features

- `p03-pipe-permission`: a pipe runs only through the tool for its permission; a node with no permission counts as destructive; the wrong tool names the right one; a destructive pipe asks first. Body unwritten (pieces 3 and 5).
- `p04-node-permission`: every node shipped with the engine declares `permission`. Body written.
- `p11-monitor-events`: `monitor` reports a finished run from events. Body written.
- `p13-pipe-by-address`: a pipe runs by address with text, stored files and its exposed parameters. Body unwritten (piece 5).
- `p14-long-run`: a run over 45 seconds finishes as a task and through `monitor` plus `fs_read`. Body unwritten (piece 5).

## How to get to it (user POV)

- The model finds a pipe with `search`, which names its execute tool and parameters, then calls that tool with `{kind: "pipe", name: "<developerId>.<pipelineId>", args: {text, files, params}}`.

## Driving it with rrv

Preconditions:

- The redesign surface is listed and `packages/ai/src/ai/modules/mcp/runs.py` exists.
- alice has published test pipes to `@Alpha` through `ctx.sdk('alice', [{method: 'deploy.add_pipe', ...}])` from files under `ctx.scratch`.

- **Node permission (p04).** `nodes/test/test_permission.py` passes on the worktree's engine. Every `nodes/src/nodes/*/services*.json` that names a protocol has a top-level `permission` of `read`, `write` or `destructive` (`nodes-without-permission.json`); the `core/services.common*.json` property files are left out, since the engine allows only `propertyDefinitions` in them. alice's `get_services` on the SaaS engine lists each seeded node with its declared value (`listed-permissions.json`). A pipe she publishes to `@me` (webhook, `anonymize_text`, response, exposing `maskChar` and `entities`) answers `interfaces()` with the most permissive of its nodes' values, and each parameter's `tool` flag (`entities` is `false`). The seed's and an upload's own summary functions, run on the worktree's engine, carry `write` and refuse `admin` with the engine's sentence (`permission-doors.json`).
- **Permission routing (p03, to write).** Publish three pipes: echo (read nodes only), one with a write node, one with a node whose `services.json` lacks `permission` (a copy under `ctx.scratch` on the OSS engine, or a user-published node). Each runs through its tool; the other two tools answer an error naming it; the destructive one sends `elicitation/create` and a decline stops it.
- **By address (p13, to write).** Seed `rrv/in.txt` in alice's store. Run the published pipe by address with `text`, `files: ["rrv/in.txt"]` and one exposed param. The output reflects all three. A param the node marks `"tool": false` is refused by name.
- **Long run (p14, to write).** Publish a pipe that takes over 45 seconds (for example a node that sleeps; record which). Path 1: call with the SDK's task support (`client.experimental.tasks.callToolStream`) and wait for the task result. Path 2: call without tasks; the answer is "still running" with a token and an output path inside 45 seconds; `monitor` on the token returns done; `fs_read` on the output path returns the output.
- **Monitor (p11).** alice starts the echo pipe with `execute_write use` and lets one short `monitor` take its start-up events. A `monitor` (40 s) on it answers done (`ended`) when she terminates it 3 s later; `monitor` on the finished run answers at once (`gone`); on a second run, a `monitor` running while she sends one input answers done (`idle`) once that request finishes, with the run still `running`.

## Gotchas

- The TypeScript SDK's tasks API targets the 2025-11-25 tasks types; the server's tasks extension is 2026-07-28. If they don't meet, record the raw JSON-RPC the server expects and drive it directly through `session.client.request`.
- The SDK's default request timeout is 60 seconds; pass `{ timeoutMs }` to `ctx.call` for anything longer.
- A first run that uses `embedding_transformer` downloads MiniLM (about 90 MB) into `~/.cache/huggingface`.
