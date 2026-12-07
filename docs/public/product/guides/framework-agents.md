---
title: CrewAI and LlamaIndex Nodes
description: What the CrewAI, LangChain, LlamaIndex and Deep Agents nodes do inside a pipeline, what they do not do, and when to use them instead of the native agent.
---

# CrewAI and LlamaIndex agents in a pipeline

RocketRide runs agents from other frameworks as nodes. A CrewAI or LlamaIndex
agent becomes one component in a pipeline and uses the models and tools you
connect to it. It does not import or run your existing CrewAI or LlamaIndex
code.

## The agent nodes

| Node | What runs inside | Memory port | Tools | Can be another agent's tool |
| --- | --- | --- | --- | --- |
| [`agent_rocketride`](/nodes/agent_rocketride) | RocketRide's own planning loop (waves) | Yes, required | Yes | Yes |
| [`agent_crewai`](/nodes/agent_crewai) Agent | A one-agent CrewAI crew per question | No | Yes | Yes |
| `agent_crewai` Manager | A hierarchical CrewAI crew built from connected Subagent nodes | No | Yes | Yes |
| `agent_crewai` Subagent | A specialist the Manager builds; not runnable alone | No | Yes | No |
| [`agent_langchain`](/nodes/agent_langchain) | A LangChain agent loop | No | Yes | Yes |
| [`agent_llamaindex`](/nodes/agent_llamaindex) | A LlamaIndex ReAct loop | No | Yes | Yes |
| [`agent_deepagent`](/nodes/agent_deepagent) | A Deep Agents loop, with optional Subagent nodes | No | Yes | Yes |

Only `agent_rocketride` has a memory port. The other agents keep nothing
between questions; see [How agents run](/concepts/how-agents-run).

## CrewAI

- **Agent:** for each question it builds a one-agent crew and sends the result
  to `answers`.
- **Manager:** collects the Subagent nodes wired to it, builds a hierarchical
  crew and returns the manager's final answer. It stops with an error if no
  Subagent is connected.
- **Subagent:** a specialist with its own role, goal, backstory, LLM and
  tools. It is driven by the Manager, never by a question lane.

Wire the LLM to the node's `llm` connection and tools to `tool`, as for any
agent. Role, goal, backstory and task are fields on the Agent and Subagent nodes; the
Manager has goal and backstory only.

## LlamaIndex

`agent_llamaindex` runs a ReAct loop (Thought, Action, Action Input,
Observation). It uses `llama-index-core` for the prompt formatter and output
parser; RocketRide drives the loop and runs the tools. It takes up to 10 steps
and then stops. It works with any model that can follow the format, because it
does not need native function calling. An example pipeline ships with the node:
[`example.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/nodes/src/nodes/agent_llamaindex/example.pipe).

## Use it when

- You already like CrewAI roles, or want a hierarchical crew inside a larger
  pipeline with ingestion, retrieval or review around it.
- You want a ReAct agent that works with a model that has no native tool calling.
- You want a parent `agent_rocketride` to delegate to a CrewAI crew: the
  framework node is a tool of the parent and appears as `<nodeId>.run_agent`.

## Do not use it when

- You need to run an existing CrewAI project unchanged.
- You need LlamaIndex Workflows, indexes or query engines as they are. The
  LlamaIndex node has none of these; retrieval comes from RocketRide's own
  store and search nodes.

## Limits

- You rebuild the agent in node fields (role, goal, backstory, task,
  instructions). The node does not read your CrewAI or LlamaIndex configuration.
- The model and tools come from RocketRide connections, not from CrewAI or
  LlamaIndex settings.
- CrewAI runs through its ReAct tool path, not native function calling.
- All CrewAI runs in one process share one background event loop.
- The optional Crew Planning step needs a model that returns strict JSON. A
  plain-prose plan can fail the run with `Failed to get the Planning output`.
- The CrewAI dependency is held to the current major version. Minor CrewAI
  releases have changed the model interface before, so check the node page before
  upgrading.
- The LlamaIndex node stops after 10 steps.

The node pages list every field: [agent_crewai](/nodes/agent_crewai),
[agent_llamaindex](/nodes/agent_llamaindex).

## Related

- [Agents & tools](/concepts/agents-tools-skills)
- [How agents run](/concepts/how-agents-run)
- [Advanced agents](/guides/advanced-agents)
