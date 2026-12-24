---
title: Understanding RocketRide
sidebar_label: Understanding RocketRide
description: How RocketRide fits together, agents first, then the runtime and the pipeline graph they run in, and what a meta-harness is next to an agent harness.
---

# Understanding RocketRide

RocketRide has a few moving parts. This page takes them in the order you meet
them: the agents, the runtime they run on, the pipeline graph they run in, and
the nodes they use. It ends with what the term meta-harness means here.

## Agents

An **agent** reasons in a loop: it asks a model what to do, calls the tools the
model picks, reads the results, and decides when it is done. RocketRide's own
agent node is `agent_rocketride` (marked experimental in the node catalog).
CrewAI, LangChain, LlamaIndex and Deep Agents agents run as nodes next to it.

An agent can call **another agent as a tool**, so you can put specialists under
a coordinator. You build, run and deploy agents from a coding agent over
[MCP](/connect/mcp/http), from the [CLI](/quickstart/cli), from the
[TypeScript](/clients/typescript) and [Python](/clients/python) SDKs, or in the
VS Code [extension](/clients/vscode). See [Agents & tools](/concepts/agents-tools-skills)
and [Advanced agents](/guides/advanced-agents). For loops that draft, critique and
revise, and for a person's approval between runs, see
[Human approval and review loops](/guides/human-in-the-loop).

## The runtime engine

Pipelines execute on a multithreaded **C++ engine** (the runtime). It loads the `.pipe`
definition, instantiates the nodes, and streams data through the graph. Every node in a
run writes to the same run log, so the whole run lands on one timeline. Pipelines
with the same shape (the same nodes, wiring and source, whatever their settings)
share one engine process. Unpublished runs share it only with the same user's
runs; published pipelines share it with every caller, whoever owns them. Each
run keeps its own settings and connections, but a crash stops the requests in
progress on all of them. A pipeline whose source runs by itself, such as
Telegram, Discord or a scan, gets a process of its own. The same engine runs locally, on-premises, and
on RocketRide Cloud. A run that stops is started again, not resumed: the
engine keeps no checkpoints. See [Runtime & engine](/concepts/runtime-engine).

## The pipeline

A **pipeline** is a graph of nodes defined in a `.pipe` file (JSON).
It names the agent, the model it thinks with, the tools it may call, and the
steps that feed it and take its answer. Data flows between nodes along typed
**data lanes**: a node declares which input lanes it consumes and which output
lanes it produces, and the engine routes data accordingly. An agent's model,
tools and memory attach through control connections instead. See
[Pipelines](/concepts/pipelines) and the [Execution model](/concepts/execution-model).

## Nodes

**[Nodes](/nodes)** are the building blocks: agents, LLM providers, tools, memory,
and sources like Chat. Each node ships a schema (its config, inputs, and
outputs) and runs inside the engine. Connectors are the nodes that read from and
write to external systems. See [Nodes](/concepts/nodes).

### Data and documents

Some nodes give agents data to work with: vector stores, embedding models,
preprocessors, OCR, NER and PII anonymization. An agent can call most vector stores as tools.
The others run as steps before and after the agent, for example to retrieve
documents for a question (RAG), or behind a Pipeline Tool the agent calls. See the [RAG pipeline](/examples/rag-pipeline) and
[Document extraction](/examples/document-extraction) examples.

## Talking to the engine

You start and feed pipelines mainly through two protocols:

- **[MCP](/connect/mcp/http)**: the engine's built-in MCP server, to build, run and
  observe agents and pipelines from a coding agent or any MCP client.
- **[WebSocket](/connect/websocket)**: the native engine protocol (port 5565). The
  [TypeScript](/clients/typescript) and [Python](/clients/python) SDKs speak it for you:
  `use()` to start a pipeline, `send()`/`pipe()` to stream data, `chat()` for conversational
  flows, `terminate()` to stop.

A running pipeline with a `webhook` source also takes data over HTTP POST. See the [webhook pipeline](/examples/webhook-pipeline) example.

## How you build

- **Over MCP**: connect any MCP client to the engine's built-in [MCP server](/connect/mcp/http)
  to build, run and observe pipelines.
- **From the terminal**: the [CLI](/quickstart/cli) validates, starts, stops and
  deploys pipelines.
- **In code**: author or run the same pipeline from your application with the SDKs.
- **Visually**: the VS Code [extension](/clients/vscode) opens `.pipe` files on a
  canvas; wire nodes by connecting lanes and press Run.
- **As an app**: wrap a pipeline in a UI that runs inside the RocketRide
  shell and deploy it to your team. See [Apps](/concepts/apps).

## Meta-harness and agent harness

An **agent harness** is the code that runs one agent: it sends the prompt to the
model, carries out the tool calls the model asks for, feeds the results back,
and decides when to stop. Coding agents such as Claude Code and Codex are agent
harnesses. Agent frameworks such as CrewAI, LangChain, LlamaIndex and Deep Agents
give you one to build on, and `agent_rocketride` is RocketRide's.

A **meta-harness** works one level up: instead of running one agent loop, it
runs and coordinates several agent harnesses. In RocketRide, that means several
agents, from different frameworks, run in one runtime and can call each other as
tools, next to the parts that are not agents (models, tools, vector, graph and
SQL stores, OCR, anonymization). All of it shares one run log, one engine
process per pipeline shape and one way to deploy. RocketRide also has limits a
reader should know: a run that stops is re-run, not resumed, and there is no built-in node
that pauses a run to wait for a person's approval.

|               | Agent harness                                                       | Meta-harness (RocketRide's sense)                                                                      |
| :------------ | :------------------------------------------------------------------ | :----------------------------------------------------------------------------------------------------- |
| Runs          | One agent's loop, or a team of agents in one framework              | Several agents, plus the models, tools and data steps they use                                         |
| Examples      | Claude Code, Codex, a CrewAI or LangChain agent, `agent_rocketride` | RocketRide running `agent_rocketride` and CrewAI, LangChain, LlamaIndex or Deep Agents agents together |
| Which agents  | Agents built with that harness or framework                         | Agents from different frameworks in one run, calling each other as tools                               |
| What you see  | That harness's own logs and output                                  | One run log for every node, with step traces when the run sets `pipelineTraceLevel` above `none`                                                                      |
| Where it runs | Wherever that agent runs                                            | One engine, on your machine, your servers or RocketRide Cloud                                          |

Others use the term with a different scope, and it helps to know which one a
page means:

- [metaharness.tools](https://metaharness.tools) is an explainer about tools that
  coordinate coding-agent harnesses. Its idea of orchestration covers work across
  repositories, session memory, swapping one harness for another, and enforcing
  policy.
- The [Gradually.ai meta-harness directory](https://gradually.ai/en/meta-harnesses)
  lists tools that ship no coding agent of their own and instead launch, run in
  parallel and supervise existing ones such as Claude Code or Codex.

RocketRide overlaps with both but is not the same thing. Coding agents connect to
RocketRide over MCP or the CLI to build and run agents, but RocketRide does not
launch or supervise Claude Code or Codex sessions. What it harnesses are the
agents and steps that run inside its own runtime.

## Why multi-agent systems fail in production

A 2025 study, [Why Do Multi-Agent LLM Systems Fail?](https://arxiv.org/abs/2503.13657)
(Cemri et al.), annotated more than 1,600 traces from 7 multi-agent frameworks
and sorted the failures into 14 modes in three groups:

- **System design issues**: the agents' roles, instructions or setup are wrong
  for the task.
- **Inter-agent misalignment**: agents misunderstand each other, drop
  information or work against each other.
- **Task verification**: nobody checks the result properly, or the run stops
  too early or too late.

None of these are fixed by a runtime alone, but you can only fix what you can
see. In RocketRide, every node in a run, agents included, writes to the same
run log. Start the run with `pipelineTraceLevel` set to `metadata`, `summary`
or `full` and each step is also traced on a live event stream; at `full`, text
payloads are cut to their first 2,000 bytes. SDK tool call inputs and outputs
are traced at every one of those levels, cut to 2,048 characters of JSON, so
treat the run log as holding tool data. Tool calls an agent makes inside a run
record their input and output only at `full`, uncut; at `metadata` and `summary`
they record the call without that data.
See [Observability](/guides/observability).

## Putting it together

A typical flow: describe an agent to your coding agent over MCP, or author the
`.pipe` visually → run it locally to iterate → call it from your app via an SDK →
deploy the engine on-prem or to [Cloud](/operate/cloud). The pipeline JSON never
changes across those steps.

See the [Quickstart](/quickstart) walkthroughs to do this end to end.
