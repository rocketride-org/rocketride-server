---
title: Build your first agent
sidebar_label: Build your first agent
description: The smallest RocketRide program in Python, with Anthropic or OpenAI side by side, a venv and requirements.txt, and a named connection for the model key.
---

# Build your first agent

This page builds the smallest program that sends a question to a model through
RocketRide and prints the answer. It runs against RocketRide Cloud or a local
engine, with Anthropic (`llm_anthropic`) or OpenAI (`llm_openai`). The last
section turns it into a tool-using agent.

## Set up Python

Use Python 3.10 or newer in a virtual environment. The `python3` that ships with
macOS is 3.9; if `python3 --version` shows that, use a newer interpreter such as
`python3.12` in the first line.

```bash
python3 -m venv .venv
source .venv/bin/activate
echo "rocketride" > requirements.txt
pip install -r requirements.txt
```

A `ModuleNotFoundError: No module named 'rocketride'` means the script ran
outside this environment. Activate it again, or run the script with
`.venv/bin/python`.

## Set the keys

The client reads the engine address and your RocketRide key from the
environment:

| Variable | RocketRide Cloud | Local engine |
| --- | --- | --- |
| `ROCKETRIDE_URI` | `wss://api.rocketride.ai` | `ws://localhost:5565` |
| `ROCKETRIDE_APIKEY` | your `rr_` API key | the key in the engine's `RR_APIKEY`; an engine started without `RR_APIKEY` accepts any non-empty value |

```bash
export ROCKETRIDE_URI=wss://api.rocketride.ai
export ROCKETRIDE_APIKEY=rr_...
```

The Python client also reads a `.env` file in the current folder. A variable
exported in the shell wins over the same name in `.env`. Keep `.env` out of
version control.

The model key is not in the environment or the pipeline: it is a field of a
**connection**, stored encrypted in the keyring and managed in Settings > Agent
Connections (open Settings from the sidebar footer in the RocketRide web app — a
local engine serves it at its own address, such as `http://localhost:5565/` — or
in the RocketRide VS Code extension). The model node names the connection in the
pipeline file; you add a connection by that name below.

## The pipeline

Three nodes: a `webhook` source takes the question, the model node answers it,
and `response_answers` returns the answer. Save one of these as `agent.pipe`.

Anthropic:

```json
{
  "schema": 2,
  "project_id": "first-agent",
  "components": [
    { "id": "in", "provider": "rocketride.webhook", "config": {} },
    {
      "id": "llm",
      "provider": "rocketride.llm_anthropic",
      "config": { "connection": "Anthropic", "model": "claude-sonnet-5-5" },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    { "id": "out", "provider": "rocketride.response_answers", "config": {}, "input": [{ "lane": "answers", "from": "llm" }] }
  ],
  "source": "in"
}
```

OpenAI:

```json
{
  "schema": 2,
  "project_id": "first-agent",
  "components": [
    { "id": "in", "provider": "rocketride.webhook", "config": {} },
    {
      "id": "llm",
      "provider": "rocketride.llm_openai",
      "config": { "connection": "OpenAI", "model": "gpt-6.1-terra" },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    { "id": "out", "provider": "rocketride.response_answers", "config": {}, "input": [{ "lane": "answers", "from": "llm" }] }
  ],
  "source": "in"
}
```

The two files differ only in the model node: `provider`, `model`, and the
connection it names. `"connection"` is the first key of the model node's config:
it names the connection the node runs on, `Anthropic` or `OpenAI` (each type's
standard name). `model` picks the model. Every pipeline file starts
with `"schema": 2`, the format marker; the server refuses one without it. Keep `"source": "in"`:
the webhook has an empty config, so the engine cannot work out the source by
itself.

Set up the connection before the first run.

1. In Settings > Agent Connections, add an Anthropic (or OpenAI) connection with
   your API key. The screen offers the type's standard name, `Anthropic` (or
   `OpenAI`); keep it, so it matches the name the node gives.
2. Validate the file:

   ```bash
   rocketride validate agent.pipe
   ```

   It reports `agent.pipe: valid` once the name finds a connection you may use.
   A run looks the name up as your own connection, then your home team's, then
   the workspace's, and uses the first it finds. When none has it, `validate`
   reports `agent.pipe: invalid`, prints
   `connection: llm: no Anthropic connection called "Anthropic" is available to you`,
   and exits with status 1.

If your home team or the workspace already has a connection by that name, the
first step is not needed. A run whose model node cannot use the connection it
names is refused (`TASK_AUTH_REQUIRED`). Once `validate` reports `valid`, run the
script.

## The script

Save this as `agent.py` and run it with `python agent.py`:

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        task = await client.use(filepath='agent.pipe')
        question = Question()
        question.addQuestion('In one sentence, what is an AI agent?')
        try:
            result = await client.chat(token=task['token'], question=question)
            print(result['answers'][0])
        finally:
            await client.terminate(task['token'])


asyncio.run(main())
```

`use()` starts the pipeline and returns a dict whose `token` names the running
task. `chat()` sends the question to the pipeline's `questions` lane and
returns a dict: each response node adds its results under its result key, so
`response_answers` puts the model's replies in an `answers` list. The dict also
carries `result_types` (result key to lane type) and, when the object has them,
`name`, `path` and `metadata`. `terminate()` stops the task.

## TypeScript

The same program with the TypeScript SDK (`npm install rocketride`). The client
reads `ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY` and the other `ROCKETRIDE_*`
variables from `process.env`; it does not read `.env` files. The code uses
top-level `await`, which needs an ES module: save it as `agent.mts` and run it
with `npx tsx agent.mts`, or save it as `agent.ts` in a package whose
`package.json` sets `"type": "module"`.

```typescript
import { RocketRideClient, Question } from 'rocketride';

const client = new RocketRideClient();
await client.connect();
const { token } = await client.use({ filepath: './agent.pipe' });
try {
	const question = new Question();
	question.addQuestion('In one sentence, what is an AI agent?');
	const result = await client.chat({ token, question });
	console.log(result.answers?.[0]);
} finally {
	await client.terminate(token);
	await client.disconnect();
}
```

## Make it an agent

To let the model call tools, put an agent node between the source and the
response, and connect the model to the agent instead of the source. The model,
memory and tool nodes have no `input`. They attach to the agent through
`control`, which names the agent in `from`:

```json
{
  "schema": 2,
  "project_id": "first-agent",
  "components": [
    { "id": "in", "provider": "rocketride.webhook", "config": {} },
    {
      "id": "agent",
      "provider": "rocketride.agent_rocketride",
      "config": { "instructions": ["Answer the question. Use the HTTP tool when you need a web page."] },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    {
      "id": "llm",
      "provider": "rocketride.llm_anthropic",
      "config": { "connection": "Anthropic", "model": "claude-sonnet-5-5" },
      "control": [{ "classType": "llm", "from": "agent" }]
    },
    { "id": "memory", "provider": "rocketride.memory_internal", "config": {}, "control": [{ "classType": "memory", "from": "agent" }] },
    { "id": "http", "provider": "rocketride.tool_http_request", "config": { "type": "rocketride.tool_http_request" }, "control": [{ "classType": "tool", "from": "agent" }] },
    { "id": "out", "provider": "rocketride.response_answers", "config": {}, "input": [{ "lane": "answers", "from": "agent" }] }
  ],
  "source": "in"
}
```

The script does not change. `agent_rocketride` needs exactly one node attached
as its `llm` and one as its `memory`; `tool` nodes are optional. The node is marked
experimental. For OpenAI, swap the model node as in the pipeline above. See
[`agent_rocketride`](/nodes/agent_rocketride), [Agents & Tools](/concepts/agents-tools-skills)
and [Advanced Agents](/guides/advanced-agents) for more patterns.

## Next

- [Agent Templates](/examples/agent-templates): runnable agent pipelines to start from, such as support triage with a manager and specialists, and a write-and-review loop.
- [Python SDK: Chat](/clients/python/chat): instructions, examples and JSON answers.
- [Python SDK: Sending Data](/clients/python/data): `send()` for text and files.
- [Webhook Pipeline](/examples/webhook-pipeline): call the same pipeline over HTTP with `curl`, or [publish it](/examples/webhook-pipeline#publish-and-share-it) with `rocketride deploy add` and `rocketride deploy publish`.
- [Use RocketRide from a coding agent](/quickstart/coding-agents): the hosted MCP server and a local engine.
