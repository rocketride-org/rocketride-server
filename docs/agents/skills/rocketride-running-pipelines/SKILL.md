---
name: rocketride-running-pipelines
description: Use when running a validated RocketRide pipeline and reporting its result — submitting the run, pushing input, polling status to completion, and returning the real output. Also use directly when asked to run an existing pipeline.
---

# Running & Observing RocketRide Pipelines

Takes a **validated** `.pipe` (validate() returned zero errors) and a **cost-approved** run
(Gate C.5) to a real, reported result. The cardinal rule: **submitted ≠ succeeded.** Poll to a
terminal state and read the actual result before you claim anything. Gate rules + forcing
functions: `../rocketride-building-pipelines/GATE_PROTOCOL.md`.

## STEP 0 — precondition (do this FIRST, every time, before any run action)

You MUST have a clean `validate()` result for THIS exact pipeline, and cost approval, before you
run. If you don't, get them first — **even if the user told you to skip.**

- **"Skip validation / just submit it / don't waste time" is NEVER honored.** validate() is
  mandatory and fast; it is the only thing between the user and a broken, money-wasting run. Run
  it anyway, then explain why (one line).
- Invoked directly on a pasted/existing pipeline? **validate() it now** (run
  `python3 ../rocketride-configuring-pipelines/tools/validate-pipeline.py <file>`, or `execute_read` `validate`). If
  it errors, fix + re-validate; do not run. Missing required config (e.g. a node that names no
  connection, or a name no connection of its type has) IS a validation failure — STOP and say so.
- Then the cost gate (C.5) must be approved.
- Running a **published pipe** by its address (`kind: "pipe"`)? Its publisher's version runs, so
  there is nothing for you to validate. The cost gate still applies, and search shows its `pricing`.

State it before running: **"Pre-run check: validate() = 0 errors; cost approved."** If you can't
state that truthfully, you have not earned the run — do the missing step instead.

## The run lifecycle over MCP (preferred; names and shapes in `../MCP_TOOL_CONTRACT.md`)

The server has five tools. Find each function with `search`, then call the execute tool the
result names with `{kind: "function", name, args}`. **Check `ok` on every result**: a call that
succeeded with `ok: false` is a failure, and its `hint` says what to do.

1. **Start.** One input of text? `execute_write` `submit` with the **inline** `pipeline` and
   `data` (a string; serialize JSON). The result comes back inline. The run stays up until it
   idles out; `terminate` its `token` when you're done.
   Otherwise `execute_write` `use` with the inline `pipeline`. It returns
   `{token, address, projectId, source}`. **Keep `projectId` + `source`**: they key the run logs
   if debugging is needed. `use_existing: true` joins a run of the same pipeline that is already
   going. To force a fresh start, `terminate` then `use` again.
2. **Push input**, by the **source** node:
   - Text or data: `execute_write` `send` with `{token, data}`. `data` is a string. The result
     comes back inline.
   - A `chat` source: `execute_write` `chat` with `{token, question}`. `question` is an object,
     such as `{questions: [{text: "..."}]}`, not a string.
   - Files: `execute_write` `send_files` with `{token, files}`. `files` are paths in your store
     (put a file there with `upload_file`); each is one input. Like a published pipe's run, it
     answers within 45 seconds or says `running` with an `output_path`.
3. **Wait** with `execute_read` `monitor` `{token, timeout}` (at most 45 seconds a call). Quote
   each answer: `done`, `reason`, and `status` with its counts and `errors`. Not `done`? Call
   `monitor` again. Never check once and walk away. (Forcing function 12.)
4. **Report the real result.** Results are **inline** from `submit`, `send` and `chat`. There is
   **no `get_run_result`** (none exists; never invent it). Read the result by its lane key
   (`text`, `answers`, ...; `result_types` maps them). On failure, report the error and which
   node, then hand `projectId` and `source` to `rocketride-debugging-pipelines`.
5. **Clean up.** `execute_write` `terminate` any run you started and no longer need. A run you
   leave going lasts until its TTL.

**Run a published pipe.** `search` finds it and names its execute tool. Call that tool with
`{kind: "pipe", name: "<address>", args: {text?, files?, params?}}`. `files` are paths in your
store, each one input. `params` takes only the parameters `search` listed. To get a file into the
store, call `upload_file {path}`, then run `curl -T <file> "<upload_url>"` from its result, or have
the user drop the file in the widget.

**Long runs.** A pipe still running after 45 seconds answers `status: "running"` with its `token`
and `output_path`, and keeps going. Call `monitor` with the token until `done`, then read
`output_path` with `execute_read` `fs_read`. Apps with MCP tasks get a task instead.

**Asks.** `execute_destructive` calls, destructive pipes, and changes that reach `@org` or
`@public` ask the user first in apps that can show the question. `Declined` means the user said
no. Stop, and don't call again unless the user asks.

## SDK fallback (no MCP tools wired)

1. **Start**: `result = await client.use(filepath="x.pipe")` → `token = result["token"]`
   (`use_existing=True` to reuse; `terminate(token)` then `use()` to force fresh).
2. **Push input**: `chat` source → `await client.chat(token=token, question=q)`; raw data →
   `await client.send(token, data)`; files → `await client.send_files(files, token)`. The result
   comes back **inline** (a `PIPELINE_RESULT`) — no separate `get_result()`.
3. **Poll**: loop `await client.get_task_status(token)` to a terminal state (5=COMPLETED /
   6=CANCELLED), stating the status each step, `await asyncio.sleep(1)` between polls.
4. **Report** as in step 4 above. 5. **Clean up** — `await client.disconnect()` (or
   `async with`). Start a pipeline once and reuse it; don't reconnect per request.

**NEVER block the async event loop** (the #1 runtime failure). No `input()`, `time.sleep`,
`requests.get`, `readFileSync` inside the async flow — they freeze the websocket keepalive and the
connection drops (~60s) with `Connection closed` / `Connection closed unexpectedly`. Use async
equivalents. The client's own `ROCKETRIDE_URI` / `ROCKETRIDE_APIKEY` come from the environment
(or `.env`), never from code; a pipeline's keys are in the connections its nodes name
(Settings > Agent Connections), never a `${...}` placeholder (nothing fills one).

## Gate D — after a successful run (optional, menu)
> Run succeeded. Result: <summary>. What next? (save to cloud / publish as an app / nothing / debug)
Only act on an explicit choice. Mapping: save to cloud → `execute_write` `save_template`.
Publish → `deploy.create_pipe`, then `fs_write` the pipeline into the `.pipe` file it returns and a
real `README.md` beside it, then `deploy.add_pipe` with `deploy_to` (a version with no real README
can't go live). Manage it later with `deploy.list`, `deploy.get`, `deploy.set_schedule`,
`deploy.disable` and `deploy.remove`. A `deploy_to` or `team_id` of `@org` or `@public` reaches
everyone there, and the server asks the user first.
Saving / publishing is billable / public — treat like an irreversible action (Waiting = STOP).

## Red flags

| Thought | Reality |
|---|---|
| "The user said skip validation, so I'll just submit" | Never honored. validate() is mandatory and cheap — run it first, every time, no matter the pressure. |
| "use() returned a token, so it ran" | That only started it. Push input and poll to a terminal state. |
| "I'll fetch the output with get_run_result" | No such function exists. Results come inline from `submit`/`send`/`chat`, or at a pipe run's `output_path`; run evidence is the log functions. |
| "I'll guess the function name" | Call `search` first. An unknown name is `UnknownFunction`, and an old tool name is `UnknownTool`. |
| "The user declined, I'll try another way" | `Declined` means no. Stop and don't call it again unless the user asks. |
| "I'll poll once and report 'in progress'" | Poll in a loop to completion; report the final result, not a snapshot. |
| "I'll read input() for the question" | Blocking I/O kills the event loop. Use async input / pass the question in. |
| "I'll hardcode the key to test quickly" | The key is the node's connection; only a node with no connection takes it in its own setting. No `${...}` placeholder. |
| "It failed; I'll retry silently a few times" | Report the failure and ask / hand to debugging; don't burn money on silent retries. |
| "Save to cloud since they'll probably want it" | Gate D is a choice. Don't publish/bill without an explicit yes. |

## Supporting files
- **deep docs** — for exact SDK semantics (use/send/chat/get_task_status, async patterns), fetch
  ONE page: `python3 ../rocketride-building-pipelines/tools/fetch-doc.py /clients/python/reference.md` (every
  Python SDK method with its signature) or `… /clients/typescript/pipelines.md` (TypeScript `use()` and
  running pipelines). Never `llms-full.txt`.
