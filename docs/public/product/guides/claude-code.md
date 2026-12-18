---
title: Use RocketRide with Claude Code
sidebar_label: Claude Code
description: Build, validate and run agents from Claude Code with RocketRide over MCP, the CLI and the Python SDK, and how that differs from Claude Managed Agents.
---

# Use RocketRide with Claude Code

Claude Code can build and run RocketRide agents. It connects to a RocketRide engine over MCP, writes the agent as a `.pipe` file, validates it against the engine, and you run it from the CLI or the SDK. The agent is not tied to Claude: the model is a node you can swap, and the engine runs on your machine, your servers or RocketRide Cloud.

This guide shows the loop end to end, then compares the approach with Claude Managed Agents so you can pick the one that fits.

> **What was tested.** The commands and messages on this page were checked against the engine 4.0 and client 2.0 code. The `/version` check, `rocketride validate` and the MCP `validate_pipeline` tool (called over HTTP, not from Claude Code) were run on December 20, 2026 against a local engine built from the develop branch (version `4.0.0.11247`, commit `4787e237d7`), so re-run them on your engine before relying on the exact results; the agent itself was not run, because it needs a model key. The facts about Claude Managed Agents come from Anthropic's overview page, read on December 15, 2026.

## 1. Start an engine

Run the engine in Docker. The full explanation of each flag is in [RocketRide for coding agents](/quickstart/coding-agents#run-the-engine-locally); the command is:

```bash
docker run -d --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  -e RR_APIKEY=rr_your_key \
  ghcr.io/rocketride-org/rocketride-engine:latest

curl http://localhost:5565/version
```

`RR_APIKEY` is the engine's key. The MCP server accepts only keys that start with `rr_`, so pick a long random value with that prefix.

## 2. Connect Claude Code over MCP

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_your_key"
```

Claude Code can then call the engine's MCP tools. They include `list_components` and `describe_component` to look up nodes, `validate_pipeline` to check a pipeline, `run_pipeline` and `send_data` to run one, `monitor`, `log_read` and `log_traces` to read runs, and the `deploy_*` tools. For RocketRide Cloud use the hosted server instead; see [Connect a Client](/connect/mcp/http/connect).

## 3. Give Claude Code the docs

In your project folder, set up the workspace:

```bash
pip install rocketride
rocketride init --uri ws://localhost:5565 --apikey rr_your_key --no-deploy
```

`init` signs in and saves `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` to `.env`, syncs the component catalog, installs the RocketRide agent docs into `.rocketride/docs/`, writes a `CLAUDE.md` stub that points Claude Code at them, and adds its entries to `.gitignore`. See the [CLI reference](/connect/cli#init-and-login).

## 4. Ask for an agent, then check it

A prompt such as this is enough:

> Create `agent.pipe`: a chat source that feeds a RocketRide agent with an Anthropic model and in-run memory, answering in one short sentence. Validate it with the rocketride MCP server.

Claude Code looks up the components, writes the file and calls `validate_pipeline`. The `.pipe` it should produce is like the one on the [Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff), with `"schema": 2` at its root. To see the verdict on its own, save the server definition as `mcp.json` (`{"mcpServers":{"rocketride-local":{"type":"http","url":"http://localhost:5565/mcp","headers":{"Authorization":"Bearer rr_your_key"}}}}`) and run:

```bash
claude -p "Use the rocketride-local MCP server's validate_pipeline tool on agent.pipe (read the file and pass its contents). Reply with only the verdict." \
  --mcp-config mcp.json --strict-mcp-config \
  --allowedTools "mcp__rocketride-local__validate_pipeline,Read"
```

`validate_pipeline` returns `{ok, errors, warnings}`, with `ok` false when there are errors. Add an Anthropic connection in Settings > Agent Connections and choose it for `llm_1`. That page is in the [VS Code extension](/clients/vscode): to use this Docker engine from it, choose Direct Connect, set Host URL to `http://localhost:5565` and API Key to your key.

You can also validate without Claude Code, with the CLI:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key
rocketride validate agent.pipe
```

## 5. Run the agent

The model's API key is not in the file or your shell: it is the connection you chose for `llm_1` in step 4.

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='agent.pipe')
        token = result['token']
        question = Question()
        question.addQuestion('What does an agent runtime do, in one sentence?')
        try:
            response = await client.chat(token=token, question=question)
        finally:
            await client.terminate(token)
    print(response['answers'][0])


asyncio.run(main())
```

Save it as `run.py` and run it with the same two variables set:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key
python run.py
```

It prints the model's one-sentence answer. Claude Code can write and run this script for you. The same `agent.pipe` runs on RocketRide Cloud by changing `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. Your local connection stays on the local engine, so on Cloud validate the file, then add an Anthropic connection in Settings > Agent Connections and choose it for `llm_1` before you run it; without one the run is refused with `TASK_AUTH_REQUIRED`, naming the node. When you change the file later, `rocketride diff --git HEAD agent.pipe` shows what changed; see [Upgrade](/operate/upgrading#6-review-what-changed-with-rocketride-diff).

## RocketRide and Claude Managed Agents

[Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview) is Anthropic's pre-built agent harness that runs in managed infrastructure. It is a different kind of product from an engine you run yourself, and each fits some jobs better. The facts about Managed Agents below come from Anthropic's overview page; check it for the current state, since the feature is in beta.

| | Claude Managed Agents | RocketRide |
| --- | --- | --- |
| What it is | A pre-built agent harness that runs in infrastructure Anthropic manages. | An open source engine (MIT) you run in Docker, on your own hosts, or use as RocketRide Cloud. |
| Models | Claude models. The overview lists only Claude models as supported. | Any provider that has an LLM node. The model is one node in the pipeline, so changing it is a config change. |
| Agent loop and tools | Built in: bash, file operations, web search and fetch, MCP servers. An agent is defined by its model, system prompt, tools, MCP servers and skills. | The RocketRide agent node, plus CrewAI, LangChain, LlamaIndex and Deep Agents agents as nodes, with tools you wire to them, including MCP tools. |
| Where it runs | Anthropic's cloud sandbox, or sandboxes on your infrastructure. Anthropic also offers the whole service self-hosted, as self-hosted Managed Agents. | Your machine, your servers or RocketRide Cloud. The same `.pipe` file runs on all of them. |
| Long-running and stateful work | Anthropic positions it for long-running and asynchronous work, with recurring runs on a cron schedule through scheduled deployments. Sessions are stateful, and transcripts persist until you delete them. | A run lives on the engine until it is stopped or its idle time runs out. A crashed run stops and is not resumed or retried for you; there are no checkpoints. Deployed pipelines can run on a cron schedule. |
| Data handling | Anthropic states it is not eligible for Zero Data Retention, except self-hosted Managed Agents under Legacy ZDR. | The engine runs where you put it. What leaves it is what your nodes send to model and tool providers. |

When Managed Agents fits better: you want Claude only, you want Anthropic's harness (run by Anthropic or self-hosted), and your tasks are long-running, asynchronous or scheduled sessions. When RocketRide fits better: you want to choose or mix models, run the same file on your machine, your servers or in Cloud, put several agents and frameworks in one app, and read each run's log and trace from one place. They are not exclusive: a Claude Code session can use either.

## Related

- [RocketRide for coding agents](/quickstart/coding-agents): the shortest path, with the CLI and SDK checks.
- [HTTP MCP Server](/connect/mcp/http): every MCP tool.
- [Advanced Agents](/guides/advanced-agents): multi-agent patterns.
- [Observability](/guides/observability): reading runs.
