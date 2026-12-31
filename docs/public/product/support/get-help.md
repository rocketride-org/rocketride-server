---
title: FAQ / Get Help
description: Support questions opened as issues get converted to Discussions, so starting there is faster. Find where to ask questions and report problems.
---

# Get Help

## Where to ask

| You need | Go to |
| --- | --- |
| A question answered | [GitHub Discussions](https://github.com/rocketride-org/rocketride-server/discussions), [Stack Overflow (`rocketride`)](https://stackoverflow.com/questions/tagged/rocketride), or [Discord](https://discord.gg/PMXrtenMsY) |
| To report a bug | The [bug report template](https://github.com/rocketride-org/rocketride-server/issues/new/choose) |
| To request a feature | The [feature request template](https://github.com/rocketride-org/rocketride-server/issues/new/choose) |
| To report a security vulnerability | **Privately only**: [GitHub Security Advisories](https://github.com/rocketride-org/rocketride-server/security/advisories/new) or security@rocketride.ai, never as a public issue. See the [security policy](/support/security-policy). |

Support questions opened as issues get converted to Discussions, so starting
there is faster.

## Before you ask

Bug reports that include these get answered in one round-trip instead of
three:

- Engine version and how it runs (VS Code local, Docker, Cloud, self-hosted)
- Client and version (Python/TypeScript SDK, CLI, VS Code extension, MCP)
- The smallest `.pipe` that reproduces the problem
- The exact error text, and the output of `validate()` (the MCP `validate`
  function) on your pipeline
- What you expected instead

## Frequently asked questions

### I can't connect — connection refused. Is the engine down?

Nothing is listening on the URI you're pointing at. Start a local engine (the
[VS Code extension](/clients/vscode) or a
[self-hosted container](/operate/self-hosting) on port 5565), or set
`ROCKETRIDE_URI` to your Cloud endpoint. Details:
[Troubleshooting](/support/troubleshooting).

### I get 401 / Unauthorized against Cloud — which variable do I set?

Set `ROCKETRIDE_APIKEY`. `ROCKETRIDE_AUTH` is read only by the MCP servers,
not by the SDKs or CLI. See the
[configuration pages](/clients/python/configuration) for the full environment
table.

### My MCP client gets a 401 — is the server broken?

No. That's the OAuth discovery flow working as designed: the client follows
the `WWW-Authenticate` header to the login. If your client can't do OAuth,
send an `rr_` API key header instead. See the
[MCP connection FAQ](/connect/mcp/http/connect#faq).

### The pipeline runs but nothing comes back.

Match the method to the pipeline's source node: a `chat` source answers
`chat()`, a webhook/dropper source answers `send()` / `pipe()`. Also check
you're not reusing a stale task token.
[Troubleshooting](/support/troubleshooting) walks through it.

### How do I catch pipeline errors before running?

`validate()` in the SDKs, or the `validate` function through MCP's
`execute_read`, runs the engine's own validator server-side without starting a
task. See
[Running Pipelines](/clients/python/pipelines).

### What does "Lane mismatch / lane not supported" mean?

The output lane of one node must match an input lane the next node accepts.
Check both ends against the [node catalog](/nodes) and the lane table on
[Execution Model](/concepts/execution-model).

### Which API key goes where?

There is one kind of API key, the `rr_` account key. It authenticates the
SDKs, the CLI, MCP and the webhook door (`Authorization: Bearer rr_...`), and
whose key is on a request is who pays. For an external system that should
reach one pipeline and nothing else, mint a key scoped to that endpoint
(`developerId.pipelineId.source`) from the source node's Endpoint Info. Runs
are addressed by name, so there is no per-run key to copy. See
[MCP authentication](/connect/mcp/http/connect#authentication) and
[Endpoint authentication](/operate/security#endpoint-authentication).

### How do I set up credentials for an integration node?

A node that reaches an outside service names a connection in its config
(`"connection": "<name>"`), and you, your home team or your workspace add a
connection of its type by that name in Settings > Agent Connections; see
[Agent Connections](/concepts/how-agents-run#agent-connections). Over
MCP, call the `describe_component` function with the node's name: its
`credentials` field gives the type's standard name (`connectionName`), whether
that name finds a connection for you, and where to add one. `list_components`
lists such a node only once that name finds an active connection. These
functions return no secret values, and nothing fills a `${...}` placeholder in a pipeline. See
[Tools](/connect/mcp/http/tools#the-execute-tools).

### Why are my replayed traces empty?

The run started with `pipelineTraceLevel: 'none'`, and no request in it asked
for a level of its own: chapters and console output survive, traces don't.
Start with `summary` (or `full` when
debugging). See [run logs](/clients/python/logs) and the
MCP run-log functions (`log.chapters`, `log.read`, `log_traces` and `log_trace`, in the
`watching` group on [Tools](/connect/mcp/http/tools#functions)).

### How long are run logs kept?

30 days for every run, on a bounded log ring, evicted earlier under storage
pressure. Age eviction runs when a stream seals a new segment rather than via a
background sweeper, so idle streams rely on explicit `client.log.delete()` or
cloud bucket lifecycle policies. See [run logs](/clients/python/logs).

### My pipeline stopped by itself after ~15 minutes.

That's the idle TTL; the VS Code default is 900 seconds. Pass `ttl: 0`
("run forever") for long-lived pipelines and terminate them yourself. See
[VS Code usage](/clients/vscode/usage) and
[Running Pipelines](/clients/python/pipelines).

### My agent pipeline won't start.

Agent helpers wire via `control` connections, and each agent node has
requirements: `agent_rocketride` needs exactly one LLM and one memory node.
See [Troubleshooting](/support/troubleshooting) and
[Agents & Tools](/concepts/agents-tools-skills).

### Is my connection to Cloud encrypted?

Only if you ask for it: `http://`, `ws://`, or a bare `host:port` URI runs
unencrypted. Always use `https://` / `wss://` against Cloud. See
[Troubleshooting](/support/troubleshooting).

### The response is empty, or under a key I didn't expect.

A `response` node with a custom `laneName` puts the result under that key;
read the result's `result_types` to see which key carries which lane. See
[Troubleshooting](/support/troubleshooting).

Didn't find your problem? [Troubleshooting](/support/troubleshooting) covers
errors in depth, and the channels at the top of this page are watched.
