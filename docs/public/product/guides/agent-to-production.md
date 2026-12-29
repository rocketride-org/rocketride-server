---
title: Take an Agent to Production
sidebar_label: Agent to Production
description: Take one RocketRide agent from VS Code and a local engine through the CLI, SDK and MCP to production, then deploy it, roll it back and read its runs.
---

# Take an agent to production

This guide follows one agent from the first edit to a deployed run you can observe. Every step uses the same `agent.pipe` file. Only the engine address changes between your laptop, your own server and RocketRide Cloud.

## The agent

Save this as `agent.pipe`. It is a complete agent: a chat source, a RocketRide agent, an Anthropic model, in-run memory and an answers response. The model key is not in the file: `llm_1` names an Anthropic connection called `Anthropic`, which step 1 adds.

```json
{
  "schema": 2,
  "project_id": "agent",
  "source": "chat_1",
  "components": [
    { "id": "chat_1", "provider": "rocketride.chat", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" } },
    {
      "id": "agent_1",
      "provider": "rocketride.agent_rocketride",
      "config": { "instructions": ["Answer in one short sentence."], "max_waves": 5 },
      "input": [{ "lane": "questions", "from": "chat_1" }]
    },
    {
      "id": "llm_1",
      "provider": "rocketride.llm_anthropic",
      "config": { "connection": "Anthropic", "model": "claude-haiku-5-5" },
      "control": [{ "classType": "llm", "from": "agent_1" }]
    },
    {
      "id": "memory_1",
      "provider": "rocketride.memory_internal",
      "config": {},
      "control": [{ "classType": "memory", "from": "agent_1" }]
    },
    {
      "id": "response_1",
      "provider": "rocketride.response_answers",
      "config": { "laneName": "answers" },
      "input": [{ "lane": "answers", "from": "agent_1" }]
    }
  ]
}
```

## 1. Build it in the IDE on a local engine

Install the [VS Code extension](/clients/vscode). It downloads and manages a local engine, and its editor draws and edits the same `.pipe` JSON file you commit. [Build in your IDE](/quickstart/ide-walkthrough) walks through it. To run the engine yourself instead, use the Docker command in [RocketRide for coding agents](/quickstart/coding-agents#run-the-engine-locally) and point the tools below at it:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key   # the engine's RR_APIKEY (rr_local in that command)
```

The model key is not in the pipeline file or your shell: it is a connection. `llm_1` names it in its config (`"connection": "Anthropic"`), and a run looks that name up as your own connection, then your home team's, then the workspace's. Add an Anthropic connection called `Anthropic` in Settings > Agent Connections if none of those has one, then run `rocketride validate agent.pipe`. That page is in the VS Code extension; to use a Docker engine from it, choose Direct Connect and enter the engine's address and key.

## 2. Check and run it from the CLI

```bash
rocketride validate agent.pipe
rocketride start --pipeline ./agent.pipe
rocketride list
rocketride stop --token '<control id>'
```

`validate` prints `agent.pipe: valid` and exits `0`, or `agent.pipe: invalid` with the errors and exits `1`. It exits `2` when no file got a verdict from the engine: the engine could not be reached, the file is not valid JSON, or the engine refused it before checking (for example a pipeline without `"schema": 2`, which still prints `invalid` with the reason). `start` prints `Pipeline started.` and the run's control id after `Token:`, and the run keeps going on the engine. The control id (`=control/<32 hex>`) is valid only while the run lives; pass it to `stop`. If the name `llm_1` gives finds no connection, the start is refused with `TASK_AUTH_REQUIRED`, naming the node. The [CLI reference](/connect/cli) lists every command.

## 3. Call it from code

```python
import asyncio
import uuid
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        # A run id of its own, so this never attaches to (and then stops) another live run of agent.pipe
        result = await client.use(filepath='agent.pipe', token=f'agent-{uuid.uuid4().hex[:8]}')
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

The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from the environment. It sends no environment values with the run: the model key comes from the connection. `result['address']` holds the run's address, `developerId.pipelineId.source`, where the pipeline id is the `token` you passed. The answer is the model's wording: `llm_anthropic` sends each question to Anthropic. To keep prompts on your hardware, use a local model ([Local Models](/guides/local-models)). The [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript) have the same calls, and [Run RocketRide with curl](/connect/curl) shows the same run over HTTP.

## 4. Let a coding agent work on it over MCP

A running engine serves MCP at `/mcp`. Connect Claude Code, Cursor or another MCP client to it, and the agent can look up components, validate a pipeline and run it. See [Connect a coding agent](/quickstart/coding-agents#use-it-over-mcp-locally) for the command; the MCP server accepts only keys that start with `rr_`. It lists five tools: `search`, `execute_read`, `execute_write`, `execute_destructive` and `upload_file`. The agent calls `search` to find a function, such as `list_components`, `validate`, `submit` or `deploy.add`, then runs it with the execute tool `search` names. [Build an agent with Claude Code](/quickstart/coding-agents#build-an-agent-with-claude-code) walks through the loop.

## 5. Review changes like code

Commit `agent.pipe`. When it changes, `rocketride diff --git HEAD agent.pipe` lists the node, wiring and config changes and ignores canvas moves. It exits `1` when behavior changed. In a pull-request check, compare against the base branch instead, for example `rocketride diff --git origin/main agent.pipe`, so the check fails when the pull request changes behavior. See [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6#6-review-what-changed-with-rocketride-diff) for a run of it, and [Pipeline Diff](/clients/python/pipe-diff) for every flag.

## 6. Deploy it

A deploy stores an immutable version in the engine's registry, then points a team at a version. Adding a version and publishing it are separate steps: adding activates nothing.

Deploy commands use their own connection pair, so a development engine is never a silent deploy target. For a single engine, set both pairs to it:

```bash
export ROCKETRIDE_DEPLOY_URI=ws://localhost:5565
export ROCKETRIDE_DEPLOY_APIKEY=rr_your_key
```

On the Docker engine from step 1, deploy versions, their history and schedules live in the engine's file store at `/home/rocketride/.rocketlib/store`, beside the saved connections, not on the `/opt/data` volume. Mount a volume on `/home/rocketride` (`-v rocketride-home:/home/rocketride`) before the first deploy, or they are lost when the container is replaced; [Run the Engine in Docker](/operate/self-hosting/docker#persistence) explains it and [Production](/operate/self-hosting/production#run-agents-with-docker-compose) has the compose file.

```bash
rocketride deploy add agent.pipe --comment "v1"
rocketride deploy publish <project_id> <version> --team @me
rocketride deploy list
```

`deploy add` prints `Deployed pipe version v<version>` (v1 on a new project; use that number in `publish`), then `Project: <project_id>` (the id the next commands take), then `Deploying activates nothing - publish a rung to serve it.` `deploy publish` prints `Published <project_id> v1` and the team. `deploy list` shows each deployment and its team.

Ship a change by adding a version and pointing the team at it. `--deploy-to @me` does both in one command:

```bash
rocketride deploy add agent.pipe --comment "v2 sonnet" --deploy-to @me
```

The command then says where the version serves: `Published to @me: v2 is live there.` If that publication was switched off earlier, it says `@me now points to v2, but it is <state>, so nothing serves it.` `rocketride deploy versions <project_id>` lists each version with its state (private, submit, ready, rejected or failed; none on a version stored before versions had one).

Rolling back is another publish of the earlier version, and the history keeps every step:

```bash
rocketride deploy publish <project_id> <earlier version> --team @me
rocketride deploy history <project_id>
```

The chat source in `agent.pipe` is a request source: callers start it, so it takes no schedule. For a source that runs on its own, set a schedule with `rocketride deploy schedule set <project_id> <source> "0 9 * * 1-5" --team @me`. `rocketride deploy schedule preview "0 9 * * 1-5"` first checks the cron expression and lists its next firings. A listener source (Telegram, Discord) also needs a run window in seconds: add `--ttl <seconds>` to `schedule set`, or the schedule is refused. Run such a source on demand with `rocketride deploy run <project_id> <source> --team @me`. The full table is in the [CLI reference](/connect/cli#deploy).

### Keys for deployed runs

A deployed run takes the model key from the connection `llm_1` names, not from your shell. A run by a person looks the name up on their own, their home team's and the workspace's connections. A run with no person (a schedule, a webhook) starts at the level the pipeline was published on: a team publication reads the team, then the workspace. So add the `Anthropic` connection at that level in Settings > Agent Connections. A run whose name finds no connection is refused with `TASK_AUTH_REQUIRED`, naming the node.

For where to run the engine itself, see [Self-hosting](/operate/self-hosting), [Production](/operate/self-hosting/production) and [RocketRide Cloud](/operate/cloud). The same deploy commands apply; the connection pair points at the engine you chose.

## 7. Observe it

Each run writes to a run log kept per pipeline and source. After a run, read its timeline and its events:

```python
import asyncio
import json
import uuid
from rocketride import RocketRideClient
from rocketride.schema import Question

pipe = json.load(open('agent.pipe'))
# A run id of its own: the run never attaches to another live run of agent.pipe, and its log is kept under this id
project_id, source = f'agent-{uuid.uuid4().hex[:8]}', pipe['source']


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='agent.pipe', token=project_id, pipelineTraceLevel='full')
        token = result['token']
        question = Question()
        question.addQuestion('Name one benefit of running agents on your own hardware.')
        try:
            await client.chat(token=token, question=question)
        finally:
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

A run the script ends with `terminate()` shows as `cancelled`. A deployed run's log is read the same way, on the deployment engine: when it is not your development engine, open the client with `RocketRideClient(uri=os.environ['ROCKETRIDE_DEPLOY_URI'], auth=os.environ['ROCKETRIDE_DEPLOY_APIKEY'])`. Pass `team_id` for a team's deployment, or `run_kind='deploy'` for a `--team @me` deployment such as the one above. The [run log guide](/clients/python/logs) lists every call, and [Observability](/guides/observability) maps the live and recorded views. Over MCP, call `search`, then `execute_read` with the `monitor`, `log.chapters`, `log.read` or `log_traces` function to read the same data.

## What to plan for

- A run that crashes is not resumed from where it stopped, and there are no checkpoints: the work it was doing is lost. A crashed engine of a listener, or of a scheduled run inside its window, restarts by itself after 5 seconds, doubling each time, at most 5 times an hour; any other engine starts again on its next request. Design agents so a second run is safe.
- Deploy history and rollback are by version: rolling back means publishing an earlier version.
- Events and logs are for reading runs. A watcher you write must store anything it needs beyond the retention window.

## Related

- [Build an agent with Claude Code](/quickstart/coding-agents#build-an-agent-with-claude-code)
- [Run RocketRide with curl](/connect/curl)
- [Self-hosting](/operate/self-hosting) and [RocketRide Cloud](/operate/cloud)
- [Security](/operate/security): credentials, ports and TLS.
- [Error Handling](/guides/error-handling)
