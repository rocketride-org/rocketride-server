---
title: Take an Agent to Production
sidebar_label: Agent to Production
description: Take one RocketRide agent from VS Code and a local engine through the CLI, SDK and MCP, then deploy it, roll it back and read its runs.
---

# Take an agent to production

This guide follows a single agent from the first edit to a deployed, observable run. Every step uses the same `agent.pipe` file. Only the engine address changes between your laptop, your own server and RocketRide Cloud.

The agent is the one from the [Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff): a chat source, a RocketRide agent, an Anthropic model and in-run memory. Save it as `agent.pipe` first.

The outputs shown were recorded on engine 3.6 (image `ghcr.io/rocketride-org/rocketride-engine`, engine 3.6.0.38) in Docker, with Python SDK and CLI 1.6.0. The deploy steps ran against that self-hosted engine, not against RocketRide Cloud.

## 1. Build it in the IDE on a local engine

Install the [VS Code extension](/clients/vscode). It downloads and manages a local engine, and its editor draws and edits the same `.pipe` JSON file you commit. [Build in your IDE](/quickstart/ide-walkthrough) walks through it. If you prefer to run the engine yourself, use the Docker command in [RocketRide for coding agents](/quickstart/coding-agents#run-the-engine-locally), then point the tools below at it:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

With the extension's engine you need no exports: the extension writes `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` to `.env` in the workspace folder, and the CLI and Python SDK read `.env` from the current directory. Run the commands below from that folder. The TypeScript SDK reads only `process.env`, so load `.env` yourself, for example with `node --env-file=.env`; without it, the client connects to RocketRide Cloud. Values already set in your shell take precedence over `.env`, so if you exported the Docker values above, run `unset ROCKETRIDE_URI ROCKETRIDE_APIKEY` first.

The model key is not in the pipeline file or your shell: it is a connection. Add an Anthropic connection in Settings > Agent Connections. After `rocketride validate` in step 2 records the pipeline, choose that connection for `llm_1`, then start it.

## 2. Check and run it from the CLI

```bash
rocketride validate agent.pipe
rocketride start --pipeline ./agent.pipe
rocketride list
rocketride stop --token <token>
```

The first `validate` reports that `llm_1` has no connection chosen, prints `agent.pipe: invalid` and exits 1. That is expected: it records what the pipeline needs. Choose the connection for `llm_1` in Settings > Agent Connections, and `validate` then prints `agent.pipe: valid`. `start` prints `Pipeline started.` and a task token, and the run keeps going on the engine. `list` shows the active task with `Status: Chat ready - system is ready to accept questions`. If no connection is chosen for `llm_1`, the start is refused with `TASK_AUTH_REQUIRED` naming the node. See the [CLI reference](/connect/cli) for every command.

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
        try:
            response = await client.chat(token=token, question=question)
        finally:
            await client.terminate(token)
    print(response['answers'][0])


asyncio.run(main())
```

```text
Running agents on your own hardware gives you full control over data privacy and security, ensuring sensitive information never leaves your infrastructure.
```

That is the model's wording, not a property of this pipeline: `llm_anthropic` sends each question to Anthropic. To keep prompts on your hardware, use a local model ([Local Models](/guides/local-models)).

The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from the environment and forwards the `ROCKETRIDE_*` variables to the engine for that run. The [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript) have the same calls.

## 4. Let a coding agent work on it over MCP

A running engine serves MCP at `/mcp`. Connect Claude Code, Cursor or another MCP client to it and the agent can look up components, validate a pipeline and run it. With Claude Code:

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_local"
```

These values are for the Docker engine from step 1. The extension's Local engine starts on a new port in each VS Code window, so point MCP clients and deploy commands at the Docker engine. To use that engine from the extension, choose Direct Connect, set Host URL to `http://localhost:5565` and API Key to `rr_local`.

On engine 3.6, the local engine's tools included `list_components`, `describe_component`, `resolve_config`, `validate_pipeline`, `describe_pipeline`, `run_pipeline`, `run_dropper_pipe`, `send_data`, `terminate`, the `store_*` tools, `save_template`, `load_template`, the `deploy_*` tools, `monitor`, `list_running_pipelines`, `log_chapters`, `log_read`, `log_traces`, `log_trace`, `scaffold_node` and `list_integrations`. [Use RocketRide with Claude Code](/guides/claude-code) shows a validated run.

## 5. Review changes like code

Commit `agent.pipe`. When it changes, `rocketride diff --git HEAD agent.pipe` lists the node, wiring and config changes and ignores canvas moves. It exits `1` when behavior changed. In a pull-request check, compare against the base branch instead, for example `rocketride diff --git origin/main agent.pipe`, so the check fails when the pull request changes behavior. See [Upgrade](/operate/upgrading#6-review-what-changed-with-rocketride-diff) and [Pipeline Diff](/clients/python/pipe-diff).

## 6. Deploy it

A deploy stores an immutable version in the engine's registry, then points a team at a version. Two things are separate: adding a version, and publishing it. Adding activates nothing.

Deploy commands use their own connection pair, so a development engine is never a silent deploy target. For a single engine, set both pairs to it:

```bash
export ROCKETRIDE_DEPLOY_URI=ws://localhost:5565
export ROCKETRIDE_DEPLOY_APIKEY=rr_local
```

Without them, `rocketride deploy add` stops with `No deployment target configured`. The CLI names the pipeline from its top-level `name` field, or from the file name when there is none, so this file deploys as `agent`. The run below added `"name": "quick-agent"` at the top level of `agent.pipe`. The `project_id` is already there: every run needs one.

On the Docker engine from step 1, deploy versions, their history and schedules live in the engine's file store inside the container. That command does not mount it, so they are lost when the container is replaced. Before the first deploy, add the store volume and set its owner as [Persistence](/operate/self-hosting/docker#persistence) describes.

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

This output and the history below were recorded on engine 3.6. On 4.0, `deploy add` also prints `Project: <project_id>`, the id the next commands take, and the team shows as `=user/<uid>` instead of `user~local`.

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

The chat source in `agent.pipe` is a request source: its callers start it, so it takes no schedule and `rocketride deploy run` refuses it. For a source that runs on its own, put a schedule on it with `rocketride deploy schedule set <project_id> <source> "0 9 * * 1-5" --team @me`. `rocketride deploy schedule preview "0 9 * * 1-5"` first lists the next five firings so you can check the cron expression. Run such a source on demand with `rocketride deploy run <project_id> <source> --team @me`. The full table is in the [CLI reference](/connect/cli#deploy). A scheduled run without `--ttl` lasts until the pipeline exits, and the scheduler skips a firing while the previous run is still active.

### Keys for deployed runs

A deployed run takes the model key from the Anthropic connection chosen for `llm_1`, not from your shell. In Settings > Agent Connections, choose it for the level that runs the agent: yourself, the team or the workspace. A run with no connection chosen for the node is refused with `TASK_AUTH_REQUIRED` naming the node.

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
        run = timeline['chapters'][-1]
        events, cursor = [], None
        while True:
            page = await client.log.read(project_id, source, from_seq=run['beginSeq'], cursor=cursor, max_events=500)
            events += page['events']
            cursor = page.get('nextSeq')
            if cursor is None:
                break
        print(len(events), 'events')


asyncio.run(main())
```

```text
1796625784.6755674 1796625792.8362305 cancelled
137 events
```

The run shows as `cancelled` here because the script ended it with `terminate()`. A deployed run's log is read the same way: pass `team_id` for a team's deployment, or `run_kind='deploy'` for a `--team @me` deployment such as the one above. Recordings are kept up to 7 days in development and 30 days when deployed. The [run log guide](/clients/python/logs) lists every call, and [Observability](/guides/observability) maps the live and recorded views. Over MCP, the `monitor`, `log_chapters`, `log_read` and `log_traces` tools read the same data.

## What to plan for

- Pipelines with the same shape (the same nodes, wiring and source, whatever their settings) share one engine process. Unpublished runs share it only with the same user's runs; published pipelines share it with every caller, whoever owns them. Each run keeps its own settings and connections, but a crash stops the requests in progress on all of them. A pipeline whose source runs by itself, such as Telegram, Discord or a scan, gets a process of its own. A run that crashes stops: it is not resumed from where it stopped, it is not retried for you, and there are no checkpoints. Start it again yourself, and design agents so a second run is safe. The exception is a pipeline whose source drives itself, such as a schedule or a listener: if its engine crashes after it started, the server starts it again after 5 seconds, doubling the wait each time, up to 5 times an hour. After the fifth restart in an hour it stays stopped until you start it again. An engine that fails before it starts is not restarted.
- Deploy history and rollback are by version: rolling back means publishing an earlier version.
- Events and logs are for reading runs. A watcher you write must store anything it needs beyond the retention window.

## Related

- [Use RocketRide with Claude Code](/guides/claude-code)
- [Self-hosting](/operate/self-hosting) and [RocketRide Cloud](/operate/cloud)
- [Security](/operate/security): credentials, ports and TLS.
- [Error Handling](/guides/error-handling)
