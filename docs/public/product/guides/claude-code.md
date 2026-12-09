---
title: Use RocketRide with Claude Code
sidebar_label: Claude Code
description: Build, validate and run agents from Claude Code with RocketRide over MCP, the CLI and the Python SDK, and how that differs from Claude Managed Agents.
---

# Use RocketRide with Claude Code

Claude Code can build and run RocketRide agents. It connects to a RocketRide engine over MCP, writes the agent as a `.pipe` file, validates it against the engine, and you run it from the CLI or the SDK. The agent is not tied to Claude: the model is a node you can swap, and the engine runs on your machine, your servers or RocketRide Cloud.

This guide shows the loop end to end, then compares the approach with Claude Managed Agents so you can pick the one that fits.

## 1. Start an engine

Run the engine in Docker. The full explanation of each flag is in [RocketRide for coding agents](/quickstart/coding-agents#run-the-engine-locally); the command is:

```bash
docker run -d --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  -e RR_APIKEY=rr_local \
  -e RR_MCP_ENGINE_URI=ws://127.0.0.1:5565 \
  ghcr.io/rocketride-org/rocketride-engine:latest

curl http://localhost:5565/version
```

## 2. Connect Claude Code over MCP

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_local"
```

Claude Code can then call the engine's MCP tools. They include `list_components` and `describe_component` to look up nodes, `validate_pipeline` to check a pipeline, `run_pipeline` and `send_data` to run one, `monitor`, `log_read` and `log_traces` to read runs, and the `deploy_*` tools. For RocketRide Cloud use the hosted server instead; see [Connect a Client](/connect/mcp/http/connect).

## 3. Give Claude Code the docs

In your project folder, set up the workspace:

```bash
pip install rocketride
rocketride init --uri ws://localhost:5565 --apikey rr_local --no-deploy
```

`init` syncs the component catalog into `.rocketride/`, installs the RocketRide agent docs into `.rocketride/docs/`, and writes a `CLAUDE.md` that tells Claude Code to read them before it writes any RocketRide code. It also creates `apps/`, `nodes/` and `pipelines/` folders and adds `.rocketride/` and `.env` to `.gitignore`. See the [CLI reference](/connect/cli#init-and-login).

## 4. Ask for an agent, then check it

A prompt such as this is enough:

> Create `agent.pipe`: a chat source that feeds a RocketRide agent with an Anthropic model and in-run memory, answering in one short sentence. Validate it with the rocketride MCP server.

Claude Code looks up the components, writes the file and calls `validate_pipeline`. The `.pipe` it should produce is the one on the [Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff). To see the verdict on its own, save the server definition as `mcp.json` (`{"mcpServers":{"rocketride-local":{"type":"http","url":"http://localhost:5565/mcp","headers":{"Authorization":"Bearer rr_local"}}}}`) and run:

```bash
claude -p "Use the rocketride-local MCP server's validate_pipeline tool on agent.pipe (read the file and pass its contents). Reply with only the verdict." \
  --mcp-config mcp.json --strict-mcp-config \
  --allowedTools "mcp__rocketride-local__validate_pipeline,Read"
```

On a fresh engine the first verdict is an error: `llm_1` needs a credential. That validation records what the pipeline needs, so you can now add an Anthropic connection in Settings > Agent Connections and choose it for `llm_1`. That page is in the [VS Code extension](/clients/vscode): to use this Docker engine from it, choose Direct Connect, set Host URL to `http://localhost:5565` and API Key to `rr_local`. Run the command again and the verdict is:

```text
Valid: no errors, no warnings.
```

You can also validate without Claude Code, with the CLI:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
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

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
python run.py
```

```text
An agent runtime is the execution environment that manages an agent's lifecycle, state, and tool interactions to enable it to perceive, reason, and act autonomously toward a goal.
```

Claude Code can write and run this script for you. The same `agent.pipe` runs on RocketRide Cloud by changing `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. Your local connection stays on the local engine, so on Cloud validate the file, then add an Anthropic connection in Settings > Agent Connections and choose it for `llm_1` before you run it; without one the run is refused with `TASK_AUTH_REQUIRED`. When you change the file later, `rocketride diff --git HEAD agent.pipe` shows what changed; see [Upgrade](/operate/upgrading#6-review-what-changed-with-rocketride-diff).

## RocketRide and Claude Managed Agents

[Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview) is Anthropic's hosted agent harness. It is a different kind of product from an engine you run yourself, and each fits some jobs better. The facts about Managed Agents below come from Anthropic's overview page; check it for the current state, since the feature is in beta.

| | Claude Managed Agents | RocketRide |
| --- | --- | --- |
| What it is | A pre-built agent harness that runs in infrastructure Anthropic manages. | An open source engine (MIT) you run in Docker, on your own hosts, or use as RocketRide Cloud. |
| Models | Claude models. Anthropic's page lists only Claude models as supported. | Any provider that has an LLM node. The model is one node in the pipeline, so changing it is a config change. |
| Agent loop and tools | Built in: bash, file operations, web search and fetch, MCP servers. Skills and MCP servers are part of the agent definition. | The RocketRide agent node, plus CrewAI, LangChain, LlamaIndex and Deep Agents agents as nodes, with tools you wire to them, including MCP tools. |
| Where it runs | Anthropic's cloud sandbox, or sandboxes on your infrastructure. Anthropic also offers the whole service self-hosted, as self-hosted Managed Agents. | Your machine, your servers or RocketRide Cloud. The same `.pipe` file runs on all of them. |
| Long-running and stateful work | Anthropic positions it for long-running and asynchronous work, with recurring runs on a cron schedule through scheduled deployments. Sessions are stateful, and transcripts persist until you delete them. | Pipelines with the same shape (the same nodes, wiring and source, whatever their settings) share one engine process. Unpublished runs share it only with the same user's runs; published pipelines share it with every caller, whoever owns them. Each run keeps its own settings and connections, but a crash stops the requests in progress on all of them. A pipeline whose source runs by itself, such as Telegram, Discord or a scan, gets a process of its own. A crashed run stops and is not resumed or retried for you; there are no checkpoints. Schedules exist for deployed pipelines. |
| Data handling | Anthropic states it is not eligible for Zero Data Retention, except self-hosted Managed Agents under Legacy ZDR. | The engine runs where you put it. What leaves it is what your nodes send to model and tool providers. |

When Managed Agents fits better: you want Claude only, you want Anthropic's harness (run by Anthropic or self-hosted), and your tasks are long-running, asynchronous or scheduled sessions. When RocketRide fits better: you want to choose or mix models, run the same file on your machine, your servers or in Cloud, put several agents and frameworks in one app, and read each run's log and trace from one place. They are not exclusive: a Claude Code session can use either.

## Related

- [RocketRide for coding agents](/quickstart/coding-agents): the shortest path, with the CLI and SDK checks.
- [HTTP MCP Server](/connect/mcp/http): every MCP tool.
- [Advanced Agents](/guides/advanced-agents): multi-agent patterns.
- [Observability](/guides/observability): reading runs.
