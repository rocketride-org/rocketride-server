# RocketRide Python SDK for AI agents

<p align="center">
  <img src="./assets/banner-python.png" alt="RocketRide Python SDK" width="900">
</p>

<p align="center">
  RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale. Python SDK and CLI.
</p>

The RocketRide Python SDK starts and calls AI agents from Python. Start an agent or pipeline from a `.pipe` file on a RocketRide engine, send it a question with `chat()` or data with `send()`, and read the answer. Self-host the engine with Docker or the VS Code extension, or use RocketRide Cloud; coding agents reach the same engine over MCP. MIT licensed.

**Build your first agent:** follow [Build your first agent](https://docs.rocketride.ai/quickstart/first-agent/) or start from a ready agent template in [examples/agent-templates](https://github.com/rocketride-org/rocketride-server/tree/develop/examples/agent-templates) (support triage, research assistant, review loop and more), then run it from Python. The templates use a `chat` source, so ask them with `client.chat()` as shown in [Chat](https://docs.rocketride.ai/clients/python/chat), not with the `send()` call in the Quick Start below.

<p align="center">
  <a href="https://pypi.org/project/rocketride/"><img src="https://img.shields.io/pypi/v/rocketride?color=222223&label=PyPI" alt="PyPI"></a>
  <a href="https://github.com/rocketride-org/rocketride-server"><img src="https://img.shields.io/github/stars/rocketride-org/rocketride-server?style=flat&color=238636&label=GitHub&logo=github&logoColor=white" alt="GitHub"></a>
  <a href="https://discord.gg/PMXrtenMsY"><img src="https://img.shields.io/badge/Discord-Join-370b7a?logo=discord&logoColor=white" alt="Discord"></a>
  <a href="https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE"><img src="https://img.shields.io/badge/License-MIT-41b6e6" alt="MIT License"></a>
</p>

**Full documentation: [docs.rocketride.ai/clients/python](https://docs.rocketride.ai/clients/python)** — guides, the complete API reference, and worked examples.

**Using a coding agent?** Start at the [coding-agents start page](https://docs.rocketride.ai/quickstart/coding-agents/): the MCP connect command, the address, and how to sign in through your browser or with an API key.

## Quick Start

```bash
pip install rocketride
```

```python
import asyncio
from rocketride import RocketRideClient


async def main():
    async with RocketRideClient(uri='https://api.rocketride.ai', auth='my-key') as client:
        result = await client.use(filepath='pipeline.pipe')
        token = result['token']
        out = await client.send(token, 'Hello, pipeline!', objinfo={'name': 'input.txt'}, mimetype='text/plain')
        print(out)
        await client.terminate(token)


asyncio.run(main())
```

`send()` / `send_files()` are for pipelines whose **source** is `webhook` or `dropper`;
if your pipeline source is `chat`, use `client.chat()` instead. Don't have a pipeline
yet? Start from an [agent template](https://github.com/rocketride-org/rocketride-server/tree/develop/examples/agent-templates), or build one visually with the [RocketRide IDE extension](https://docs.rocketride.ai/quickstart/ide-walkthrough).

**What `send()` returns.** `send()` returns a dictionary. For a pipeline that ends in a Return Text node it looks like this:

```python
{'name': 'input.txt', 'path': '', 'result_types': {'text': 'text'}, 'text': ['Hello, pipeline!\n\n'], 'objectId': '...'}
```

- The result sits under the name of the lane it came out of (`text`, `answers`, `documents`, and so on) or under a key the response node sets; `result_types` lists those keys.
- Pass a `mimetype` that matches the data (`'text/plain'` for text): without it the data is sent as `application/octet-stream`, may reach no node, and you get a dictionary with no result key and no error.
- If a node fails while processing the data, `send()` usually still returns a dictionary, with the failure under an `error` key, so check for it.
- `send()` raises `PipeException` (`rocketride.core.exceptions`) when the server rejects opening, writing to or closing the pipe, which includes a node failing on a `text/plain` body (the engine holds a body up to 8 MiB and passes it on when the pipe closes; a larger one reaches the nodes as it is written).
- When you pass `on_sse` and the server rejects subscribing to its events, `send()` raises `CommandException` instead (Python only). If `request_timeout` is set and the subscription request times out, it raises `asyncio.TimeoutError`.
- For a `chat` source, use `chat()`, which returns the answer in `answers` unless the response node sets another key.

The SDK is async-first (built on `asyncio` and `websockets`), includes the
`rocketride` [CLI](https://docs.rocketride.ai/connect/cli), and covers the full
engine surface: pipeline execution, streaming data, chat, deployments with cron
schedules, server-side file storage, and run-log replay.

## What is RocketRide?

[RocketRide](https://rocketride.ai) is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale. It spans the full AI Development Lifecycle (AIDLC): build,
stage, test, release and maintain. Its rapidly growing node library includes agents,
models, vector/graph/SQL databases, OCR, tools, data stores, NER and more. MIT licensed. Self-host on your own infrastructure or deploy to RocketRide Cloud.

Agents decide their steps at runtime: a pipeline's wiring is fixed, but an agent node inside it
plans, calls tools, reads the results and plans again, checks its own work, and hands tasks to
other agents. See [How agents run](https://docs.rocketride.ai/concepts/how-agents-run).

**What to know before you choose RocketRide.**

- **It needs an engine.** Pipelines run in the RocketRide engine, a separate process this SDK talks to. The VS Code extension starts a local one for you, a server runs it with one `docker run` command, or use RocketRide Cloud.
- **Agents.** `agent_rocketride` plans, calls tools and hands tasks to other agents. It cannot yet resume a run after the engine stops, pause for a person, or keep a conversation without the history you send.
- **Portable.** A pipeline is plain JSON (a `.pipe` file or an object in your code), MIT licensed, and runs on Cloud or your own engine, except nodes tied to one side (Cloud database nodes keep their data on the server that wrote it, and `rocketride_graph` needs Cloud or a database broker; local-file nodes do not run on Cloud, and MCP client nodes there need an MCP server connection whose transport is Streamable HTTP or the legacy HTTP+SSE, not STDIO).
- **Testable and debuggable.** Build pipelines in code and test them; most nodes are Python, flow events show each step of a run that sets `pipelineTraceLevel` to a level other than `'none'`, such as `'summary'`, and `on_sse` shows what nodes send while they work.

The full list, with links, is in the [project README](https://github.com/rocketride-org/rocketride-server#what-you-should-know-before-choosing-rocketride).

## Configuration

| Variable | Description |
| --- | --- |
| `ROCKETRIDE_URI` | Server URI (e.g. `wss://api.rocketride.ai` or `ws://localhost:5565`) |
| `ROCKETRIDE_APIKEY` | API key for authentication |

The address can start with `https://` or `wss://` (both open a secure WebSocket connection; the client converts it) or with `http://`, `ws://` or a bare `host:port` for a plain `ws://` connection. Use `https://` or `wss://` for Cloud.

All constructor options, timeouts, and reconnection behavior:
[Configuration](https://docs.rocketride.ai/clients/python/configuration).

## Documentation

- [Overview & quickstart](https://docs.rocketride.ai/clients/python)
- [Running pipelines](https://docs.rocketride.ai/clients/python/pipelines) · [Sending data](https://docs.rocketride.ai/clients/python/data) · [Chat](https://docs.rocketride.ai/clients/python/chat)
- [Deployments](https://docs.rocketride.ai/clients/python/deploy) · [File storage](https://docs.rocketride.ai/clients/python/storage) · [Run logs](https://docs.rocketride.ai/clients/python/logs)
- Worked example: run a deployed source now with [`deploy.run()`](https://docs.rocketride.ai/clients/python/deploy#run-a-deployed-source-now-with-deployrun).
- [Error handling](https://docs.rocketride.ai/clients/python/errors) · [API reference](https://docs.rocketride.ai/clients/python/reference) · [Examples](https://docs.rocketride.ai/clients/python/examples)

## Links

- [Documentation](https://docs.rocketride.ai/clients/python)
- [GitHub](https://github.com/rocketride-org/rocketride-server)
- [Discord](https://discord.gg/PMXrtenMsY)
- [Release notes](https://docs.rocketride.ai/support/release-notes)

## License

MIT - see [LICENSE](https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE).
