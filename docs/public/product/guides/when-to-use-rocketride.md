---
title: When to use RocketRide
sidebar_position: 1
description: "When RocketRide fits and when it does not: the smallest setup, what the native agent adds, how it differs from LangChain, CrewAI and LangGraph, and what is not built in."
---

# When to use RocketRide

RocketRide runs AI agents and the pipelines around them in its own engine, next
to your app. That is extra to run, so it pays off only for some jobs. This page
says which, and what the smallest setup costs.

## The smallest setup

A pipeline is one JSON file. The smallest one has two nodes and calls no model:

- Start an engine with one `docker run` command ([Cloud or self-hosted](/quickstart/cloud-or-self-hosted) compares that with Cloud).
- Save the two-node pipeline in [Hello Engine](/examples/hello-engine) and send it text.
- Add a model node when that works. [Build your first agent](/quickstart/first-agent) does it step by step.

You do not need the web canvas for any of this. The CLI, the Python and
TypeScript SDKs and the MCP server run pipelines without it.

## It fits when

- The work is an agent or a multi-step pipeline: ingest, call a model or a tool, let an agent plan, return or store a result.
- One engine should serve many callers: a webhook, a coding agent over MCP, an SDK in your app.
- You want the same pipeline on your laptop and on Cloud, with no code change ([portability](/operate/portability)).
- You want a record of each node's work: [observability](/guides/observability) lists the log and trace calls.

## It does not fit when

- One script calls one model once. Call the model's SDK directly.
- You need a run to pause for a person and resume after the engine restarts. Pause and resume, and checkpoints, are not built in. [Human approval and review loops](/guides/human-in-the-loop) shows what you can do today: a person decides between runs, and your code starts the next run.
- You need a graph with state that the framework saves for you. [LangGraph](https://www.langchain.com/langgraph) is built for that. The same guide shows the draft, critique and revise loop RocketRide runs today.

## The native agent and the framework nodes

RocketRide has its own agent node, `agent_rocketride`, which plans waves of tool
calls and keeps results in keyed memory. It is marked experimental. The same
engine also has `agent_langchain` and `agent_crewai` nodes, for teams that
already have agents in those frameworks. You choose per pipeline: the native
node needs no framework code, and a framework node keeps the code you have.
[Maturity and alternatives](/nodes/agent_rocketride#maturity-and-alternatives) compares the three side by
side, and [Framework agent nodes](/guides/framework-agents) covers the other two.

## Related

- [Concepts](/concepts)
- [Webhook Pipeline](/examples/webhook-pipeline)
