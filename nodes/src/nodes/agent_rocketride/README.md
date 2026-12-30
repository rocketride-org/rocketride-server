# agent_rocketride

A RocketRide agent node that plans batches of tool calls as parallel waves and keeps their full results in keyed memory. Pick it when a task benefits from several independent tool calls per planning step and from reusing large intermediate results without repeatedly placing them in the LLM context.

## What it does

Receives questions on the `questions` lane, uses the required LLM, tool, and memory connections to plan a wave of calls, runs that wave, and eventually writes a final answer to `answers`. Each regular tool result is stored in memory while the next planning prompt receives only a structural summary; the agent can retrieve selected values later or substitute stored data into its final answer. Unlike an agent that takes a single tool action per turn, this node can execute one planned batch concurrently, with up to eight calls in a wave.

It can also act as a specialist for a parent agent through its registered `<nodeId>.run_agent` function. The service is marked experimental in its metadata.

### Maturity and alternatives

This node is experimental. Its service definition lists `experimental` in `capabilities`, and the pipeline canvas shows an Experimental badge on it. The mark alone does not stop it from running: the engine's test-node check refuses a node only when it carries both `internal` and `experimental` (and only outside a development layout), so this node starts like any shipped node. The label stays until a release ships the node without it; check the [changelog](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) for that change.

| Node | Status mark | Loop | Memory node | Settings beyond instructions |
| --- | --- | --- | --- | --- |
| `agent_rocketride` (this node) | Experimental | RocketRide's own wave loop: up to eight tool calls run at once per wave | Required, exactly one | `max_waves`, `require_tool_call`, `verify_tool` and `verify_args`, `tool_timeout` |
| [`agent_langchain`](/nodes/agent_langchain) | None | LangChain's agent loop, one model and the connected tools | Not used | `require_tool_call` |
| [`agent_crewai`](/nodes/agent_crewai) | None | CrewAI: a standalone Agent, or a Manager that delegates to CrewAI Subagents | Not used | `require_tool_call`, plus CrewAI's role, goal, backstory and task fields |
| [`agent_llamaindex`](/nodes/agent_llamaindex) | None | LlamaIndex ReAct loop: text reasoning steps that work with any LLM that follows the format | Not used | `require_tool_call` |
| [`agent_deepagent`](/nodes/agent_deepagent) | None | Deep Agents (LangChain and LangGraph): planning and persistent state, with optional Deep Agent Subagent nodes | Not used | `system_prompt`, `require_tool_call` |

All five take questions on the `questions` lane, answer on `answers`, need one `llm` connection, take optional `tool` connections, and register `<nodeId>.run_agent` so another agent can call them as a tool. Pick `agent_langchain`, `agent_crewai`, `agent_llamaindex` or `agent_deepagent` when a node without the experimental mark matters more than the wave features in the table.

What each part of this node has behind it today:

| Part | Unit tests in the repository | Known limit |
| --- | --- | --- |
| Wave planning, parallel calls and the synthesis fallback | `nodes/test/agent_rocketride` (plan shape, wave failures, fallback) | At most eight calls run at once. At `max_waves` (10 by default, 50 at most) the run ends with a best-effort answer and the stop reason `max_waves`. |
| Keyed memory and `{{memory.ref:key}}` | `nodes/test/agent_rocketride` (answer refs, memory refs, run state) | Keys last for one run and are cleared when it ends. |
| Check tool (`verify_tool`, `verify_args`) | `nodes/test/agent_rocketride/test_wave_checks.py` | The check still gives way to `max_waves`. |
| Tool time limit (`tool_timeout`) | `nodes/test/agent_rocketride/test_wave_timeouts.py` | A call that times out keeps running in the background and holds the run until it returns (see [Wave execution and failure handling](#wave-execution-and-failure-handling)). |
| Require tool call | `packages/ai/tests/ai/common/agent/test_require_tool_call_integration.py` | Internal reads such as `memory.peek` do not count as a tool call. |
| Pause for a person | None: not built | A run does not pause or resume. See [Human approval and review loops](/guides/human-in-the-loop). |

## Connections

| Connection | Required | Description |
| --- | --- | --- |
| `llm` | yes | LLM used for planning and final-answer synthesis. |
| `tool` | no | Tools the agent may call through the control plane. |
| `memory` | yes | Keyed memory service used to store, retrieve, and clear tool results. |

The node needs both an LLM and a memory connection to run. A `tool` connection is optional, but without one the agent has no connected external tools to call.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `answers` | Run the agent for an incoming question and emit its final answer. |

## As a tool

The node registers one function under its node-id prefix: `<nodeId>.run_agent`.

| Function | Description |
| --- | --- |
| `<nodeId>.run_agent` | Run this Wave agent for a query and return its result to the calling agent. |

The input must be an object with a required, non-empty string `query`; it may also contain a `context` object. Invalid input raises a `ValueError`. When `context` is supplied, the node serializes it into the agent question as a `RocketRide.agent.tool_context.v1` context entry; serialization errors are ignored. The returned value is the agent result, whose advertised shape is `{content, meta, stack}`. `meta` holds the framework, agent and run ids, timings and the tool-call count; it carries `stop_reason` when the run reports why it stopped (`error` when it raised, or when the `require_tool_call` guard refused its answer), and no `stop_reason` means none was reported, not that the run finished. When this node calls another agent as a tool, any reported `stop_reason` other than `done` (such as `max_waves`) makes that a failed call: the model sees it as failed, a `done` reply sent with it is not accepted, and it does not pass as a `verify_tool` check. A result with no `stop_reason` is judged by its other fields. The task's control token is never included. The configured **Agent description**, when non-empty, is prepended to the registered function description that a parent agent sees.

## Configuration

The sole `default` profile supplies the baseline settings. Most uses need an LLM and memory connected first; then use the fields below to describe the specialist, guide its planning, bound the number of planning waves, decide whether an answer must include a real tool invocation, name a tool that checks the work, limit how long one tool call may run, and choose how the model makes its tool calls.

Every setting, the wave limit and the check tool included is a per-call parameter: a pipeline can expose any of them in its `parameters` map, and each call then runs with its own values on the same running node, which keeps nothing of them between calls. A caller may set them; an LLM may not, through a tool call.

### Agent description

This text is included in the registered `run_agent` description only when the node is used as a tool. Set it to a concise account of the specialist's purpose and capabilities when a parent agent must choose whether to delegate to it. Leave it blank when the node is only driven through its `questions` lane or when no additional delegation cue is useful.

### Instructions

Instructions are inserted as separate planning-prompt instruction blocks on every wave. Use them for durable task rules or response guidance that should apply to all iterations; they accompany the system's built-in tool, memory, response-format, and behavioural instructions. Keep them focused because they are part of every LLM planning request.

### Max Waves

This integer is the maximum number of planning iterations before the node switches to a best-effort synthesis pass. The default is `10`, with allowed values from `1` to `50`. Lower it when predictable latency or tool usage matters more than continued exploration; raise it only for tasks that genuinely need several plan-and-execute rounds. A reply with neither an answer nor a usable call is sent back once, saying what was wrong; if the second reply is no better, the loop ends early and uses synthesis rather than consuming additional waves.

### Require tool call

Off by default, this guard requires the run to invoke at least one real tool before returning an answer. Enable it for workflows where an answer based only on model reasoning is unacceptable. Internal reads such as `memory.peek` do not use the connected tool pipeline and therefore should not be treated as satisfying this guard; leave the guard off for questions the agent may answer without external tool use.

### Check tool

Empty by default. Set `verify_tool` to the name of a connected tool that checks the work, such as a compiler or test runner (for example `workspace.compile`). The planning prompt then tells the agent to call that tool after its last change and fix what it reports, instead of telling it to trust tool results. The rule is also enforced: a `done` reply is sent back until the check has passed in a later step than the last call to any other tool (a check that fails cancels any earlier pass), and a check sent in the same reply as `done` must be read before the answer is accepted. The rule covers changes: a run that calls no other tool, such as one asked whether the project compiles, may finish and report what the check found. A `done` reply that is sent back keeps its `remove` list unapplied, so the agent can still read what its calls returned. A check passes when it does not raise and its result does not report a failure in one of the ways the loop recognizes for every tool (`ok` or `success` false, `isError` true, an `error` holding text, an HTTP status of 400 or more from `tool_http_request`, an agent called as a tool whose run failed or did not finish, a code runner's non-zero `exit_code` or `timed_out` true, a `tool_python` script whose own `result` reports a failure, or a list holding only errors or with an item that says it failed); anything else in the result is for the agent to read and act on. Read-only tasks pay one extra check when they called other tools.

The check is recognized by its tool name. When that tool can also change things (a command runner such as Daytona's `run_command`, or a code tool whose code the agent writes), set `verify_args` to the check's exact arguments as a JSON object, for example `{"command": "npm test"}`. Then only that exact call counts as a check, any other call to the tool counts as a change, and the planning prompt tells the agent which call to make. The value is read for each call, so a `verify_args` value that is not a JSON object fails the call that carries it, as its run starts and before the agent takes a step. A `verify_tool` that names no connected tool stops the run as soon as it starts, with an error that lists the connected tools, since no check could ever pass. The host looks the name up again first, so a tool the server added after it was connected is found.

### Tool time limit

`tool_timeout` is the longest one tool call may run, in seconds, counted from when the call starts; resolving its arguments and storing its result count as part of the call. The default is `300`; `0` turns the limit off. Raise it for tools meant to run long, such as a `tool_python` script given a long timeout, or another agent called as a tool, whose own calls and waits add up. A call that runs longer is reported to the model as timed out and the wave moves on; see [Wave execution and failure handling](#wave-execution-and-failure-handling) for what happens to the call itself.

### Native tool calling

Off by default. Normally the planning prompt lists the tools and the model writes its calls as JSON in its reply. With `native_tools` on, the planner instead sends the tools in a turn-mode question, the LLM node binds them to the provider's own tool calling, and the calls are read from the model's turn, as for an LLM node given tools directly. Every call in one turn runs in the same wave. A call whose arguments are not a JSON object, or that came without arguments, is dropped and named to the model in the next prompt. A turn with no tool call is the final answer; a blank one, one cut off at the output limit, or one the provider ended with a refusal, is sent back once like any unusable reply. A turn cut off at the output limit, or ended with a refusal, runs none of its calls, whole or not, and the retry says how many were not run. Text beside the calls may carry the agent's `thought`, `scratch` and `remove` notes as one JSON object. Tool results reach the next step as they do by default: stored in memory, with their structural summaries in the next planning request. If the connected LLM node does not support native tool calling, the step is planned with JSON tool calls instead, a warning is logged, the trace records `native_fallback` (also when the run then fails), and the rest of the run stays on JSON tool calls. A question that carries items (images, audio, video, or a history entry written as items) is planned with JSON tool calls from the start, with the same warning and `native_fallback`, because a turn takes no items. Any other model error fails the step as it would by default. Which of the two paths does better on a given task has not been measured; turn this on to compare them.

## Notes

### Review loops and approval

A review loop runs inside the agent through `verify_tool` and `max_waves` (see [Check tool](#check-tool)), or through one agent calling a writer and a reviewer agent as tools. Approval by a person happens in your own app or in n8n, not inside the run. See [Loops, state and approval](/guides/human-in-the-loop#loops-state-and-approval) for a runnable draft, critique and revise pipeline.

### Wave execution and failure handling

The LLM returns either a final answer or a list of `{tool, args}` calls, written as JSON in its reply unless [native tool calling](#native-tool-calling) is on. Each reply is checked before the loop acts on it: `done` written as text counts by its meaning (`"false"` is not done), OpenAI-style calls (`name` plus `arguments` as JSON text) are accepted, and a call that cannot be read is skipped and reported to the model in the next prompt. A reply that sets `done` and also asks for calls runs the calls first; its answer stands only if every call succeeds. Regular calls in that list run concurrently, capped at eight worker threads. Each result in the next planning prompt shows the arguments of the call that produced it (its texts share a 600-character budget, wherever they sit in the arguments down to six levels of nesting, past which a value shows as `...`: texts that fit are shown whole, longer ones keep their start and end, at least 80 characters each, and a plain list shows its first three items), and a call identical to an earlier one in the run is marked as a repeat. A tool failure becomes an error result for the next planning step rather than aborting the whole run. If the wave limit is reached or a reply is unusable twice, the node makes a final LLM synthesis request from the accumulated result summaries, `memory.peek` previews and the agent's scratch notes. A planning call that fails (a bad key, a rate limit, a retry that raises) ends the run as a failure, whatever was gathered before it: the answer has no content and its `error` says so in the agent's own words, `Planning the next step failed: <the model node's sentence>. The agent run failed.` when the model node explained the failure (a refused key, a rate limit, a reply with no text, a reply that never read as JSON; the error keeps that sentence's code), and `Planning the next step failed. The agent run failed.` for any other cause, such as a provider error. The run's trace (the answer payload's `framework.output`, which a parent agent also reads) keeps the work gathered before the failure and the cause itself, sanitized, in `error`; the engine log names only the cause's type, and nothing is synthesized. The trace records why the run stopped (`done`, `max_waves` or `empty_plan`; a failed run's answer says `error`), and so does the last status event, so a caller can tell a forced answer from a finished one.

A call that runs past the **Tool time limit** is reported to the model as timed out and the wave moves on. Python cannot stop a running thread, so the call finishes in the background and its late result is discarded. Such a call returns into the pipeline, and the engine tears a pipeline down (or hands it to the next request) only after its requests end, so a run in which a call timed out waits for that call before the run ends, however long it takes: the model has its answer already, but a call that never returns holds the run, as it did before this limit existed. Clearing the run's memory at the end waits for the store the same way. Ending such a run sooner, and safely, needs the engine to track calls in flight. A call still waiting for a worker when every worker is held by a call that timed out is reported as not run, and is then never started.

### Memory references

Results are stored under keys such as `wave-0.r0`, and only their structure is carried forward in the planning prompt. The internal `memory.peek` utility can read a key, apply a JMESPath path, or page through serialized data; JMESPath array previews are capped at 50 items and raw reads default to 8,000 characters. Final answers and later tool arguments may use `{{memory.ref:key}}`, optionally followed by a format and JMESPath path. Built-in formats are `markdown_table`, `html_table`, `csv`, `json`, and `text`; an unrecognized format asks the LLM to render the value instead. An answer written as JSON (the list of items, a JSON question's value, or any other object or array) has the tags in every string it holds filled in, at any depth. A tag that makes up a whole answer, or a whole string in a JSON answer, and names stored data that is not text renders as that data's JSON text. A tag whose key does not exist renders as `[missing data: <key>]` in an answer; a tool argument that is one whole tag for a missing key fails the call, and the tool does not run. Keys a reply lists in `remove` are cleared after that reply's calls have run and its answer is built, so the same reply can still use them. Each run stores its results under its own prefix in the connected memory node and clears them when it ends, so overlapping runs, and a parent and child agent sharing one memory node, cannot read or overwrite each other's keys.

## Upstream docs

- [RocketRide documentation](https://docs.rocketride.ai)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `agent_description` | `string` | **Agent description**<br/>What does this agent do? Describe its purpose and capabilities, this helps parent agents select and invoke it correctly. | `""` |
| `instructions` | `array<string>` | **Instructions**<br/>Additional instructions to guide the agent's planning and responses. |  |
| `max_waves` | `integer` | **Max Waves**<br/>Maximum number of planning iterations before the synthesis fallback fires. | `10` |
| `native_tools` | `boolean` | **Native tool calling**<br/>Send the tools to the model through its provider's native tool calling instead of asking for tool calls written as JSON in the reply. An LLM node that does not support native tool calling falls back to JSON tool calls, with a warning in the log. Off by default. | `false` |
| `require_tool_call` | `boolean` | **Require tool call**<br/>Require the agent to invoke at least one tool before answering. When on, a run that answers without calling any tool fails with a guard error. Use for determinism-critical pipelines where an ungrounded or narrated answer must never be delivered. Off by default. | `false` |
| `tool_timeout` | `integer` | **Tool time limit (seconds)**<br/>Longest one tool call may run, counted from when it starts. A call that runs longer is reported to the agent as timed out, and the agent goes on without it. Raise it for tools that are meant to run long, such as a Python script with a long timeout or another agent called as a tool. 0 means no limit. | `300` |
| `verify_tool` | `string` | **Check tool**<br/>Name of a connected tool that checks the work, such as a compiler or test runner (e.g. workspace.compile). When set, the agent must call it after its last change and fix what it reports before it may finish. Leave empty when no such tool is connected. | `""` |
| `verify_args` | `string` | **Check arguments**<br/>The exact arguments of the check, as a JSON object (e.g. {"command": "npm test"}). Set this when the check tool can also change things, such as a command runner: then only this exact call counts as a check, and any other call to that tool counts as a change. Leave empty when the check tool only checks. | `""` |

## Dependencies

- `jmespath`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/agent_rocketride)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
