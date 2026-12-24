---
title: Agents & Tools
sidebar_position: 4
description: An agent reasons in a loop, deciding which model to call, which tools to use, and when it is done. It needs an LLM, optionally tools, and sometimes memory.
---

# Agents & tools

Most [nodes](/concepts/nodes) pass data along a lane and move on. An
**agent** is different: it reasons in a loop, deciding which model to call,
which tools to use, and when it is done. To do that it needs a few helpers wired
to it: an LLM, optionally tools, and (for some agent types) memory.

## Data lanes vs. control connections

Agents introduce a second kind of wiring alongside data lanes:

- **Data lanes** carry data _into_ and _out of_ the agent, a question arrives
  on an input lane, an answer leaves on an output lane.
- **Control (`invoke`) connections** attach the agent's _capabilities_: the
  LLM it thinks with, the tools it can call, the memory it reads and writes.

See the [Execution model](/concepts/execution-model) for how the two interact.

## Wiring: `control` lives on the helper

The connection between an agent and its helpers is declared on the **helper**,
not on the agent. Each LLM, tool, or memory node carries a `control` array whose
`from` points back at the agent that invokes it. The agent itself has no
`control` array, only its input lanes.

The agent has input lanes only, no `control` array. The LLM declares it is
controlled _by_ the agent, and the tool does likewise:

```json
[
  { "id": "agent_1", "provider": "rocketride.agent_rocketride",
    "input": [{ "lane": "questions", "from": "chat_1" }] },
  { "id": "llm_1", "provider": "rocketride.llm_openai",
    "config": { "connection": "OpenAI" },
    "control": [{ "classType": "llm", "from": "agent_1" }] },
  { "id": "tool_1", "provider": "rocketride.tool_http_request",
    "control": [{ "classType": "tool", "from": "agent_1" }] }
]
```

A single LLM, tool, or memory node can serve several invokers: list each one as
its own entry in the helper's `control` array. The LLM names the connection it
runs on (`"connection": "OpenAI"`); see [Nodes](/concepts/nodes#connections).

## Tools

A **tool** (class type `tool`) is a capability an agent can invoke at runtime:
an HTTP request, a web search, a shell command, a filesystem or git operation,
another pipeline, and many more. Tools have **no data lanes**: nothing streams
through them. They sit idle until an agent decides to call one, then return a
result to that agent. A tool joins a pipeline purely through its `control`
connection.

## Memory

`agent_rocketride` keeps tool results in a **memory** node (`memory_internal`)
while it answers one question, wired the same way as any other helper. The run
tries to clear that memory when the answer is sent (a failed clear is logged and
the value stays): to continue a conversation, send the
earlier messages with each question as history. See
[How agents run](/concepts/how-agents-run#memory-and-conversations).

| Agent              | LLM                  | Memory               | Tools    |
| ------------------ | -------------------- | -------------------- | -------- |
| `agent_rocketride` | Required (exactly 1) | Required (exactly 1) | Optional |
| `agent_crewai`     | Required (min 1)     | Not supported        | Optional |
| `agent_langchain`  | Required (min 1)     | Not supported        | Optional |
| `agent_llamaindex` | Required (min 1)     | Not supported        | Optional |
| `agent_deepagent`  | Required (min 1)     | Not supported        | Optional |

Only `agent_rocketride` has a memory port. Do not wire memory to the other
agent nodes. What each framework node does and where it stops:
[Framework agent nodes](/guides/framework-agents).

## Multi-agent pipelines

An agent can invoke **another agent as a tool**. The sub-agent declares
`control: [{ "classType": "tool", "from": "<parent_agent_id>" }]` and takes no
input lanes of its own, it is driven by its parent. The sub-agent's own
helpers (its LLM and memory) point their `control` at the sub-agent, not at the
parent. This lets you compose specialists under a coordinator.

### Worked example: a manager and two specialists

The [`support-triage.pipe`](/examples/agent-templates) template wires this
pattern end to end:

1. A `chat` source sends each ticket to `manager_1`, an `agent_rocketride` node.
2. `manager_1` picks exactly one specialist, `billing_1` or `technical_1`, and
   calls that specialist's `run_agent` tool. Each specialist is another
   `agent_rocketride` node whose `control` points at the manager with
   `classType: "tool"`.
3. One `llm_anthropic` node and one `memory_internal` node are connected by
   `control` to all three agents, so they share the model and the memory.
4. The manager's answer leaves through a `response_answers` node.

Run `rocketride validate support-triage.pipe` to check it. Its `llm_anthropic` node
names an Anthropic connection called `Anthropic`, which you add before it can run, see
[Agent templates](/examples/agent-templates). It does not add retries or
approval steps. Those are not built into the node, so add them in your own
code around the run.

> The same `invoke`/`control` pattern applies beyond agents, any node whose
> catalog entry declares an `invoke` field (for example `summarization` or
> `extract_data`) is wired to its LLM the same way.

## Next steps

- [How agents run](/concepts/how-agents-run): the agent loop, failures,
  handoffs and memory at runtime.
- [Nodes](/nodes): every agent, tool, LLM, and memory
  provider, with its `invoke` requirements.
- [Execution model](/concepts/execution-model): how control connections run
  alongside data lanes.
- [Pipeline JSON reference](/reference/pipeline-reference): the `control` and `invoke`
  fields in full.
