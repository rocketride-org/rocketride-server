---
title: From IDE to Production, One Agent End to End
sidebar_label: IDE to Production
description: Take one RocketRide agent from VS Code and a local engine through the CLI, SDK and MCP, then deploy it, roll it back and read its runs.
---

# From IDE to production, one agent end to end

This guide follows a single agent from the first edit to a deployed, observable run. Every step uses the same `agent.pipe` file. Only the engine address changes between your laptop, your own server and RocketRide Cloud.

The agent is the one from the [Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff): a chat source, a RocketRide agent, an Anthropic model and in-run memory. Save it as `agent.pipe` first.

The commands below were run against an engine in Docker (image `ghcr.io/rocketride-org/rocketride-engine`, engine 3.6.0.38) with Python SDK and CLI 1.6.0. The deploy steps ran against that self-hosted engine, not against RocketRide Cloud.

## 1. Build it in the IDE on a local engine

Install the [VS Code extension](/clients/vscode). It downloads and manages a local engine, and its editor draws and edits the same `.pipe` JSON file you commit. [Build in your IDE](/quickstart/ide-walkthrough) walks through it. If you prefer to run the engine yourself, use the Docker command in [Use RocketRide from a coding agent](/quickstart/coding-agents#run-the-engine-locally), then point the tools below at it:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
export ROCKETRIDE_ANTHROPIC_KEY=<your Anthropic key>
```

The pipeline file only names the key, as `${ROCKETRIDE_ANTHROPIC_KEY}`. The key itself stays in your environment.

## 2. Check and run it from the CLI

```bash
rocketride validate agent.pipe
rocketride start --pipeline ./agent.pipe
rocketride list
rocketride stop --token <token>
```

`validate` prints `agent.pipe: valid`. `start` prints `Pipeline started.` and a task token, and the run keeps going on the engine. `list` shows the active task with `Status: Chat ready - system is ready to accept questions`. If `ROCKETRIDE_ANTHROPIC_KEY` is not set, `start` stops with `apikey is set to ${ROCKETRIDE_ANTHROPIC_KEY}, but no variable named ROCKETRIDE_ANTHROPIC_KEY was found`. See the [CLI reference](/connect/cli) for every command.

## 3. Call it from code

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='agent.pipe')
        token = result['token']
        question = Question()
        question.addQuestion('Name one benefit of running agents on your own hardware.')
        response = await client.chat(token=token, question=question)
        await client.terminate(token)
    print(response['answers'][0])


asyncio.run(main())
```

```text
Running agents on your own hardware gives you full control over data privacy and security, ensuring sensitive information never leaves your infrastructure.
```

The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from the environment and forwards the `ROCKETRIDE_*` variables to the engine for that run. The [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript) have the same calls.

## 4. Let a coding agent work on it over MCP

A running engine serves MCP at `/mcp`. Connect Claude Code, Cursor or another MCP client to it and the agent can look up components, validate a pipeline and run it. With Claude Code:

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_local"
```

The local engine offered these 32 tools when this guide was tested: `list_components`, `describe_component`, `resolve_config`, `validate_pipeline`, `describe_pipeline`, `run_pipeline`, `run_dropper_pipe`, `send_data`, `terminate`, the `store_*` tools, `save_template`, `load_template`, the `deploy_*` tools, `monitor`, `list_running_pipelines`, `log_chapters`, `log_read`, `log_traces`, `log_trace`, `scaffold_node` and `list_integrations`. [Use RocketRide with Claude Code](/guides/claude-code) shows a validated run.

## 5. Review changes like code

Commit `agent.pipe`. When it changes, `rocketride diff --git HEAD agent.pipe` lists the node, wiring and config changes and ignores canvas moves. It exits `1` when behavior changed, so it works as a pull-request gate. See [Upgrade](/operate/upgrading#6-review-what-changed-with-rocketride-diff) and [Pipeline Diff](/clients/python/pipe-diff).

## 6. Deploy it

A deploy stores an immutable version in the engine's registry, then points a team at a version. Two things are separate: adding a version, and publishing it. Adding activates nothing.

Deploy commands use their own connection pair, so a development engine is never a silent deploy target. For a single engine, set both pairs to it:

```bash
export ROCKETRIDE_DEPLOY_URI=ws://localhost:5565
export ROCKETRIDE_DEPLOY_APIKEY=rr_local
```

Without them, `rocketride deploy add` stops with `No deployment target configured`. Deploying also needs a pipeline `name` and a `project_id` in the file; without a name it stops with `pipeline.name is required`. Add both at the top level of `agent.pipe`, for example `"name": "quick-agent"` and a UUID in `"project_id"`.

```bash
rocketride deploy add agent.pipe --comment "v1"
rocketride deploy publish <project_id> 1 --team @me
rocketride deploy list
```

```text
Deployed pipe version v1
Deploying activates nothing - publish a rung to serve it.
Published <project_id> v1 to team @me.
<project_id>  v1  enabled  quick-agent
  Team: user~local
```

Ship a change by adding a version and pointing the team at it. `--deploy-to @me` does both in one command:

```bash
rocketride deploy add agent.pipe --comment "v2 sonnet" --deploy-to @me
```

Rolling back is another publish of the earlier version, and the history keeps every step:

```bash
rocketride deploy publish <project_id> 1 --team @me
rocketride deploy history <project_id>
```

```text
Sun Dec  6 22:43:31 2026  rollback v1 team user~local
Sun Dec  6 22:43:31 2026  deploy v2 team user~local
Sun Dec  6 22:43:31 2026  publish v2
  v2 sonnet
Sun Dec  6 22:43:24 2026  deploy v1 team user~local
Sun Dec  6 22:43:19 2026  publish v1
  v1
```

Put a schedule on a source with `rocketride deploy schedule set <project_id> <source> "0 9 * * 1-5" --team @me`. `rocketride deploy schedule preview "0 9 * * 1-5"` first lists the next five firings so you can check the cron expression. Run a deployed source on demand with `rocketride deploy run <project_id> <source> --team @me`. The full table is in the [CLI reference](/connect/cli#deploy).

### Keys for deployed runs

A deployed run does not read your shell. It resolves `${ROCKETRIDE_*}` variables from the environment stored on the server for the org, team or user. Running the deployed agent without one stops with `execute failed: llm_anthropic: apikey is set to ${ROCKETRIDE_ANTHROPIC_KEY}, but no variable named ROCKETRIDE_ANTHROPIC_KEY was found. Add ROCKETRIDE_ANTHROPIC_KEY to the org, team or user environment variables, or enter the key in the node settings.` Store the key at that scope before the first scheduled or manual run. Do not paste it into the `.pipe` file.

For where to run the engine itself, see [Self-hosting](/operate/self-hosting), [Production](/operate/self-hosting/production) and [RocketRide Cloud](/operate/cloud). The same deploy commands apply; the connection pair points at the engine you chose.

## 7. Observe it

Each run writes to a run log kept per pipeline and source. After a run, read its timeline and events:

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='agent.pipe', pipelineTraceLevel='full')
        token = result['token']
        project_id, source = result['projectId'], result['source']
        question = Question()
        question.addQuestion('Name one benefit of running agents on your own hardware.')
        await client.chat(token=token, question=question)
        await client.terminate(token)

        timeline = await client.log.chapters(project_id, source)
        for track in timeline['chapters']:
            print(track['beginTime'], track.get('endTime'), track.get('outcome'))
        page = await client.log.read(project_id, source, from_seq=0, max_events=500)
        print(len(page['events']), 'events')


asyncio.run(main())
```

```text
1796625784.6755674 1796625792.8362305 cancelled
137 events
```

The run shows as `cancelled` here because the script ended it with `terminate()`. A deployed team's runs are read the same way with `team_id`. Recordings are kept up to 7 days in development and 30 days when deployed. The [run log guide](/clients/python/logs) lists every call, and [Observability](/guides/observability) maps the live and recorded views. Over MCP, the `monitor`, `log_chapters`, `log_read` and `log_traces` tools read the same data.

## What to plan for

- Each run executes in its own process. A run that crashes stops: it is not resumed from where it stopped, it is not retried for you, and there are no checkpoints. Start it again yourself, and design agents so a second run is safe.
- Deploy history and rollback are by version: rolling back means publishing an earlier version.
- Events and logs are for reading runs. A watcher you write must store anything it needs beyond the retention window.

## Related

- [Use RocketRide with Claude Code](/guides/claude-code)
- [Self-hosting](/operate/self-hosting) and [RocketRide Cloud](/operate/cloud)
- [Security](/operate/security): credentials, ports and TLS.
- [Error Handling](/guides/error-handling)
