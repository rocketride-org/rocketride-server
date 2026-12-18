---
title: Runtime & Engine
sidebar_position: 2
description: The engine is the RocketRide runtime that loads a .pipe definition, brings its nodes to life, and moves data through the graph until the work is done.
---

# Runtime & engine

Pipelines don't run themselves. The **engine** is the runtime that loads a
[`.pipe` definition](/concepts/pipelines), brings its nodes to life, and moves
data through the graph until the work is done.

## A multithreaded C++ core

The engine is a native, multithreaded **C++ runtime**, not a thin wrapper
around HTTP calls. It is built for throughput and reliability: nodes that have
no dependency on one another run concurrently, and data streams between them
rather than buffering the whole pipeline in memory. The same binary powers a
quick local iteration loop and a production workload. Most nodes are Python; the
engine is C++ and hosts them, so you can read and change a node without
touching the engine. See [Debug a pipeline](/guides/debugging).

## What the engine does

When a pipeline starts, the engine:

1. **Parses** the `.pipe` JSON and validates it against the pipeline schema.
2. **Instantiates** each component from its `provider`, applying the component's
   `config` (API keys, model profiles, collection names, and so on).
3. **Wires** the graph: connecting output [data lanes](/concepts/execution-model)
   to the input lanes that consume them, and resolving control (`invoke`)
   connections between agents and the LLMs, tools, and memory they drive.
4. **Streams** data through the graph, scheduling work across threads and
   emitting results as they are produced.
5. **Tears down** the run when the inputs are exhausted or the client calls
   `terminate()`.

For the full picture of how data and control flow at step 4, see the
[Execution model](/concepts/execution-model).

## One engine, anywhere

The pipeline JSON never changes across environments — only where the engine
lives does: locally behind the [VS Code extension](/clients/vscode) while you
build, self-hosted in your own network, or managed on RocketRide Cloud. See
[Choose How to Run RocketRide](/operate) for the comparison.

## Do I need to run an engine?

An engine has to run somewhere, but not necessarily on your machine and never
inside your app. The Python and TypeScript `rocketride` packages are clients:
`pip install rocketride` and `npm install rocketride` install no engine, and
there is no in-process mode. A client sends the pipeline to an engine over a
WebSocket and reads the results back.

- **Your app, the SDK, the CLI or an MCP client** builds the request, sends
  data and reads the reply.
- **The engine** parses the `.pipe`, runs the nodes, calls the model providers
  and stores, and streams results back. Its MCP server runs on the engine too.

You choose where the engine runs:

- **Nothing to run yourself: RocketRide Cloud.** Set `ROCKETRIDE_URI` to
  `https://api.rocketride.ai` and `ROCKETRIDE_APIKEY` to an `rr_` key. See
  [Cloud](/operate/cloud).
- **On your machine while you build: the VS Code extension.** It downloads and
  starts a local engine for you. See [VS Code](/clients/vscode).
- **On your machine or a server: one Docker container.** The engine reads its
  own key from `RR_APIKEY`, and clients send it as `ROCKETRIDE_APIKEY`. See
  [Self-hosting](/operate/self-hosting) and
  [Docker](/operate/self-hosting/docker).

The same `.pipe` file runs on all three. If a client cannot reach an engine, see
[connect() fails or times out](/support/troubleshooting#connect-fails-or-times-out).

## Talking to the engine

You never call the engine's internals directly. Clients connect over one of two
protocols and the engine handles the rest:

- **[WebSocket](/connect/websocket)**: the native engine protocol. The
  [TypeScript](/clients/typescript) and [Python](/clients/python) SDKs speak it
  for you.
- **[MCP](/connect/mcp/http)**: the engine's built-in MCP server, to build, run and
  observe pipelines.

As pipelines run, the engine reports call trees, token usage, and memory so you
can observe what happened. See [Troubleshooting](/support/troubleshooting) for reading
that signal.

## Next steps

- [Execution model](/concepts/execution-model): how the engine schedules and
  streams a run.
- [Nodes](/concepts/nodes): the components the engine
  instantiates.
- [Self-hosting](/operate/self-hosting): run the engine in your own infrastructure.
